"""Config and options flows for KAISAI KHX."""

from __future__ import annotations

import logging
from math import isfinite
from typing import Any, override

import voluptuous as vol
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)
from modbus_connection import ModbusError
from modbus_connection.pymodbus import connect_tcp

from .api import KaisaiKhxDevice
from .const import (
    CONF_CONNECTION_DIAGNOSTICS,
    CONF_CONTROL,
    CONF_COOLING,
    CONF_CURRENT_TEMP_KEY,
    CONF_DEBUG_DIAGNOSTICS,
    CONF_DHW,
    CONF_EFFICIENCY,
    CONF_EFFICIENCY_FLOW,
    CONF_EFFICIENCY_POWER_SENSOR,
    CONF_FAULT_MONITORING,
    CONF_HEATING,
    CONF_INDIVIDUAL_FAULTS,
    CONF_INDOOR_TEMPERATURE_ENTITY,
    CONF_IO_DIAGNOSTICS,
    CONF_MAX_OUTLET_DIAGNOSTIC,
    CONF_PERFORMANCE_DIAGNOSTICS,
    CONF_POWER_STATE_READBACK,
    CONF_POWER_SWITCH,
    CONF_PRICE_ENTITY,
    CONF_PROFILE,
    CONF_SCAN_INTERVAL,
    CONF_UNIT_ID,
    CONF_WEATHER_ENTITY,
    DEFAULT_CURRENT_TEMP_KEY,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DEFAULT_PROFILE,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TIMEOUT,
    DEFAULT_UNIT_ID,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .efficiency import MIN_FLOW_M3H, POWER_UNITS
from .models import KHX_09_PROFILE_ID, KHX_14_PROFILE_ID, KHX_16_PROFILE_ID
from .profile import BUILTIN_PROFILE, get_builtin_profile

_LOGGER = logging.getLogger(__name__)

PROFILE_OPTIONS = [
    {"value": KHX_09_PROFILE_ID, "label": "KAISAI KHX-09PY1"},
    {"value": KHX_14_PROFILE_ID, "label": "KAISAI KHX-14PY3"},
    {"value": KHX_16_PROFILE_ID, "label": "KAISAI KHX-16PY3"},
]
SELECTABLE_PROFILE_IDS = {option["value"] for option in PROFILE_OPTIONS}

FEATURE_DEFAULTS = {
    CONF_HEATING: True,
    CONF_COOLING: True,
    CONF_DHW: False,
    CONF_CONTROL: True,
    CONF_POWER_SWITCH: False,
    CONF_POWER_STATE_READBACK: True,
    CONF_FAULT_MONITORING: True,
    CONF_INDIVIDUAL_FAULTS: False,
    CONF_PERFORMANCE_DIAGNOSTICS: True,
    CONF_IO_DIAGNOSTICS: False,
    CONF_MAX_OUTLET_DIAGNOSTIC: False,
    CONF_CONNECTION_DIAGNOSTICS: True,
    CONF_DEBUG_DIAGNOSTICS: False,
    CONF_EFFICIENCY: False,
}


def _number_box(minimum: float, maximum: float, *, step: float | None = None) -> NumberSelector:
    """Create a boxed number selector."""
    config: NumberSelectorConfig = {
        "min": minimum,
        "max": maximum,
        "mode": NumberSelectorMode.BOX,
    }
    if step is not None:
        config["step"] = step
    return NumberSelector(config)


def _profile_selector(default: str = DEFAULT_PROFILE) -> SelectSelector:
    """Return the exact-model selector; Generic and Custom are intentionally absent."""
    return SelectSelector(SelectSelectorConfig(options=PROFILE_OPTIONS, mode=SelectSelectorMode.DROPDOWN))


def _temperature_sources(dhw_enabled: bool) -> list[dict[str, str]]:
    """Return the permitted climate current-temperature sources."""
    sources = [
        {"value": "water_inlet_temperature", "label": "Water inlet temperature"},
        {"value": "water_outlet_temperature", "label": "Water outlet temperature"},
    ]
    if dhw_enabled:
        sources.append({"value": "water_tank_temperature", "label": "DHW tank temperature"})
    return sources


def connection_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    """Build the connection form used by setup and reconfigure."""
    values = defaults or {}
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=values.get(CONF_HOST, "")): TextSelector(),
            vol.Required(CONF_PORT, default=values.get(CONF_PORT, DEFAULT_PORT)): vol.All(
                _number_box(1, 65535), vol.Coerce(int)
            ),
            vol.Required(CONF_UNIT_ID, default=values.get(CONF_UNIT_ID, DEFAULT_UNIT_ID)): vol.All(
                _number_box(1, 247), vol.Coerce(int)
            ),
            vol.Required(CONF_NAME, default=values.get(CONF_NAME, DEFAULT_NAME)): TextSelector(),
        }
    )


