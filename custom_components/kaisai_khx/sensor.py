"""Sensors for KAISAI KHX."""

from dataclasses import dataclass
from typing import Any, ClassVar

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfFrequency, UnitOfPower, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .adaptive import (
    CURVE_STEP,
    HORIZON_STEP,
    INDOOR_FACTOR_STEP,
    MAX_GAP,
    MIN_OBSERVATION,
    OBSERVATION_WINDOW,
    SAMPLE_INTERVAL,
    STARTING_POINT_STEP,
    evidence_rules,
)
from .const import DOMAIN
from .coordinator import KaisaiConfigEntry, KaisaiCoordinator
from .entity import KaisaiEntity, KaisaiLocalConfigEntity
from .faults import raw_fault_registers
from .operation import (
    COP_FLOW_BIN,
    COP_MAX_BUCKET_HOURS,
    COP_MIN_ENERGY,
    COP_MIN_HOURS,
    COP_OUTDOOR_BIN,
    COP_SETTLE_MINUTES,
    RAMP_STEP,
)
from .price import (
    ADAPTIVE_CYCLE_DAYS,
    ADAPTIVE_SETTLE_HOURS,
    ADAPTIVE_WINDOW_HOURS,
    BLOCK_HOURS,
    COMFORT_MARGIN,
    COP_BOOST_PENALTY,
    HORIZON_HOURS,
    LOSS_SAFETY_FACTOR,
    MAX_BLOCKS,
    MAX_FIT_ERROR,
    MIN_BLOCKS,
    OUTDOOR_SAFETY_MARGIN,
    PRICE_PERIOD_SUPPORT,
    UNFORECASTED_HORIZON,
)


@dataclass(frozen=True, kw_only=True)
class Desc(SensorEntityDescription):
    """KAISAI sensor description."""


