"""KAISAI KHX update coordinator."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import Any, override

from homeassistant.components.weather import (
    ATTR_FORECAST_TEMP,
    ATTR_FORECAST_TIME,
    SERVICE_GET_FORECASTS,
)
from homeassistant.components.weather import (
    DOMAIN as WEATHER_DOMAIN,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, UnitOfTemperature
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter
from modbus_connection import ModbusConnection, ModbusError

from .adaptive import (
    ADAPTIVE_STORAGE_VERSION,
    AdaptiveLearningModel,
    adaptive_storage_key,
)
from .api import KaisaiKhxDevice
from .const import (
    CONF_CONNECTION_DIAGNOSTICS,
    CONF_CONTROL,
    CONF_COOLING,
    CONF_DEBUG_DIAGNOSTICS,
    CONF_DHW,
    CONF_EFFICIENCY,
    CONF_EFFICIENCY_FLOW,
    CONF_EFFICIENCY_POWER_SENSOR,
    CONF_FAULT_MONITORING,
    CONF_HEATING,
    CONF_INDIVIDUAL_FAULTS,
    CONF_INDOOR_TEMPERATURE_ENTITY,
    CONF_PERFORMANCE_DIAGNOSTICS,
    CONF_POWER_SWITCH,
    CONF_PRICE_ENTITY,
    CONF_SCAN_INTERVAL,
    CONF_WEATHER_ENTITY,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    FAILURES_UNTIL_UNAVAILABLE,
)
from .efficiency import (
    EFFICIENCY_CHECKPOINT_SECONDS,
    EFFICIENCY_STORAGE_VERSION,
    EfficiencyTracker,
    circulating_water,
    efficiency_storage_key,
    electrical_power_kw,
    heating_power_kw,
)
from .faults import ActiveFault, decode_faults
from .heat_curve import (
    HEAT_CURVE_STORAGE_VERSION,
    HeatCurveLimitsError,
    HeatCurveMode,
    HeatCurveSetting,
    HeatCurveSettings,
    apply_price_offset,
    calculate_heat_curve,
    heat_curve_storage_key,
    heat_curve_target_needs_write,
    indoor_temperature_correction,
    predictive_temperature,
    valid_temperature,
)
from .operation import CompressorMonitor, CopMap, PriceRamp
from .price import (
    ADAPTIVE_SETTLE_HOURS,
    ADAPTIVE_WINDOW_HOURS,
    COMFORT_MARGIN,
    HeatingCost,
    PriceDecision,
    ThermalModel,
    adaptive_observation_window,
    decide,
    finite,
    parse_prices,
    price_periods,
    price_storage_key,
    upcoming,
)
from .profile import RegisterProfile

_LOGGER = logging.getLogger(__name__)

FORECAST_REFRESH_SECONDS = 30 * 60
FORECAST_RETRY_SECONDS = 5 * 60
FORECAST_REQUEST_TIMEOUT_SECONDS = 15

type KaisaiConfigEntry = ConfigEntry[KaisaiCoordinator]


class KaisaiCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(
        self,
        hass: HomeAssistant,
        entry: KaisaiConfigEntry,
        connection: ModbusConnection,
        device: KaisaiKhxDevice,
        profile: RegisterProfile,
    ) -> None:
        global_interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        intervals = [definition.poll_interval or global_interval for definition in profile.registers.values()]
        super().__init__(
            hass,
            _LOGGER,
            name=entry.title,
            config_entry=entry,
            update_interval=timedelta(seconds=min(intervals, default=global_interval)),
            always_update=True,
        )
        self.connection = connection
        self.device = device
        self.profile = profile
        self.failed_poll_count = 0
        self.last_successful_update: datetime | None = None
        self._global_interval = global_interval
        self._last_polled: dict[str, float] = {}
        self.efficiency: EfficiencyTracker | None = None
        self._efficiency_store: Store[dict[str, Any]] = Store(
            hass, EFFICIENCY_STORAGE_VERSION, efficiency_storage_key(entry.entry_id)
        )
        self._last_efficiency_checkpoint = time.monotonic()
        self.heat_curve = HeatCurveSettings()
        self.price_model = ThermalModel()
        self.compressor_monitor = CompressorMonitor()
        self.cop_map = CopMap()
        self.price_ramp = PriceRamp()
        self.price_cost = HeatingCost()
        self.price_values: dict[str, Any] = {}
        self.price_slots = []
        self.price_decision = PriceDecision("disabled")
        self.price_last_shift: datetime | None = None
        self.price_adaptive_cycle_start: datetime | None = None
        self._price_store: Store[dict[str, Any]] = Store(hass, 1, price_storage_key(entry.entry_id))
        self._last_price_checkpoint = time.monotonic()
        self.heat_curve_last_target: float | None = None
        self.heat_curve_last_written_target: float | None = None
        self.heat_curve_last_error: str | None = None
        self.heat_curve_last_write_time: datetime | None = None
        self.heat_curve_status = "manual"
        self.heat_curve_status_details: dict[str, Any] = {}
        self.heat_curve_effective_ambient: float | None = None
        self.heat_curve_forecast_temperature: float | None = None
        self.heat_curve_indoor_correction: float | None = None
        self.heat_curve_indoor_temperature: float | None = None
        self.heat_curve_learning_phase = "paused"
        self._forecast_points: list[tuple[datetime, float]] = []
        self._forecast_last_attempt = float("-inf")
        self._forecast_last_success: datetime | None = None
        self._forecast_error: str | None = None
        self._forecast_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._settings_lock = asyncio.Lock()
        self._heat_curve_store: Store[dict[str, Any]] = Store(
            hass,
            HEAT_CURVE_STORAGE_VERSION,
            heat_curve_storage_key(entry.entry_id),
        )
        self.adaptive_learning = AdaptiveLearningModel()
        self._adaptive_store: Store[dict[str, Any]] = Store(
            hass,
            ADAPTIVE_STORAGE_VERSION,
            adaptive_storage_key(entry.entry_id),
        )
        self.device_info = DeviceInfo(
            # The entry remains the same physical HA device when its network
            # endpoint or Modbus unit is changed through reconfigure.
            identifiers={(DOMAIN, entry.entry_id)},
            manufacturer="KAISAI",
            model=profile.capabilities.model,
            name=entry.title,
        )

    @property
    def debug_diagnostics_enabled(self) -> bool:
        """Return whether every applicable diagnostic entity is enabled."""
        return self.config_entry.options.get(CONF_DEBUG_DIAGNOSTICS, False)

    @property
    def control_enabled(self) -> bool:
        return self.config_entry.options.get(CONF_CONTROL, True)

    @property
    def heating_enabled(self) -> bool:
        return self.config_entry.options.get(CONF_HEATING, True)

    @property
    def cooling_enabled(self) -> bool:
        return self.config_entry.options.get(CONF_COOLING, True)

    @property
    def dhw_enabled(self) -> bool:
        return self.config_entry.options.get(CONF_DHW, False)

    @property
    def power_switch_enabled(self) -> bool:
        return self.config_entry.options.get(CONF_POWER_SWITCH, False)

    @property
    def fault_monitoring_enabled(self) -> bool:
        return self.config_entry.options.get(CONF_FAULT_MONITORING, True) or self.debug_diagnostics_enabled

    @property
    def individual_faults_enabled(self) -> bool:
        return self.config_entry.options.get(CONF_INDIVIDUAL_FAULTS, False) or self.debug_diagnostics_enabled

    @property
    def performance_diagnostics_enabled(self) -> bool:
        return self.config_entry.options.get(CONF_PERFORMANCE_DIAGNOSTICS, True) or self.debug_diagnostics_enabled

    @property
    def connection_diagnostics_enabled(self) -> bool:
        return self.config_entry.options.get(CONF_CONNECTION_DIAGNOSTICS, True) or self.debug_diagnostics_enabled

    @property
    def weather_entity(self) -> str | None:
        """Return the selected Home Assistant weather entity."""
        return self.config_entry.options.get(CONF_WEATHER_ENTITY)

    @property
    def indoor_temperature_entity(self) -> str | None:
        """Return the selected indoor temperature entity."""
        return self.config_entry.options.get(CONF_INDOOR_TEMPERATURE_ENTITY)

    async def async_load_heat_curve(self) -> None:
        """Load this device's persistent heat-curve and learning state."""
        stored = await self._heat_curve_store.async_load()
        self.heat_curve = HeatCurveSettings.from_dict(stored)
        if isinstance(stored, dict) and "mode" not in stored:
            await self._heat_curve_store.async_save(self.heat_curve.as_dict())
        self.adaptive_learning = AdaptiveLearningModel.from_dict(await self._adaptive_store.async_load())

    @property
    def price_entity(self) -> str | None:
        return self.config_entry.options.get(CONF_PRICE_ENTITY)

    def _price_calibration(self) -> list:
        return [
            self.indoor_temperature_entity,
            self.config_entry.options.get(CONF_EFFICIENCY_POWER_SENSOR),
            self.config_entry.options.get(CONF_EFFICIENCY_FLOW),
            self.config_entry.options.get(CONF_EFFICIENCY, False),
        ]

    async def async_load_price(self) -> None:
        if not self.price_entity:
            return
        stored = await self._price_store.async_load()
        if not isinstance(stored, dict):
            return
        try:
            self.compressor_monitor = CompressorMonitor(**stored.get("compressor", {}))
            if stored.get("calibration") == self._price_calibration():
                self.price_model = ThermalModel(**stored.get("model", {}))
                self.cop_map = CopMap(buckets=stored.get("cop_buckets", {}))
            if stored.get("source") == self.price_entity and stored.get("calibration") == self._price_calibration():
                self.price_cost = HeatingCost(**stored.get("cost", {}))
            if stored.get("last_shift"):
                self.price_last_shift = dt_util.parse_datetime(stored["last_shift"])
            if stored.get("adaptive_cycle_start"):
                self.price_adaptive_cycle_start = dt_util.parse_datetime(stored["adaptive_cycle_start"])
        except (ValueError, TypeError):
            self.price_model = ThermalModel()
            self.price_cost = HeatingCost()
            self.compressor_monitor = CompressorMonitor()
            self.cop_map = CopMap()

    def _price_storage_data(self) -> dict[str, Any]:
        return {
            "calibration": self._price_calibration(),
            "source": self.price_entity,
            "compressor": self.compressor_monitor.as_dict(),
            "cop_buckets": self.cop_map.buckets,
            "model": {key: getattr(self.price_model, key) for key in ("blocks", "cop_heat", "cop_power")},
            "cost": {
                key: getattr(self.price_cost, key)
                for key in (
                    "day",
                    "month",
                    "today",
                    "monthly",
                    "today_hours",
                    "month_hours",
                    "today_energy",
                    "month_energy",
                    "today_price_hours",
                    "month_price_hours",
                )
            },
            "last_shift": self.price_last_shift.isoformat() if self.price_last_shift else None,
            "adaptive_cycle_start": self.price_adaptive_cycle_start.isoformat()
            if self.price_adaptive_cycle_start
            else None,
        }

    async def async_finish_price(self, _event: Event | None = None) -> None:
        if self.price_entity:
            await self._price_store.async_save(self._price_storage_data())

    def _sample_price(self, data: dict[str, Any]) -> None:
        if not self.price_entity:
            return
        now = dt_util.utcnow()
        state = self.hass.states.get(self.price_entity)
        self.price_slots = (
            parse_prices(dict(state.attributes), state.attributes.get(ATTR_UNIT_OF_MEASUREMENT))
            if state is not None and finite(state.state) is not None
            else []
        )
        future = upcoming(self.price_slots, now)
        current = future[0] if future else None
        room = self._read_indoor_temperature()
        outdoor = valid_temperature(data.get("ambient_temperature"))
        frequency = finite(data.get("compressor_frequency"))
        running = frequency > 0 if frequency is not None and frequency >= 0 else None
        if running is None:
            for bit in self.profile.bits:
                if bit.key == "compressor_running" and isinstance(raw := data.get(bit.register), int):
                    running = bit.decode(raw)
                    break
        self.compressor_monitor.observe(
            now, dt_util.as_local(now).date().isoformat(), running, 2 * self._global_interval
        )
        heating = data.get("mode") == "heating" and data.get("operation_status") == "heating"
        power = data.get("price_electrical_power") if heating else None
        heat = data.get("estimated_heat_output") if heating else None
        flow = valid_temperature(data.get("water_outlet_temperature"))
        self.cop_map.observe(now, outdoor, flow, heat, power, running if heating else None, 2 * self._global_interval)
        self.price_model.observe(now, room, outdoor, heat, power, 2 * self._global_interval)
        self.price_cost.observe(now, dt_util.as_local(now), power, current, 2 * self._global_interval)
        fit = self.price_model.fit()
        cop = self.price_model.cop
        capacity, loss = fit or (None, None)
        periods = price_periods(self.price_slots, now, self.heat_curve.price_period_hours)
        conditional_cop = self.cop_map.estimate(outdoor, flow)
        monitor = self.compressor_monitor
        self.price_values.update(
            {
                "price_current": current.price if current else None,
                "price_estimated_cop": conditional_cop or cop,
                "price_condition_cop": conditional_cop,
                "price_cop_ready_buckets": self.cop_map.ready_buckets,
                "price_cop_observation_hours": sum(values[2] for values in self.cop_map.buckets.values()),
                "price_current_period": periods[0].price if periods else None,
                "price_compressor_starts": monitor.starts,
                "price_compressor_starts_today": monitor.starts_today,
                "price_compressor_run_minutes": monitor.run_minutes,
                "price_compressor_last_run_minutes": monitor.last_run_minutes,
                "price_compressor_average_run_minutes": monitor.average_run_minutes,
                "price_compressor_completed_runs": monitor.complete_runs,
                "price_heat_cost": current.price / (conditional_cop or cop)
                if current and (conditional_cop or cop)
                else None,
                "price_thermal_capacity": capacity,
                "price_heat_loss_coefficient": loss,
                "price_heat_loss": (
                    loss * max(0, room - outdoor) if loss and room is not None and outdoor is not None else None
                ),
                "price_stored_heat": capacity
                * max(0, min(room, self.heat_curve.price_room_max) - self.heat_curve.price_room_min)
                if capacity and room is not None
                else None,
                "price_storage_capacity": capacity * (self.heat_curve.price_room_max - self.heat_curve.price_room_min)
                if capacity
                else None,
                "price_observation_hours": len(self.price_model.blocks) * 2,
                "price_cost_today": self.price_cost.today if self.price_cost.today_hours else None,
                "price_cost_month": self.price_cost.monthly if self.price_cost.month_hours else None,
                "price_timing_saving_today": self.price_cost.timing_saving_today,
                "price_timing_saving_month": self.price_cost.timing_saving_month,
                "price_cost_coverage_today": self.price_cost.today_hours,
                "price_cost_coverage_month": self.price_cost.month_hours,
            }
        )
        if time.monotonic() - self._last_price_checkpoint >= EFFICIENCY_CHECKPOINT_SECONDS:
            self._last_price_checkpoint = time.monotonic()
            self._price_store.async_delay_save(self._price_storage_data, 0)

    async def async_load_efficiency(self, tracker: EfficiencyTracker) -> None:
        """Restore the configured tracker before the first poll."""
        tracker.restore(await self._efficiency_store.async_load(), dt_util.now().date())
        self.efficiency = tracker

    async def async_finish_efficiency(self, _event: Event | None = None) -> None:
        """Stop sampling and save the latest totals on unload or shutdown."""
        tracker = self.efficiency
        self.efficiency = None
        if tracker is not None:
            await self._efficiency_store.async_save(tracker.as_dict())

    def _sample_efficiency(self, data: dict[str, Any]) -> None:
        tracker = self.efficiency
        if tracker is None:
            return
        power = self.hass.states.get(tracker.power_sensor)
        power_kw = (
            electrical_power_kw(power.state, power.attributes.get(ATTR_UNIT_OF_MEASUREMENT))
            if power is not None
            else None
        )
        now = time.monotonic()
        circulating = circulating_water(data, self.profile.bits)
        heat_kw = heating_power_kw(data, tracker.flow_m3h, circulating)
        data["estimated_heat_output"] = heat_kw
        data["price_electrical_power"] = power_kw
        advanced = tracker.sample(
            now,
            day=dt_util.now().date(),
            status=data.get("operation_status"),
            circulating=circulating,
            heat_kw=heat_kw,
            power_kw=power_kw,
            max_gap_seconds=2 * self._global_interval,
        )
        if advanced and now - self._last_efficiency_checkpoint >= EFFICIENCY_CHECKPOINT_SECONDS:
            self._last_efficiency_checkpoint = now
            self._efficiency_store.async_delay_save(tracker.as_dict, 0)

    async def async_set_heat_curve_setting(self, setting: HeatCurveSetting, value: str | float) -> None:
        """Validate, persist, and apply one heat-curve setting."""
        async with self._settings_lock:
            try:
                updated = self.heat_curve.with_value(setting, value)
            except HeatCurveLimitsError as exc:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_heat_curve_limits",
                    translation_placeholders={
                        "low": str(value if setting == "low_limit" else self.heat_curve.low_limit),
                        "high": str(value if setting == "high_limit" else self.heat_curve.high_limit),
                    },
                ) from exc
            except ValueError as exc:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_heat_curve_value",
                ) from exc
            await self._heat_curve_store.async_save(updated.as_dict())
            self.heat_curve = updated
            self.adaptive_learning.pause()
        await self.async_apply_heat_curve(self.data or {})
        self.async_update_listeners()

    async def async_reset_adaptive_learning(self) -> None:
        """Clear observation history without changing any configured slider."""
        async with self._settings_lock:
            self.adaptive_learning = AdaptiveLearningModel()
            await self._adaptive_store.async_remove()
            self.heat_curve_learning_phase = "observing" if self.heat_curve.mode is HeatCurveMode.ADAPTIVE else "paused"
            self.heat_curve_status_details.update(
                {
                    "learning_updates": 0,
                    "learning_last_update": None,
                    "learning_last_adjustment": None,
                }
            )
        self.async_update_listeners()

    async def async_remove_persistent_control_data(self) -> None:
        """Remove local control data and cancel any delayed learning save."""
        await self._heat_curve_store.async_remove()
        await self._adaptive_store.async_remove()
        await self._price_store.async_remove()

    async def async_flush_adaptive_learning(self) -> None:
        """Persist the latest coalesced learning state before an entry reload."""
        await self._adaptive_store.async_save(self.adaptive_learning.as_dict())

    @property
    def communication_available(self) -> bool:
        return self.failed_poll_count < FAILURES_UNTIL_UNAVAILABLE

    @property
    def active_faults(self) -> list[ActiveFault]:
        """Return model-aware faults decoded from the latest poll."""
        return decode_faults(self.data or {}, self.profile.capabilities)

    @property
    def unavailable_optional_registers(self) -> list[str]:
        """Return optional registers that the device rejected or did not return."""
        data = self.data or {}
        return sorted(
            key for key, definition in self.profile.registers.items() if definition.optional and data.get(key) is None
        )

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        now = time.monotonic()
        register_keys = {
            key
            for key, definition in self.profile.registers.items()
            if now - self._last_polled.get(key, float("-inf")) >= (definition.poll_interval or self._global_interval)
        }
        try:
            updates = await self.device.read_all(register_keys)
        except ModbusError as exc:
            if self.efficiency is not None:
                self.efficiency.invalidate()
            self.adaptive_learning.pause()
            self.price_model.pause()
            self.compressor_monitor.pause()
            self.cop_map.pause()
            self.price_ramp.reset()
            self.price_cost.previous = None
            self.failed_poll_count += 1
            if (
                self.failed_poll_count >= FAILURES_UNTIL_UNAVAILABLE
                and self.heat_curve.mode is not HeatCurveMode.MANUAL
            ):
                self._set_heat_curve_status(
                    "suspended",
                    reason="modbus_unavailable",
                    explanation="Automatic control is suspended because Modbus communication is unavailable",
                )
            if self.failed_poll_count == 1 or self.failed_poll_count == FAILURES_UNTIL_UNAVAILABLE:
                _LOGGER.warning(
                    "Communication with %s failed (%s consecutive failures)",
                    self.config_entry.title,
                    self.failed_poll_count,
                )
            if self.data is not None and self.communication_available:
                return self.data
            raise UpdateFailed(str(exc)) from exc
        if self.failed_poll_count:
            _LOGGER.info("Communication with %s recovered", self.config_entry.title)
        self.failed_poll_count = 0
        self.last_successful_update = dt_util.utcnow()
        self._last_polled.update({key: now for key in register_keys})
        data = {**(self.data or {}), **updates}
        if register_keys:
            self._sample_efficiency(data)
            self._sample_price(data)
        await self.async_apply_heat_curve(data)
        return data

    async def async_apply_heat_curve(self, data: dict[str, Any]) -> None:
        """Apply the selected mode without making polling depend on an automatic write."""
        self.price_decision = PriceDecision("inactive" if self.heat_curve.price_enabled else "disabled")
        self.price_values.update(
            {
                "price_offset": 0.0,
                "price_expected_saving": None,
                "price_saving_per_kwh": None,
                "price_comparison_period": None,
                "price_baseline_cop": None,
                "price_boosted_cop": None,
                "price_comparison_cop": None,
                "price_requested_offset": 0.0,
            }
        )
        selected_mode = self.heat_curve.mode
        ambient = valid_temperature(data.get("ambient_temperature"))
        self.heat_curve_last_target = None
        self.heat_curve_effective_ambient = None
        self.heat_curve_forecast_temperature = None
        self.heat_curve_indoor_correction = None
        self.heat_curve_indoor_temperature = self._read_indoor_temperature()
        self.heat_curve_learning_phase = "paused"

        if selected_mode is HeatCurveMode.MANUAL:
            self.price_ramp.reset()
            self._set_heat_curve_status(
                "manual",
                effective_mode=HeatCurveMode.MANUAL.value,
                reason="manual",
                explanation="Automatic heating-target control is disabled",
            )
            return
        if not self.control_enabled or not self.heating_enabled:
            self.price_ramp.reset()
            self._set_heat_curve_status(
                "suspended",
                reason="heating_control_disabled",
                explanation="Automatic control is unavailable because heating control is disabled",
            )
            return
        power = data.get("power_state") or data.get("power")
        if power != "on":
            self.price_ramp.reset()
            self._set_heat_curve_status(
                "suspended",
                reason="heat_pump_off",
                explanation="Automatic control is paused because the heat pump is off",
            )
            return
        if data.get("mode") != "heating":
            self.price_ramp.reset()
            self._set_heat_curve_status(
                "suspended",
                reason="heating_inactive",
                explanation="Automatic control is paused because the heat pump is not in heating mode",
            )
            return

        effective_temperature = ambient
        effective_mode = HeatCurveMode.AMBIENT.value
        fallback_reason: str | None = None
        indoor_temperature: float | None = None
        indoor_correction = 0.0
        forecast_available = False
        indoor_available = False

        if selected_mode in (
            HeatCurveMode.PREDICTIVE,
            HeatCurveMode.PREDICTIVE_INDOOR,
            HeatCurveMode.ADAPTIVE,
        ):
            await self._async_refresh_forecast()
            if self.heat_curve.mode is not selected_mode:
                return
            prediction = predictive_temperature(
                ambient,
                self._forecast_points,
                now=dt_util.utcnow(),
                horizon_hours=self.heat_curve.prediction_horizon,
            )
            if prediction is not None:
                forecast_available = True
                effective_temperature = prediction.effective_temperature
                self.heat_curve_forecast_temperature = prediction.forecast_temperature
                effective_mode = HeatCurveMode.PREDICTIVE.value
            elif ambient is not None:
                fallback_reason = self._forecast_error or "forecast_unavailable"
            else:
                self._set_heat_curve_status(
                    "suspended",
                    reason=self._forecast_error or "outdoor_temperature_unavailable",
                    explanation="Neither an hourly forecast nor the KAISAI ambient temperature is available",
                )
                return

        if selected_mode is HeatCurveMode.AMBIENT and ambient is None:
            self._set_heat_curve_status(
                "suspended",
                reason="ambient_temperature_unavailable",
                explanation="The KAISAI ambient temperature is unavailable",
            )
            return

        if selected_mode in (HeatCurveMode.PREDICTIVE_INDOOR, HeatCurveMode.ADAPTIVE):
            indoor_temperature = self.heat_curve_indoor_temperature
            correction = indoor_temperature_correction(self.heat_curve, indoor_temperature)
            if correction is None:
                fallback_reason = (
                    f"{fallback_reason}_and_indoor_temperature_unavailable"
                    if fallback_reason
                    else "indoor_temperature_unavailable"
                )
            else:
                indoor_available = True
                indoor_correction = correction
                self.heat_curve_indoor_correction = correction
                if effective_mode == HeatCurveMode.AMBIENT.value:
                    effective_mode = "ambient_heat_curve_with_indoor_compensation"
                else:
                    effective_mode = HeatCurveMode.PREDICTIVE_INDOOR.value

        if effective_temperature is None:
            self._set_heat_curve_status(
                "suspended",
                reason="outdoor_temperature_unavailable",
                explanation="No usable outdoor temperature is available",
            )
            return

        calculation_settings = self.heat_curve
        definition = self.profile.registers[self.profile.heat_target_key]
        calculation = calculate_heat_curve(
            self.heat_curve,
            effective_temperature,
            indoor_correction=indoor_correction,
            step=definition.step or 0.5,
            step_origin=definition.minimum or 0.0,
            target_minimum=definition.minimum,
            target_maximum=definition.maximum,
        )
        if calculation is None:
            self._set_heat_curve_status(
                "suspended",
                reason="invalid_effective_limits",
                explanation="The configured limits do not permit a safe heating target",
            )
            return

        if self.price_entity and self.heat_curve.price_enabled:
            if selected_mode is HeatCurveMode.AMBIENT and self.weather_entity:
                await self._async_refresh_forecast()
                if self.heat_curve != calculation_settings:
                    return
            now = dt_util.utcnow()
            if selected_mode is HeatCurveMode.ADAPTIVE and self.price_adaptive_cycle_start is None:
                # An existing learned curve may start shifting immediately.
                self.price_adaptive_cycle_start = now - timedelta(
                    hours=ADAPTIVE_WINDOW_HOURS if self.adaptive_learning.learning_updates else 0
                )
            if self.efficiency is None:
                self.price_decision = PriceDecision("missing_efficiency_configuration")
            elif (
                selected_mode is HeatCurveMode.ADAPTIVE
                and self.price_adaptive_cycle_start is not None
                and adaptive_observation_window(now, self.price_adaptive_cycle_start)
            ):
                self.price_decision = PriceDecision("adaptive_observation")
            elif data.get("operation_status") == "heating":
                self.price_decision = decide(
                    prices=self.price_slots,
                    now=dt_util.utcnow(),
                    room=self.heat_curve_indoor_temperature,
                    outdoor=ambient,
                    model=self.price_model,
                    settings=self.heat_curve,
                    forecast=self._forecast_points,
                    cop_map=self.cop_map,
                    base_flow=calculation.target,
                )
            self.price_values.update(
                {
                    "price_requested_offset": self.price_decision.offset,
                    "price_baseline_cop": self.price_decision.baseline_cop,
                    "price_boosted_cop": self.price_decision.boosted_cop,
                    "price_comparison_cop": self.price_decision.comparison_cop,
                }
            )
            self.price_decision = self.price_ramp.apply(
                self.price_decision,
                now,
                self.heat_curve,
                running=self.compressor_monitor.running,
                run_minutes=self.compressor_monitor.run_minutes,
                target_step=definition.step or 0.5,
                room=self.heat_curve_indoor_temperature,
                comfort_margin=COMFORT_MARGIN,
                recent_short_run=self.compressor_monitor.recent_short_run(
                    now, self.heat_curve.price_min_run_minutes, self.heat_curve.price_direction_hold_minutes
                ),
            )
            self.price_values["price_comparison_period"] = self.price_decision.comparison_price
            if self.price_decision.offset:
                adjusted = apply_price_offset(calculation, self.price_decision.offset, definition.step or 0.5)
                offset = adjusted.target - calculation.target
                if offset:
                    self.price_ramp.offset = offset
                    self.price_last_shift = dt_util.utcnow()
                    self.price_values.update(
                        {
                            "price_offset": offset,
                            "price_expected_saving": self.price_decision.saving_percent,
                            "price_saving_per_kwh": self.price_decision.saving_per_kwh,
                        }
                    )
                    calculation = adjusted
                else:
                    self.price_ramp.reset()
                    self.price_decision = PriceDecision("target_limit")
        else:
            self.price_ramp.reset()
        if selected_mode is HeatCurveMode.ADAPTIVE:
            current_target = valid_temperature(data.get(self.profile.heat_target_key))
            if (
                forecast_available
                and (
                    self.price_last_shift is None
                    or dt_util.utcnow() - self.price_last_shift > timedelta(hours=ADAPTIVE_SETTLE_HOURS)
                )
                and indoor_available
                and indoor_temperature is not None
                and current_target is not None
                and not self.heat_curve_last_error
                and calculation.effective_low < current_target < calculation.effective_high
                and calculation.effective_low < calculation.raw_target < calculation.effective_high
            ):
                effective_mode = HeatCurveMode.ADAPTIVE.value
                async with self._settings_lock:
                    if self.heat_curve != calculation_settings:
                        return
                    settings = self.heat_curve
                    now = dt_util.utcnow()
                    proposed = self.adaptive_learning.observe(
                        now=now,
                        effective_ambient=effective_temperature,
                        indoor_temperature=indoor_temperature,
                        water_target=current_target,
                        settings=settings,
                    )
                    if proposed is not None:
                        # Commit exactly the settings exposed by the Number entities.
                        await self._heat_curve_store.async_save(proposed.as_dict())
                        self.heat_curve = proposed
                        self.adaptive_learning.accept(settings, proposed, now)
                        await self._adaptive_store.async_save(self.adaptive_learning.as_dict())
                    self.heat_curve_learning_phase = "active" if self.adaptive_learning.ready else "observing"
                if proposed is not None:
                    # Recompute forecast and indoor correction from the new sliders.
                    await self.async_apply_heat_curve(data)
                    return
            else:
                self.adaptive_learning.pause()
        else:
            self.adaptive_learning.pause()
        target = calculation.target
        self.heat_curve_last_target = target
        self.heat_curve_effective_ambient = effective_temperature

        status = "fallback" if fallback_reason else "active"
        status_reason = fallback_reason or "active"
        if fallback_reason:
            explanation = self._fallback_explanation(fallback_reason, effective_mode)
        elif selected_mode is HeatCurveMode.ADAPTIVE and self.heat_curve_learning_phase == "observing":
            status = "learning"
            status_reason = "learning_observing"
            explanation = "Adaptive learning is observing the delayed indoor response"
        elif selected_mode is HeatCurveMode.ADAPTIVE:
            explanation = (
                "Adaptive learning is evaluating the shared parameters"
                if self.heat_curve_learning_phase == "active"
                else "Adaptive learning is paused; shared parameters are unchanged"
            )
        else:
            explanation = "Automatic heating-target control is active"
        target_limit = None
        if calculation.raw_target < calculation.effective_low:
            target_limit = "low"
        elif calculation.raw_target > calculation.effective_high:
            target_limit = "high"
        self._set_heat_curve_status(
            status,
            effective_mode=effective_mode,
            reason=status_reason,
            explanation=explanation,
            target_limit=target_limit,
        )
        current_target = data.get(self.profile.heat_target_key)
        if not heat_curve_target_needs_write(current_target, target):
            self.heat_curve_last_error = None
            self.heat_curve_status_details.update(
                {
                    "explanation": f"{explanation}; controller target already matches",
                    "last_error": None,
                }
            )
            return

        async with self._write_lock:
            if self.heat_curve != calculation_settings:
                return
            try:
                await self.device.write(self.profile.heat_target_key, target)
            except (ModbusError, RuntimeError, ValueError) as exc:
                message = str(exc)
                if message != self.heat_curve_last_error:
                    _LOGGER.warning("Unable to apply heat curve for %s: %s", self.config_entry.title, message)
                else:
                    _LOGGER.debug("Heat-curve write still failing for %s: %s", self.config_entry.title, message)
                self.heat_curve_last_error = message
                self.adaptive_learning.pause()
                self.heat_curve_learning_phase = "paused"
                self.heat_curve_status = "write_error"
                if self.price_decision.offset:
                    self.price_decision = PriceDecision("write_error")
                    self.price_ramp.reset()
                    self.price_values.update(
                        {"price_offset": None, "price_expected_saving": None, "price_saving_per_kwh": None}
                    )
                self.heat_curve_status_details.update(
                    {
                        "reason": "write_failed",
                        "explanation": "The calculated target could not be written to the heat pump",
                        "last_error": message,
                    }
                )
                return
        if self.heat_curve_last_error:
            _LOGGER.info("Heat-curve control recovered for %s", self.config_entry.title)
        self.heat_curve_last_error = None
        self.heat_curve_last_written_target = target
        self.heat_curve_last_write_time = dt_util.utcnow()
        data[self.profile.heat_target_key] = target
        self.heat_curve_status_details.update(
            {
                "explanation": f"{explanation}; calculated target was written",
                "last_applied_target": target,
                "last_write_time": self.heat_curve_last_write_time,
                "last_error": None,
            }
        )

    async def _async_refresh_forecast(self) -> None:
        """Read cached hourly forecast data through Home Assistant's public action."""
        weather_entity = self.weather_entity
        if not weather_entity:
            self._forecast_points = []
            self._forecast_error = "weather_entity_not_configured"
            return
        async with self._forecast_lock:
            now_monotonic = time.monotonic()
            retry_after = FORECAST_RETRY_SECONDS if self._forecast_error else FORECAST_REFRESH_SECONDS
            if now_monotonic - self._forecast_last_attempt < retry_after:
                return
            self._forecast_last_attempt = now_monotonic
            try:
                async with asyncio.timeout(FORECAST_REQUEST_TIMEOUT_SECONDS):
                    response = await self.hass.services.async_call(
                        WEATHER_DOMAIN,
                        SERVICE_GET_FORECASTS,
                        {"type": "hourly"},
                        target={"entity_id": weather_entity},
                        blocking=True,
                        return_response=True,
                    )
                entity_response = response.get(weather_entity) if isinstance(response, dict) else None
                forecasts = entity_response.get("forecast", []) if isinstance(entity_response, dict) else []
                if not isinstance(forecasts, list):
                    raise ValueError("Hourly forecast response was malformed")
                weather_state = self.hass.states.get(weather_entity)
                temperature_unit = (
                    weather_state.attributes.get("temperature_unit")
                    if weather_state is not None
                    else self.hass.config.units.temperature_unit
                )
                points: list[tuple[datetime, float]] = []
                for forecast in forecasts:
                    timestamp = dt_util.parse_datetime(str(forecast.get(ATTR_FORECAST_TIME, "")))
                    temperature = valid_temperature(forecast.get(ATTR_FORECAST_TEMP))
                    if timestamp is None or timestamp.tzinfo is None or temperature is None:
                        continue
                    if temperature_unit and temperature_unit != UnitOfTemperature.CELSIUS:
                        temperature = TemperatureConverter.convert(
                            temperature,
                            temperature_unit,
                            UnitOfTemperature.CELSIUS,
                        )
                    points.append((dt_util.as_utc(timestamp), temperature))
                if len(points) < 2:
                    raise ValueError("Hourly forecast did not contain enough temperature points")
            except (TimeoutError, HomeAssistantError, TypeError, ValueError) as exc:
                self._forecast_points = []
                self._forecast_error = "forecast_unavailable"
                _LOGGER.debug("Unable to read hourly forecast from %s: %s", weather_entity, exc)
                return
            self._forecast_points = sorted(points, key=lambda point: point[0])
            self._forecast_last_success = dt_util.utcnow()
            self._forecast_error = None

    def _read_indoor_temperature(self) -> float | None:
        """Read and normalize the configured indoor temperature to Celsius."""
        entity_id = self.indoor_temperature_entity
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None:
            return None
        try:
            temperature = float(state.state)
            unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
            if unit and unit != UnitOfTemperature.CELSIUS:
                temperature = TemperatureConverter.convert(
                    temperature,
                    unit,
                    UnitOfTemperature.CELSIUS,
                )
        except (TypeError, ValueError):
            return None
        return valid_temperature(temperature)

    def _set_heat_curve_status(
        self,
        status: str,
        *,
        reason: str,
        explanation: str,
        effective_mode: str | None = None,
        target_limit: str | None = None,
    ) -> None:
        """Update the human- and machine-readable controller status."""
        if status in ("manual", "suspended", "write_error"):
            self.price_ramp.reset()
        if status in ("manual", "suspended", "fallback", "write_error"):
            self.adaptive_learning.pause()
            self.heat_curve_learning_phase = "paused"
        self.heat_curve_status = status
        self.heat_curve_status_details = {
            "selected_mode": self.heat_curve.mode.value,
            "effective_mode": effective_mode,
            "reason": reason,
            "explanation": explanation,
            "weather_entity": self.weather_entity,
            "forecast_last_success": self._forecast_last_success,
            "forecast_error": self._forecast_error,
            "indoor_sensor": self.indoor_temperature_entity,
            "last_applied_target": self.heat_curve_last_written_target,
            "last_write_time": self.heat_curve_last_write_time,
            "last_error": self.heat_curve_last_error,
            "learning_updates": self.adaptive_learning.learning_updates,
            "learning_last_update": self.adaptive_learning.last_update_time,
            "learning_last_adjustment": self.adaptive_learning.last_adjustment,
            "target_limit": target_limit,
        }

    @staticmethod
    def _fallback_explanation(reason: str, effective_mode: str) -> str:
        """Return a concise explanation for a degraded but safe mode."""
        forecast_unavailable = "forecast" in reason or "weather" in reason
        if forecast_unavailable and "indoor" in reason:
            return "Forecast and indoor temperature are unavailable; using the KAISAI ambient heat curve"
        if forecast_unavailable:
            if "indoor_compensation" in effective_mode:
                return "Hourly forecast is unavailable; using ambient heat curve with indoor compensation"
            return "Hourly forecast is unavailable; using the KAISAI ambient heat curve"
        return "Indoor temperature is unavailable; continuing without indoor compensation"

    async def async_write(self, key: str, value: float | int) -> None:
        async with self._write_lock:
            await self.device.write(key, value)
        await self.async_request_refresh()