def features_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    """Build the feature form for setup and post-setup options."""
    values = defaults or {}
    return vol.Schema(
        {
            vol.Required(key, default=values.get(key, default)): BooleanSelector()
            for key, default in FEATURE_DEFAULTS.items()
        }
    )


def advanced_schema(defaults: dict[str, Any], *, dhw_enabled: bool) -> vol.Schema:
    """Build polling, temperature-source, and predictive-control options."""
    sources = _temperature_sources(dhw_enabled)
    allowed_sources = {source["value"] for source in sources}
    current_source = defaults.get(CONF_CURRENT_TEMP_KEY, DEFAULT_CURRENT_TEMP_KEY)
    if current_source not in allowed_sources:
        current_source = DEFAULT_CURRENT_TEMP_KEY
    weather_key = (
        vol.Optional(CONF_WEATHER_ENTITY, default=defaults[CONF_WEATHER_ENTITY])
        if defaults.get(CONF_WEATHER_ENTITY)
        else vol.Optional(CONF_WEATHER_ENTITY)
    )
    indoor_key = (
        vol.Optional(
            CONF_INDOOR_TEMPERATURE_ENTITY,
            default=defaults[CONF_INDOOR_TEMPERATURE_ENTITY],
        )
        if defaults.get(CONF_INDOOR_TEMPERATURE_ENTITY)
        else vol.Optional(CONF_INDOOR_TEMPERATURE_ENTITY)
    )
    return vol.Schema(
        {
            vol.Required(
                CONF_SCAN_INTERVAL,
                default=defaults.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            ): vol.All(_number_box(MIN_SCAN_INTERVAL, MAX_SCAN_INTERVAL), vol.Coerce(int)),
            vol.Required(CONF_CURRENT_TEMP_KEY, default=current_source): SelectSelector(
                SelectSelectorConfig(options=sources, mode=SelectSelectorMode.DROPDOWN)
            ),
            weather_key: EntitySelector(EntitySelectorConfig(domain="weather", multiple=False)),
            indoor_key: EntitySelector(
                EntitySelectorConfig(
                    domain="sensor",
                    device_class=SensorDeviceClass.TEMPERATURE,
                    multiple=False,
                )
            ),
            (
                vol.Optional(CONF_PRICE_ENTITY, default=defaults[CONF_PRICE_ENTITY])
                if defaults.get(CONF_PRICE_ENTITY)
                else vol.Optional(CONF_PRICE_ENTITY)
            ): EntitySelector(
                EntitySelectorConfig(filter=[{"domain": "sensor", "integration": "energidataservice"}], multiple=False)
            ),
        }
    )


def _update_advanced_options(options: dict[str, Any], values: dict[str, Any]) -> None:
    """Apply advanced values while allowing optional entity selections to be cleared."""
    options.update(values)
    for key in (CONF_WEATHER_ENTITY, CONF_INDOOR_TEMPERATURE_ENTITY, CONF_PRICE_ENTITY):
        if not values.get(key):
            options.pop(key, None)


def efficiency_schema(profile_id: str, *, saved_flow: float | None = None) -> vol.Schema:
    """Select an electrical meter and enter the circulating flow rate."""
    flow = saved_flow
    if flow is None:
        flow = get_builtin_profile(profile_id).capabilities.nominal_water_flow_m3h
    return vol.Schema(
        {
            vol.Required(CONF_EFFICIENCY_POWER_SENSOR): EntitySelector(
                EntitySelectorConfig(filter=[{"domain": "sensor", "unit_of_measurement": list(POWER_UNITS)}])
            ),
            vol.Required(CONF_EFFICIENCY_FLOW, default=flow if flow is not None else vol.UNDEFINED): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_FLOW_M3H, step=0.01, mode=NumberSelectorMode.BOX, unit_of_measurement="m³/h"
                )
            ),
        }
    )


