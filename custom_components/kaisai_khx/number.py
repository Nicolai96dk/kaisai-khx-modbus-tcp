"""Number entities for KAISAI KHX."""

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import KaisaiConfigEntry
from .entity import KaisaiEntity, KaisaiLocalConfigEntity
from .heat_curve import (
    HEAT_CURVE_CURVE_MAX,
    HEAT_CURVE_CURVE_MIN,
    HEAT_CURVE_TEMPERATURE_MAX,
    HEAT_CURVE_TEMPERATURE_MIN,
    INDOOR_FACTOR_MAX,
    INDOOR_LIMIT_MAX,
    INDOOR_TARGET_MAX,
    INDOOR_TARGET_MIN,
    PREDICTION_HORIZON_MAX,
    PREDICTION_HORIZON_MIN,
    HeatCurveSetting,
)

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: KaisaiConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities: list[NumberEntity] = []
    if coordinator.control_enabled and coordinator.dhw_enabled:
        entities.append(DhwTarget(coordinator))
    if coordinator.control_enabled and coordinator.heating_enabled:
        entities.extend(
            [
                HeatCurveNumber(
                    coordinator,
                    "starting_point",
                    "heat_curve_starting_point",
                    HEAT_CURVE_TEMPERATURE_MIN,
                    HEAT_CURVE_TEMPERATURE_MAX,
                    0.5,
                    temperature=True,
                ),
                HeatCurveNumber(
                    coordinator,
                    "curve",
                    "heat_curve_curve",
                    HEAT_CURVE_CURVE_MIN,
                    HEAT_CURVE_CURVE_MAX,
                    0.01,
                ),
                HeatCurveNumber(
                    coordinator,
                    "high_limit",
                    "heat_curve_high_limit",
                    HEAT_CURVE_TEMPERATURE_MIN,
                    HEAT_CURVE_TEMPERATURE_MAX,
                    0.5,
                    temperature=True,
                ),
                HeatCurveNumber(
                    coordinator,
                    "low_limit",
                    "heat_curve_low_limit",
                    HEAT_CURVE_TEMPERATURE_MIN,
                    HEAT_CURVE_TEMPERATURE_MAX,
                    0.5,
                    temperature=True,
                ),
                HeatCurveNumber(
                    coordinator,
                    "prediction_horizon",
                    "prediction_horizon",
                    PREDICTION_HORIZON_MIN,
                    PREDICTION_HORIZON_MAX,
                    1,
                    unit=UnitOfTime.HOURS,
                ),
                HeatCurveNumber(
                    coordinator,
                    "indoor_target",
                    "indoor_target_temperature",
                    INDOOR_TARGET_MIN,
                    INDOOR_TARGET_MAX,
                    0.1,
                    temperature=True,
                ),
                HeatCurveNumber(
                    coordinator,
                    "indoor_compensation_factor",
                    "indoor_compensation_factor",
                    0,
                    INDOOR_FACTOR_MAX,
                    0.1,
                ),
                HeatCurveNumber(
                    coordinator,
                    "indoor_compensation_limit",
                    "indoor_compensation_limit",
                    0,
                    INDOOR_LIMIT_MAX,
                    0.5,
                    temperature=True,
                ),
                HeatCurveNumber(
                    coordinator,
                    "indoor_temperature_tolerance",
                    "indoor_temperature_tolerance",
                    0,
                    1,
                    0.1,
                    unit=UnitOfTemperature.CELSIUS,
                ),
            ]
        )
    if coordinator.price_entity and coordinator.control_enabled and coordinator.heating_enabled:
        for setting, low, high, step, unit in (
            ("price_room_min", INDOOR_TARGET_MIN, INDOOR_TARGET_MAX, 0.1, "°C"),
            ("price_room_max", INDOOR_TARGET_MIN, INDOOR_TARGET_MAX, 0.1, "°C"),
            ("price_max_boost", 0, 5, 0.5, "°C"),
            ("price_max_reduction", 0, 5, 0.5, "°C"),
            ("price_min_saving", 0, 100, 1, "%"),
            ("price_period_hours", 1, 4, 1, "h"),
            ("price_ramp_interval_minutes", 15, 120, 5, "min"),
            ("price_direction_hold_minutes", 30, 180, 15, "min"),
            ("price_min_run_minutes", 10, 60, 5, "min"),
        ):
            entities.append(HeatCurveNumber(coordinator, setting, setting, low, high, step, unit=unit))
    async_add_entities(entities)


class DhwTarget(KaisaiEntity, NumberEntity):
    _attr_translation_key = "dhw_target_temperature"
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator):
        super().__init__(coordinator, "dhw_target_temperature_number")
        d = coordinator.profile.registers["dhw_target_temperature"]
        self._attr_native_min_value = max(d.minimum or 10, 5)
        self._attr_native_max_value = min(d.maximum or 60, 65)
        self._attr_native_step = d.step or 0.5

    @property
    def native_value(self):
        return self.coordinator.data.get("dhw_target_temperature")

    async def async_set_native_value(self, value):
        await self.coordinator.async_write("dhw_target_temperature", value)


class HeatCurveNumber(KaisaiLocalConfigEntity, NumberEntity):
    """One persistent heat-curve input."""

    _attr_mode = NumberMode.SLIDER

    def __init__(
        self,
        coordinator,
        setting: HeatCurveSetting,
        translation_key: str,
        minimum: float,
        maximum: float,
        step: float,
        *,
        temperature: bool = False,
        unit: str | None = None,
    ) -> None:
        super().__init__(coordinator, f"heat_curve_{setting}")
        self._setting = setting
        self._attr_translation_key = translation_key
        self._attr_native_min_value = minimum
        self._attr_native_max_value = maximum
        self._attr_native_step = step
        if temperature:
            self._attr_device_class = NumberDeviceClass.TEMPERATURE
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
        elif unit:
            self._attr_native_unit_of_measurement = unit

    @property
    def native_value(self) -> float:
        return float(getattr(self.coordinator.heat_curve, self._setting))

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_heat_curve_setting(self._setting, value)
