"""Kaisai KHX Modbus TCP integration."""

from dataclasses import replace

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from modbus_connection import ModbusError
from modbus_connection.pymodbus import connect_tcp

from .adaptive import ADAPTIVE_STORAGE_VERSION, adaptive_storage_key
from .api import KaisaiKhxDevice
from .const import (
    CONF_BASE_PROFILE,
    CONF_COOLING,
    CONF_CURRENT_TEMP_KEY,
    CONF_CUSTOM_REGISTERS,
    CONF_DEBUG_DIAGNOSTICS,
    CONF_DHW,
    CONF_EFFICIENCY,
    CONF_EFFICIENCY_FLOW,
    CONF_EFFICIENCY_POWER_SENSOR,
    CONF_ELECTRICAL_PHASE,
    CONF_FAN_2,
    CONF_FAN_COUNT,
    CONF_FAULT_MONITORING,
    CONF_HEATING,
    CONF_INDIVIDUAL_FAULTS,
    CONF_IO_DIAGNOSTICS,
    CONF_MAX_OUTLET_DIAGNOSTIC,
    CONF_PERFORMANCE_DIAGNOSTICS,
    CONF_POWER_STATE_READBACK,
    CONF_PRICE_ENTITY,
    CONF_PROFILE,
    CONF_TIMEOUT,
    CONF_UNIT_ID,
    CUSTOM_PROFILE,
    DEFAULT_CURRENT_TEMP_KEY,
    DEFAULT_PORT,
    DEFAULT_PROFILE,
    DEFAULT_TIMEOUT,
    DEFAULT_UNIT_ID,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import KaisaiConfigEntry, KaisaiCoordinator
from .efficiency import EFFICIENCY_STORAGE_VERSION, EfficiencyTracker, efficiency_storage_key
from .heat_curve import HEAT_CURVE_STORAGE_VERSION, heat_curve_storage_key
from .models import GENERIC_PROFILE_ID
from .price import price_storage_key
from .profile import get_builtin_profile, profile_for_capabilities, profile_with_overrides


async def async_setup_entry(hass: HomeAssistant, entry: KaisaiConfigEntry) -> bool:
    try:
        connection = await connect_tcp(
            entry.data[CONF_HOST],
            port=entry.data.get(CONF_PORT, DEFAULT_PORT),
            timeout=entry.options.get(CONF_TIMEOUT, DEFAULT_TIMEOUT),
            message_spacing=entry.options.get("message_spacing", 0.0),
        )
    except ModbusError as exc:
        raise ConfigEntryNotReady("Unable to connect to the Modbus TCP device") from exc
    entry.async_on_unload(connection.close)
    selected_profile = entry.data.get(CONF_PROFILE, DEFAULT_PROFILE)
    if selected_profile == CUSTOM_PROFILE:
        # Compatibility only for v0.1 entries. Custom profiles are no longer
        # offered in setup or options.
        base_profile_id = entry.options.get(CONF_BASE_PROFILE, GENERIC_PROFILE_ID)
        profile = profile_with_overrides(
            entry.options.get(CONF_CUSTOM_REGISTERS),
            entry.options.get(CONF_CURRENT_TEMP_KEY),
            force_custom=True,
            base_profile_id=base_profile_id,
            capability_overrides={
                "electrical_phase": entry.options.get(CONF_ELECTRICAL_PHASE),
                "fan_count": entry.options.get(CONF_FAN_COUNT),
                "supports_fan_2": entry.options.get(CONF_FAN_2),
                "enable_fault_monitoring": entry.options.get(CONF_FAULT_MONITORING),
            },
        )
    else:
        # The legacy generic profile remains loadable, but is not selectable.
        profile = get_builtin_profile(selected_profile)
        profile = replace(
            profile,
            current_temperature_key=entry.options.get(CONF_CURRENT_TEMP_KEY, DEFAULT_CURRENT_TEMP_KEY),
        )
    efficiency = None
    if entry.options.get(CONF_EFFICIENCY, False):
        efficiency = EfficiencyTracker.from_calibration(
            entry.options.get(CONF_EFFICIENCY_POWER_SENSOR),
            entry.options.get(CONF_EFFICIENCY_FLOW),
        )
    profile = profile_for_capabilities(
        profile,
        dhw_enabled=entry.options.get(CONF_DHW, False),
        fan_2_enabled=entry.options.get(CONF_FAN_2, False),
        heating_enabled=entry.options.get(CONF_HEATING, True),
        cooling_enabled=entry.options.get(CONF_COOLING, True),
        power_state_readback_enabled=entry.options.get(CONF_POWER_STATE_READBACK, True),
        fault_monitoring_enabled=(
            entry.options.get(CONF_FAULT_MONITORING, True) or entry.options.get(CONF_INDIVIDUAL_FAULTS, False)
        ),
        performance_diagnostics_enabled=entry.options.get(CONF_PERFORMANCE_DIAGNOSTICS, True),
        io_diagnostics_enabled=entry.options.get(CONF_IO_DIAGNOSTICS, False),
        max_outlet_diagnostic_enabled=entry.options.get(CONF_MAX_OUTLET_DIAGNOSTIC, False),
        debug_diagnostics_enabled=entry.options.get(CONF_DEBUG_DIAGNOSTICS, False),
        efficiency_enabled=efficiency is not None,
        price_optimization_enabled=bool(entry.options.get(CONF_PRICE_ENTITY)),
    )
    device = KaisaiKhxDevice(connection.for_unit(entry.data.get(CONF_UNIT_ID, DEFAULT_UNIT_ID)), profile)
    coordinator = KaisaiCoordinator(hass, entry, connection, device, profile)
    entry.runtime_data = coordinator
    await coordinator.async_load_heat_curve()
    if efficiency is not None:
        await coordinator.async_load_efficiency(efficiency)
    await coordinator.async_load_price()
    await coordinator.async_config_entry_first_refresh()
    entity_registry = er.async_get(hass)
    if old_heat_curve_switch := entity_registry.async_get_entity_id(
        "switch",
        DOMAIN,
        f"{entry.entry_id}_heat_curve_enabled",
    ):
        entity_registry.async_remove(old_heat_curve_switch)
    if coordinator.efficiency is not None:
        entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, coordinator.async_finish_efficiency))
    if coordinator.price_entity:
        entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, coordinator.async_finish_price))
    for obsolete in ("learned_correction", "adaptive_learning_confidence"):
        if entity_id := entity_registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{obsolete}"):
            entity_registry.async_remove(entity_id)
    entry.async_on_unload(
        connection.on_connection_lost(lambda: hass.config_entries.async_schedule_reload(entry.entry_id))
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: KaisaiConfigEntry) -> bool:
    await entry.runtime_data.async_flush_adaptive_learning()
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.async_finish_price()
    await entry.runtime_data.async_finish_efficiency()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove persisted control and efficiency data with the entry."""
    if isinstance(runtime_data := getattr(entry, "runtime_data", None), KaisaiCoordinator):
        await runtime_data.async_remove_persistent_control_data()
    else:
        await Store[dict[str, object]](
            hass,
            HEAT_CURVE_STORAGE_VERSION,
            heat_curve_storage_key(entry.entry_id),
        ).async_remove()
        await Store[dict[str, object]](
            hass,
            ADAPTIVE_STORAGE_VERSION,
            adaptive_storage_key(entry.entry_id),
        ).async_remove()
    await Store[dict[str, object]](hass, 1, price_storage_key(entry.entry_id)).async_remove()
    await Store[dict[str, object]](
        hass, EFFICIENCY_STORAGE_VERSION, efficiency_storage_key(entry.entry_id)
    ).async_remove()