def _validate_efficiency_input(hass: HomeAssistant, values: dict[str, Any]) -> dict[str, str]:
    """Validate the selected meter and normalize a registry ID to an entity ID."""
    errors = {}
    source = er.async_resolve_entity_id(er.async_get(hass), values[CONF_EFFICIENCY_POWER_SENSOR])
    if source is None or not source.startswith("sensor."):
        errors[CONF_EFFICIENCY_POWER_SENSOR] = "invalid_power_sensor"
    else:
        values[CONF_EFFICIENCY_POWER_SENSOR] = source
        power = hass.states.get(source)
        if power is not None:
            unit = power.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
            waiting_for_first_reading = unit is None and power.state in (STATE_UNKNOWN, STATE_UNAVAILABLE)
            if unit not in POWER_UNITS and not waiting_for_first_reading:
                errors[CONF_EFFICIENCY_POWER_SENSOR] = "invalid_power_sensor"
    flow = values[CONF_EFFICIENCY_FLOW]
    if not isfinite(flow) or flow < MIN_FLOW_M3H:
        errors[CONF_EFFICIENCY_FLOW] = "invalid_flow"
    return errors


async def validate_connection(data: dict[str, Any]) -> str | None:
    """Perform one safe read before accepting a Modbus connection."""
    connection = None
    try:
        connection = await connect_tcp(data[CONF_HOST], port=data[CONF_PORT], timeout=DEFAULT_TIMEOUT)
        device = KaisaiKhxDevice(connection.for_unit(data[CONF_UNIT_ID]), BUILTIN_PROFILE)
        await device.read_register(BUILTIN_PROFILE.registers["power"])
    except ModbusError:
        _LOGGER.debug("Unable to validate KAISAI KHX", exc_info=True)
        return "cannot_connect"
    except Exception:
        _LOGGER.exception("Unexpected setup validation error")
        return "unknown"
    finally:
        if connection is not None:
            await connection.close()
    return None


class KaisaiConfigFlow(ConfigFlow, domain=DOMAIN):
    """Configure one KAISAI KHX Modbus unit."""

    VERSION = 1
    MINOR_VERSION = 2

    _setup_data: dict[str, Any]
    _setup_options: dict[str, Any]

    @staticmethod
    @override
    def async_get_options_flow(config_entry):
        return KaisaiOptionsFlow()

    @override
    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            unique = f"{user_input[CONF_HOST]}:{user_input[CONF_PORT]}:{user_input[CONF_UNIT_ID]}"
            await self.async_set_unique_id(unique)
            self._abort_if_unique_id_configured()
            if error := await validate_connection(user_input):
                errors["base"] = error
            else:
                self._setup_data = dict(user_input)
                self._setup_options = {}
                return await self.async_step_profile()
        return self.async_show_form(step_id="user", data_schema=connection_schema(), errors=errors)

    async def async_step_profile(self, user_input=None):
        """Select one exact built-in model."""
        if user_input is not None:
            self._setup_data[CONF_PROFILE] = user_input[CONF_PROFILE]
            return await self.async_step_features()
        return self.async_show_form(
            step_id="profile",
            data_schema=vol.Schema({vol.Required(CONF_PROFILE, default=DEFAULT_PROFILE): _profile_selector()}),
        )

    async def async_step_features(self, user_input=None):
        """Choose operational and diagnostic features for the selected model."""
        if user_input is not None:
            self._setup_options.update(user_input)
            return await self.async_step_advanced()
        return self.async_show_form(
            step_id="features",
            data_schema=features_schema(),
        )

    async def async_step_advanced(self, user_input=None):
        """Configure polling, climate temperature, and predictive inputs."""
        dhw_enabled = self._setup_options.get(CONF_DHW, False)
        sources = _temperature_sources(dhw_enabled)
        allowed_sources = {source["value"] for source in sources}
        if user_input is not None:
            values = dict(user_input)
            if values[CONF_CURRENT_TEMP_KEY] not in allowed_sources:
                values[CONF_CURRENT_TEMP_KEY] = DEFAULT_CURRENT_TEMP_KEY
            _update_advanced_options(self._setup_options, values)
            if self._setup_options.get(CONF_EFFICIENCY, False):
                return await self.async_step_efficiency()
            return self._async_finish_setup()
        return self.async_show_form(
            step_id="advanced",
            data_schema=advanced_schema(self._setup_options, dhw_enabled=dhw_enabled),
        )

    async def async_step_efficiency(self, user_input=None):
        """Configure the optional efficiency calculation."""
        errors = {}
        if user_input is not None:
            errors = _validate_efficiency_input(self.hass, user_input)
            if not errors:
                self._setup_options.update(user_input)
                return self._async_finish_setup()
        return self.async_show_form(
            step_id="efficiency",
            data_schema=self.add_suggested_values_to_schema(
                efficiency_schema(self._setup_data[CONF_PROFILE]), user_input
            ),
            errors=errors,
        )

    def _async_finish_setup(self) -> ConfigFlowResult:
        """Create the completed entry."""
        data = dict(self._setup_data)
        title = data.pop(CONF_NAME)
        return self.async_create_entry(title=title, data=data, options=self._setup_options)

    async def async_step_reconfigure(self, user_input=None):
        """Reconfigure the endpoint while keeping the original model locked."""
        entry = self._get_reconfigure_entry()
        defaults = {**entry.data, CONF_NAME: entry.title}
        errors = {}
        if user_input is not None:
            unique = f"{user_input[CONF_HOST]}:{user_input[CONF_PORT]}:{user_input[CONF_UNIT_ID]}"
            if any(
                other.entry_id != entry.entry_id and other.unique_id == unique
                for other in self._async_current_entries()
            ):
                return self.async_abort(reason="already_configured")
            if error := await validate_connection(user_input):
                errors["base"] = error
            else:
                data = dict(user_input)
                title = data.pop(CONF_NAME)
                data[CONF_PROFILE] = entry.data.get(CONF_PROFILE, DEFAULT_PROFILE)
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=unique,
                    title=title,
                    data_updates=data,
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=connection_schema(defaults),
            errors=errors,
        )


