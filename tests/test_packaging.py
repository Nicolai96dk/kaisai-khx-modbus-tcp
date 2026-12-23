"""Distribution metadata tests."""

import json
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_manifest_uses_owned_modbus_connection_transport() -> None:
    manifest = json.loads((ROOT / "custom_components/kaisai_khx/manifest.json").read_text())
    assert manifest["domain"] == "kaisai_khx"
    assert "modbus_connection" not in manifest.get("dependencies", [])
    assert "modbus-connection[pymodbus]>=3.8.1,<5" in manifest["requirements"]


def test_hacs_and_translation_metadata() -> None:
    hacs = json.loads((ROOT / "hacs.json").read_text())
    strings = json.loads((ROOT / "custom_components/kaisai_khx/strings.json").read_text())
    translation = json.loads((ROOT / "custom_components/kaisai_khx/translations/en.json").read_text())
    assert hacs["homeassistant"] == "2026.8.0"
    assert strings["title"] == translation["title"]
    assert strings == translation
    assert "reconfigure" in strings["config"]["step"]
    assert "features" in strings["config"]["step"]
    assert "advanced" in strings["config"]["step"]
    assert set(strings["options"]["step"]["init"]["data"]) == {
        "heating_enabled",
        "cooling_enabled",
        "dhw_enabled",
        "control_enabled",
        "power_switch_enabled",
        "power_state_readback_enabled",
        "enable_fault_monitoring",
        "individual_fault_sensors_enabled",
        "performance_diagnostics_enabled",
        "io_diagnostics_enabled",
        "max_outlet_diagnostic_enabled",
        "connection_diagnostics_enabled",
        "debug_diagnostics_enabled",
        "efficiency_enabled",
    }
    assert set(strings["options"]["step"]["advanced"]["data"]) == {
        "scan_interval",
        "current_temperature_register",
        "weather_entity",
        "indoor_temperature_entity",
        "price_entity",
    }
    for flow_type in ("config", "options"):
        assert set(strings[flow_type]["step"]["efficiency"]["data"]) == {
            "efficiency_power_sensor",
            "efficiency_flow_m3h",
        }
    assert "active_fault" in strings["entity"]["sensor"]
    assert "fault" in strings["entity"]["binary_sensor"]
    assert "heat_curve" not in strings["entity"]["switch"]
    assert "heat_curve_mode" in strings["entity"]["select"]
    assert "reset_adaptive_learning" in strings["entity"]["button"]
    assert {
        "heat_curve_starting_point",
        "heat_curve_curve",
        "heat_curve_high_limit",
        "heat_curve_low_limit",
        "prediction_horizon",
        "indoor_target_temperature",
        "indoor_compensation_factor",
        "indoor_compensation_limit",
        "indoor_temperature_tolerance",
    } <= strings["entity"]["number"].keys()
    assert {
        "heat_curve_status",
        "calculated_heating_target",
        "effective_ambient_temperature",
        "forecast_temperature",
        "indoor_correction",
        "indoor_temperature_input",
        "adaptive_observation_period",
        "adaptive_sample_interval",
        "adaptive_starting_point_step",
        "adaptive_curve_step",
        "adaptive_horizon_step",
        "adaptive_indoor_factor_step",
        "adaptive_learning_phase",
    } <= strings["entity"]["sensor"].keys()
    assert "invalid_heat_curve_limits" in strings["exceptions"]
    assert "invalid_heat_curve_value" in strings["exceptions"]
    assert (ROOT / "custom_components/kaisai_khx/brand/icon.png").is_file()
    assert hacs["zip_release"] is True
    assert hacs["filename"] == "kaisai_khx.zip"


def test_entity_enablement_matches_safety_requirements() -> None:
    integration = ROOT / "custom_components/kaisai_khx"
    sensor_source = (integration / "sensor.py").read_text()
    binary_sensor_source = (integration / "binary_sensor.py").read_text()
    assert 'translation_key = "active_fault"' in sensor_source
    assert 'translation_key = "fault"' in binary_sensor_source
    assert "entity_registry_enabled_default=False" in sensor_source
    assert "entity_registry_enabled_default = False" in binary_sensor_source


def test_setup_exposes_only_exact_models_and_selected_features() -> None:
    source = (ROOT / "custom_components/kaisai_khx/config_flow.py").read_text()
    assert "async_step_profile" in source
    assert "async_step_features" in source
    assert "async_step_advanced" in source
    assert "GENERIC_PROFILE_ID" not in source
    assert "CUSTOM_PROFILE" not in source
    assert "KHX_09_PROFILE_ID" in source
    assert "KHX_14_PROFILE_ID" in source
    assert "KHX_16_PROFILE_ID" in source
    for feature in (
        "CONF_HEATING",
        "CONF_COOLING",
        "CONF_DHW",
        "CONF_CONTROL",
        "CONF_FAULT_MONITORING",
        "CONF_DEBUG_DIAGNOSTICS",
    ):
        assert feature in source
    assert "include_profile" not in source
    assert "data_schema=connection_schema(defaults)" in source
    assert "data[CONF_PROFILE] = entry.data.get" in source