DESCRIPTIONS = (
    Desc(
        key="water_inlet_temperature",
        translation_key="water_inlet_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    Desc(
        key="water_outlet_temperature",
        translation_key="water_outlet_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    Desc(
        key="water_tank_temperature",
        translation_key="water_tank_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    Desc(
        key="ambient_temperature",
        translation_key="ambient_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    Desc(
        key="compressor_frequency",
        translation_key="compressor_frequency",
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    Desc(
        key="operation_status",
        translation_key="operation_status",
        device_class=SensorDeviceClass.ENUM,
        options=["cooling", "heating", "defrosting", "high_temperature_disinfection", "hot_water"],
    ),
    Desc(
        key="calculated_temperature",
        translation_key="calculated_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    Desc(
        key="compensated_temperature",
        translation_key="compensated_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    Desc(key="fan_1_speed", translation_key="fan_1_speed", entity_category=EntityCategory.DIAGNOSTIC),
    Desc(key="fan_2_speed", translation_key="fan_2_speed", entity_category=EntityCategory.DIAGNOSTIC),
    Desc(
        key="maximum_water_outlet_temperature",
        translation_key="maximum_water_outlet_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    Desc(key="unit_id", translation_key="unit_id", entity_category=EntityCategory.DIAGNOSTIC),
    Desc(key="active_profile", translation_key="active_profile", entity_category=EntityCategory.DIAGNOSTIC),
    Desc(
        key="last_successful_update",
        translation_key="last_successful_update",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    Desc(key="failed_poll_count", translation_key="failed_poll_count", entity_category=EntityCategory.DIAGNOSTIC),
    Desc(
        key="target_temperature",
        translation_key="target_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

_CONNECTION_KEYS = {"unit_id", "active_profile", "last_successful_update", "failed_poll_count"}
_PERFORMANCE_KEYS = {
    "calculated_temperature",
    "compensated_temperature",
    "compressor_frequency",
    "fan_1_speed",
    "fan_2_speed",
    "target_temperature",
}
_VIRTUAL_KEYS = _CONNECTION_KEYS | {"target_temperature"}


async def async_setup_entry(
    hass: HomeAssistant, entry: KaisaiConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Create only entities applicable to the active profile."""
    registry = er.async_get(hass)
    if legacy_id := registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_cop_status"):
        legacy = registry.async_get(legacy_id)
        if legacy is not None and legacy.disabled_by is None:
            registry.async_update_entity(legacy_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION)

    coordinator = entry.runtime_data
    descriptions = []
    for description in DESCRIPTIONS:
        if description.key in _CONNECTION_KEYS and not coordinator.connection_diagnostics_enabled:
            continue
        if (
            description.key in _PERFORMANCE_KEYS
            and not coordinator.performance_diagnostics_enabled
            and not (description.key == "compressor_frequency" and coordinator.price_entity)
        ):
            continue
        if description.key in coordinator.profile.registers or description.key in _VIRTUAL_KEYS:
            descriptions.append(description)
    entities: list[SensorEntity] = [KaisaiSensor(coordinator, description) for description in descriptions]
    if coordinator.fault_monitoring_enabled:
        entities.append(KaisaiActiveFaultSensor(coordinator))
    if coordinator.efficiency is not None:
        entities.extend(
            (
                KaisaiEfficiencySensor(coordinator, "estimated_cop"),
                KaisaiEfficiencySensor(coordinator, "estimated_spf"),
                KaisaiHeatOutputSensor(coordinator),
            )
        )
    if coordinator.control_enabled and coordinator.heating_enabled:
        entities.extend(
            [
                HeatCurveStatusSensor(coordinator),
                HeatCurveValueSensor(
                    coordinator,
                    "indoor_temperature_input",
                    "indoor_temperature_input",
                    "heat_curve_indoor_temperature",
                ),
                AdaptiveLearningPhaseSensor(coordinator),
                AdaptiveEvidenceSensor(coordinator),
                AdaptiveMeasurementSensor(coordinator, "adaptive_room_error", "last_room_error", "°C"),
                AdaptiveMeasurementSensor(coordinator, "adaptive_room_error_slope", "room_error_slope"),
                AdaptiveMeasurementSensor(coordinator, "adaptive_room_error_correlation", "room_error_correlation"),
                AdaptiveMeasurementSensor(coordinator, "adaptive_response_hours", "estimated_response_hours", "h"),
                AdaptiveMeasurementSensor(coordinator, "adaptive_response_gain", "estimated_response_gain"),
                AdaptiveRuleSensor(
                    coordinator, "adaptive_sample_interval", SAMPLE_INTERVAL.total_seconds() / 60, "min"
                ),
                AdaptiveRuleSensor(coordinator, "adaptive_max_gap", MAX_GAP.total_seconds() / 60, "min"),
                AdaptiveRuleSensor(
                    coordinator, "adaptive_observation_period", MIN_OBSERVATION.total_seconds() / 3600, "h"
                ),
                AdaptiveRuleSensor(
                    coordinator, "adaptive_history_window", OBSERVATION_WINDOW.total_seconds() / 3600, "h"
                ),
                AdaptiveRuleSensor(coordinator, "adaptive_starting_point_step", STARTING_POINT_STEP, "°C"),
                AdaptiveRuleSensor(coordinator, "adaptive_curve_step", CURVE_STEP),
                AdaptiveRuleSensor(coordinator, "adaptive_horizon_step", HORIZON_STEP, "h"),
                AdaptiveRuleSensor(coordinator, "adaptive_indoor_factor_step", INDOOR_FACTOR_STEP),
                HeatCurveValueSensor(
                    coordinator,
                    "calculated_heating_target",
                    "calculated_heating_target",
                    "heat_curve_last_target",
                ),
                HeatCurveValueSensor(
                    coordinator,
                    "effective_ambient_temperature",
                    "effective_ambient_temperature",
                    "heat_curve_effective_ambient",
                ),
                HeatCurveValueSensor(
                    coordinator,
                    "forecast_temperature",
                    "forecast_temperature",
                    "heat_curve_forecast_temperature",
                ),
                HeatCurveValueSensor(
                    coordinator,
                    "indoor_correction",
                    "indoor_correction",
                    "heat_curve_indoor_correction",
                ),
            ]
        )
    if coordinator.price_entity:
        for key, unit, decimals in PRICE_SENSORS:
            entities.append(PriceSensor(coordinator, key, unit, decimals))
        for key, value, unit in (
            ("price_horizon", HORIZON_HOURS, "h"),
            ("price_period_support", PRICE_PERIOD_SUPPORT * 100, "%"),
            ("price_ramp_step", RAMP_STEP, "°C"),
            ("price_cop_flow_bin", COP_FLOW_BIN, "°C"),
            ("price_cop_outdoor_bin", COP_OUTDOOR_BIN, "°C"),
            ("price_cop_min_hours", COP_MIN_HOURS, "h"),
            ("price_cop_max_hours", COP_MAX_BUCKET_HOURS, "h"),
            ("price_cop_min_energy", COP_MIN_ENERGY, "kWh"),
            ("price_cop_settle_minutes", COP_SETTLE_MINUTES, "min"),
            ("price_adaptive_cycle_days", ADAPTIVE_CYCLE_DAYS, "d"),
            ("price_adaptive_window_hours", ADAPTIVE_WINDOW_HOURS, "h"),
            ("price_adaptive_settle_hours", ADAPTIVE_SETTLE_HOURS, "h"),
            ("price_min_observation", MIN_BLOCKS * BLOCK_HOURS, "h"),
            ("price_model_history", MAX_BLOCKS * BLOCK_HOURS, "h"),
            ("price_model_block", BLOCK_HOURS, "h"),
            ("price_comfort_margin", COMFORT_MARGIN, "°C"),
            ("price_cop_penalty", COP_BOOST_PENALTY * 100, "%"),
            ("price_fit_error", MAX_FIT_ERROR * 100, "%"),
            ("price_loss_safety_factor", LOSS_SAFETY_FACTOR, None),
            ("price_outdoor_margin", OUTDOOR_SAFETY_MARGIN, "°C"),
            ("price_unforecasted_horizon", UNFORECASTED_HORIZON, "h"),
        ):
            entities.append(AdaptiveRuleSensor(coordinator, key, value, unit))
    async_add_entities(entities)


class KaisaiSensor(KaisaiEntity, SensorEntity):
    """A regular or virtual coordinator-backed sensor."""

    def __init__(self, coordinator, description: Desc):
        super().__init__(coordinator, description.key)
        self.entity_description = description
        if description.key == "maximum_water_outlet_temperature" or (
            coordinator.debug_diagnostics_enabled and description.entity_category == EntityCategory.DIAGNOSTIC
        ):
            self._attr_entity_registry_enabled_default = True

    @property
    def native_value(self):
        key = self.entity_description.key
        if key == "unit_id":
            return self.coordinator.config_entry.data["unit_id"]
        if key == "active_profile":
            return self.coordinator.profile.name
        if key == "last_successful_update":
            return self.coordinator.last_successful_update
        if key == "failed_poll_count":
            return self.coordinator.failed_poll_count
        if key == "target_temperature":
            return self.coordinator.data.get(
                self.coordinator.profile.cool_target_key
                if self.coordinator.data.get("mode") in ("cooling", "hot_water_cooling")
                else self.coordinator.profile.heat_target_key
            )
        return self.coordinator.data.get(key)


class KaisaiActiveFaultSensor(KaisaiEntity, SensorEntity):
    """Human-readable summary of current and repeated Modbus fault bits."""

    _attr_translation_key = "active_fault"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator):
        super().__init__(coordinator, "active_fault")

    @property
    def available(self) -> bool:
        values = [value for key, value in (self.coordinator.data or {}).items() if key.startswith("fault_")]
        return super().available and bool(values) and any(value is not None for value in values)

    @property
    def native_value(self) -> str | None:
        faults = self.coordinator.active_faults
        if not faults:
            return None
        if len(faults) > 1:
            return "Multiple faults"
        fault = faults[0]
        return fault.display_code or fault.definition.name

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        faults = self.coordinator.active_faults
        return {
            "active_codes": [fault.display_code for fault in faults if fault.display_code],
            "active_faults": [fault.definition.name for fault in faults],
            "active_categories": sorted({fault.definition.category.value for fault in faults}),
            "active_sources": [
                {"register": fault.definition.register, "bit": fault.definition.bit} for fault in faults
            ],
            "raw_fault_registers": raw_fault_registers(self.coordinator.data or {}),
        }


class KaisaiHeatOutputSensor(KaisaiEntity, SensorEntity):
    """Estimated water-side thermal power."""

    _attr_translation_key = "estimated_heat_output"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_suggested_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: KaisaiCoordinator) -> None:
        super().__init__(coordinator, self._attr_translation_key)

    @property
    def available(self) -> bool:
        return super().available and self.native_value is not None

    @property
    def native_value(self) -> float | None:
        return (self.coordinator.data or {}).get(self._key)


class KaisaiEfficiencySensor(KaisaiEntity, SensorEntity):
    """Instantaneous or rolling seasonal efficiency based on estimated heat output."""

    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: KaisaiCoordinator, key: str) -> None:
        super().__init__(coordinator, key)
        self._attr_translation_key = key
        if key == "estimated_cop":
            self._attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def available(self) -> bool:
        tracker = self.coordinator.efficiency
        if tracker is None:
            return False
        if self._key == "estimated_spf":
            return tracker.spf is not None
        return tracker.cop is not None and super().available

    @property
    def native_value(self) -> float | None:
        tracker = self.coordinator.efficiency
        if tracker is None:
            return None
        if self._key == "estimated_cop":
            return tracker.cop
        # The device page displays a unitless seasonal ratio as stored.
        spf = tracker.spf
        return round(spf, 1) if spf is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        tracker = self.coordinator.efficiency
        if tracker is None or self._key == "estimated_cop":
            return None
        totals = tracker.totals
        return {
            "estimated_heat_kwh": round(totals.heat_kwh, 3),
            "electrical_energy_kwh": round(totals.electricity_kwh, 3),
            "observed_hours": round(totals.observed_hours, 2),
        }


class HeatCurveStatusSensor(KaisaiLocalConfigEntity, SensorEntity):
    """Explain the selected and effective heating-target control modes."""

    _attr_translation_key = "heat_curve_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options: ClassVar[list[str]] = [
        "manual",
        "active",
        "fallback",
        "learning",
        "suspended",
        "write_error",
    ]
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator):
        super().__init__(coordinator, "heat_curve_status")

    @property
    def native_value(self) -> str:
        return self.coordinator.heat_curve_status

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return dict(self.coordinator.heat_curve_status_details)


class HeatCurveValueSensor(KaisaiLocalConfigEntity, SensorEntity):
    """Expose a numeric intermediate value from heating-target control."""

    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, key: str, translation_key: str, coordinator_attribute: str):
        super().__init__(coordinator, key)
        self._attr_translation_key = translation_key
        self._coordinator_attribute = coordinator_attribute

    @property
    def native_value(self) -> float | None:
        return getattr(self.coordinator, self._coordinator_attribute)


class AdaptiveLearningPhaseSensor(KaisaiLocalConfigEntity, SensorEntity):
    """Expose whether learning is observing, evaluating, or paused."""

    _attr_translation_key = "adaptive_learning_phase"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options: ClassVar[list[str]] = ["paused", "observing", "active"]
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator):
        super().__init__(coordinator, "adaptive_learning_phase")

    @property
    def native_value(self) -> str:
        return self.coordinator.heat_curve_learning_phase


class AdaptiveRuleSensor(KaisaiLocalConfigEntity, SensorEntity):
    """Expose a read-only parameter of the passive learning algorithm."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, key: str, value: float, unit: str | None = None):
        super().__init__(coordinator, key)
        self._attr_translation_key = key
        self._attr_native_value = value
        self._attr_native_unit_of_measurement = unit


class AdaptiveEvidenceSensor(KaisaiLocalConfigEntity, SensorEntity):
    """Observation count with all fixed statistical evidence thresholds."""

    _attr_translation_key = "adaptive_learning_evidence"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator):
        super().__init__(coordinator, "adaptive_learning_evidence")

    @property
    def native_value(self) -> int:
        return len(self.coordinator.adaptive_learning.samples)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return evidence_rules()


class AdaptiveMeasurementSensor(KaisaiLocalConfigEntity, SensorEntity):
    """Expose the observed evidence used for parameter adjustment."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, key: str, attribute: str, unit: str | None = None):
        super().__init__(coordinator, key)
        self._attr_translation_key = key
        self._attr_native_unit_of_measurement = unit
        self._attribute = attribute

    @property
    def native_value(self) -> float | int | None:
        return getattr(self.coordinator.adaptive_learning, self._attribute)


PRICE_SENSORS = (
    ("price_status", None, None),
    ("price_current", "DKK/kWh", 3),
    ("price_current_period", "DKK/kWh", 3),
    ("price_comparison_period", "DKK/kWh", 3),
    ("price_requested_offset", "°C", 1),
    ("price_condition_cop", None, 2),
    ("price_baseline_cop", None, 2),
    ("price_boosted_cop", None, 2),
    ("price_comparison_cop", None, 2),
    ("price_cop_ready_buckets", None, 0),
    ("price_cop_observation_hours", "h", 1),
    ("price_compressor_starts", None, 0),
    ("price_compressor_starts_today", None, 0),
    ("price_compressor_run_minutes", "min", 1),
    ("price_compressor_last_run_minutes", "min", 1),
    ("price_compressor_average_run_minutes", "min", 1),
    ("price_compressor_completed_runs", None, 0),
    ("price_estimated_cop", None, 2),
    ("price_heat_cost", "DKK/kWh", 3),
    ("price_thermal_capacity", "kWh/°C", 2),
    ("price_heat_loss_coefficient", "kW/°C", 3),
    ("price_heat_loss", "kW", 2),
    ("price_stored_heat", "kWh", 2),
    ("price_storage_capacity", "kWh", 2),
    ("price_observation_hours", "h", 1),
    ("price_offset", "°C", 1),
    ("price_expected_saving", "%", 1),
    ("price_saving_per_kwh", "DKK/kWh", 3),
    ("price_cost_today", "DKK", 2),
    ("price_cost_month", "DKK", 2),
    ("price_timing_saving_today", "DKK", 2),
    ("price_timing_saving_month", "DKK", 2),
    ("price_cost_coverage_today", "h", 2),
    ("price_cost_coverage_month", "h", 2),
)


class PriceSensor(KaisaiEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, key, unit, decimals):
        super().__init__(coordinator, key)
        self._attr_translation_key = key
        self._attr_native_unit_of_measurement = unit
        self._attr_suggested_display_precision = decimals
        if key == "price_status":
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = [
                "disabled",
                "inactive",
                "temperature_unavailable",
                "invalid_comfort_band",
                "comfort_priority",
                "learning",
                "adaptive_observation",
                "prices_unavailable",
                "reducing",
                "preheating",
                "normal",
                "target_limit",
                "missing_efficiency_configuration",
                "write_error",
                "compressor_unavailable",
                "compressor_idle",
                "compressor_settling",
                "compressor_short_run",
                "holding",
                "ramping",
            ]

    @property
    def native_value(self):
        if self._key == "price_status":
            return self.coordinator.price_decision.status
        return self.coordinator.price_values.get(self._key)