class KaisaiOptionsFlow(OptionsFlowWithReload):
    """Edit feature and advanced options, then reload the entry."""

    _updated_options: dict[str, Any]

    @override
    async def async_step_init(self, user_input=None):
        """Choose the same features offered during initial setup."""
        if user_input is not None:
            self._updated_options = {**self.config_entry.options, **user_input}
            return await self.async_step_advanced()
        return self.async_show_form(
            step_id="init",
            data_schema=features_schema(dict(self.config_entry.options)),
        )

    async def async_step_advanced(self, user_input=None):
        """Choose polling, current-temperature, and predictive options."""
        dhw_enabled = self._updated_options.get(CONF_DHW, False)
        sources = _temperature_sources(dhw_enabled)
        allowed_sources = {source["value"] for source in sources}
        if user_input is not None:
            values = dict(user_input)
            if values[CONF_CURRENT_TEMP_KEY] not in allowed_sources:
                values[CONF_CURRENT_TEMP_KEY] = DEFAULT_CURRENT_TEMP_KEY
            _update_advanced_options(self._updated_options, values)
            if self._updated_options.get(CONF_EFFICIENCY, False):
                return await self.async_step_efficiency()
            return self.async_create_entry(data=self._updated_options)
        return self.async_show_form(
            step_id="advanced",
            data_schema=advanced_schema(self._updated_options, dhw_enabled=dhw_enabled),
        )

    async def async_step_efficiency(self, user_input=None):
        """Edit calibration or the meter for efficiency tracking."""
        errors = {}
        if user_input is not None:
            errors = _validate_efficiency_input(self.hass, user_input)
            if not errors:
                self._updated_options.update(user_input)
                return self.async_create_entry(data=self._updated_options)
        return self.async_show_form(
            step_id="efficiency",
            data_schema=self.add_suggested_values_to_schema(
                efficiency_schema(
                    self.config_entry.data.get(CONF_PROFILE, DEFAULT_PROFILE),
                    saved_flow=self._updated_options.get(CONF_EFFICIENCY_FLOW),
                ),
                self._updated_options if user_input is None else user_input,
            ),
            errors=errors,
        )