def test_post_setup_options_repeat_features_then_advanced() -> None:
    source = (ROOT / "custom_components/kaisai_khx/config_flow.py").read_text()
    readme = (ROOT / "README.md").read_text()

    assert "class KaisaiOptionsFlow(OptionsFlowWithReload)" in source
    assert "data_schema=features_schema(dict(self.config_entry.options))" in source
    assert "return await self.async_step_advanced()" in source
    assert "data_schema=advanced_schema(self._updated_options" in source
    assert "features such as DHW" in readme
    assert "selected model is intentionally locked after setup" in readme


def test_number_selector_never_receives_a_null_step() -> None:
    """A null selector step prevents Home Assistant from loading the first form."""
    source = (ROOT / "custom_components/kaisai_khx/config_flow.py").read_text()
    assert "step=step" not in source
    assert "if step is not None:" in source
    assert 'config["step"] = step' in source


def test_release_versions_match() -> None:
    manifest = json.loads((ROOT / "custom_components/kaisai_khx/manifest.json").read_text())
    const_source = (ROOT / "custom_components/kaisai_khx/const.py").read_text()
    release_workflow = (ROOT / ".github/workflows/release.yml").read_text()
    version = manifest["version"]
    assert f'VERSION = "{version}"' in const_source
    assert f"## {version} — " in (ROOT / "CHANGELOG.md").read_text()
    assert '--title "${GITHUB_REF_NAME}"' in release_workflow


def test_rs485_gateway_requirements_are_documented() -> None:
    readme = (ROOT / "README.md").read_text()
    strings = json.loads((ROOT / "custom_components/kaisai_khx/strings.json").read_text())
    first_step = strings["config"]["step"]["user"]

    assert "do **not** have Ethernet or Modbus TCP built in" in readme
    assert "Modbus TCP to RTU" in readme
    assert "RS485 TO POE ETH (B)" in readme
    assert "```mermaid" in readme
    assert "#### Network" in readme
    assert "#### Serial" in readme
    assert "#### Advanced" in readme
    assert "#### Multi-host" in readme
    assert "| Baud Rate | 9600 |" in readme
    assert "| Section | Setting |" not in readme
    assert "## Disclaimer" in readme
    assert first_step["data"]["host"] == "Gateway host/IP"
    assert "no built-in Modbus TCP" in first_step["description"]


def test_no_generic_write_surface_exists() -> None:
    integration = ROOT / "custom_components/kaisai_khx"
    source = "\n".join(path.read_text() for path in integration.glob("*.py"))
    assert "async_register_service" not in source
    assert "write_register_service" not in source
    assert "SEMANTIC_WRITE_ALLOWLIST" in (integration / "profile.py").read_text()
    heat_curve = (integration / "heat_curve.py").read_text()
    coordinator = (integration / "coordinator.py").read_text()
    assert "self.profile.heat_target_key, target" in coordinator
    assert "write_register" not in heat_curve
    button = (integration / "button.py").read_text()
    assert "device.write" not in button
    assert "async_reset_adaptive_learning" in button


def test_heat_curve_status_attributes_are_decision_focused() -> None:
    """Guard the public status schema without requiring the HA runtime."""
    import ast

    source = (ROOT / "custom_components/kaisai_khx/coordinator.py").read_text()
    module = ast.parse(source)
    expected = {
        "selected_mode",
        "effective_mode",
        "reason",
        "explanation",
        "weather_entity",
        "forecast_last_success",
        "forecast_error",
        "indoor_sensor",
        "last_applied_target",
        "last_write_time",
        "last_error",
        "learning_updates",
        "learning_last_update",
        "learning_last_adjustment",
        "target_limit",
    }

    def is_status_details(node: ast.AST) -> bool:
        return isinstance(node, ast.Attribute) and node.attr == "heat_curve_status_details"

    assignments = [
        node.value
        for node in ast.walk(module)
        if isinstance(node, ast.Assign) and any(is_status_details(target) for target in node.targets)
    ]
    assert len(assignments) == 1
    assert isinstance(assignments[0], ast.Dict)
    assert {key.value for key in assignments[0].keys if isinstance(key, ast.Constant)} == expected

    # Reset, successful writes and failed writes must not reintroduce duplicates.
    for node in ast.walk(module):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "update"
            and is_status_details(node.func.value)
        ):
            assert isinstance(node.args[0], ast.Dict)
            assert {key.value for key in node.args[0].keys if isinstance(key, ast.Constant)} <= expected

    # Every caller can only pass the explicit decision inputs.
    for node in ast.walk(module):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_set_heat_curve_status"
        ):
            assert {keyword.arg for keyword in node.keywords} <= {
                "effective_mode",
                "reason",
                "explanation",
                "target_limit",
            }
