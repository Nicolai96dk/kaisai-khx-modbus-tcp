![Kaisai KHX Modbus TCP](assets/banner.png)

# Kaisai KHX Modbus TCP

[![Validate](https://github.com/Nicolai96dk/kaisai-khx-modbus-tcp/actions/workflows/validate.yml/badge.svg)](https://github.com/Nicolai96dk/kaisai-khx-modbus-tcp/actions/workflows/validate.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories/)
[![GitHub release](https://img.shields.io/github/v/release/Nicolai96dk/kaisai-khx-modbus-tcp)](https://github.com/Nicolai96dk/kaisai-khx-modbus-tcp/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A UI-configured Home Assistant custom integration for KAISAI KHX R290 heat pumps.

## Supported model profiles

The integration provides immutable built-in profiles for:

| Profile | Supply | Fans | Max input | Reference water flow | Status |
|---|---:|---:|---:|---:|---|
| KAISAI KHX-09PY1 | 220–240 V / 50 Hz | 1 | 3.0 kW | 1.0 m³/h | Development reference |
| KAISAI KHX-14PY3 | 380–415 V / 3N~ / 50 Hz | 1 | 5.3 kW | 1.7 m³/h | Documentation-derived |
| KAISAI KHX-16PY3 | 380–415 V / 3N~ / 50 Hz | 2 | 9.0 kW | 2.9 m³/h | Documentation-derived |

All models use one common manual-derived register map plus separate capability metadata. KHX-09PY1 and KHX-14PY3 do not create Fan 2 entities. KHX-16PY3 does. The documented physical fan ranges are retained as profile metadata, but Modbus fan registers remain unitless raw values because the protocol does not identify them as RPM.

Only KHX-09PY1 is the development reference. The KHX-14PY3 and KHX-16PY3 profiles come from the shared technical manual and need real-device verification. Firmware may differ.

## Architecture

KAISAI KHX heat pumps do **not** have Ethernet or Modbus TCP built in. The heat-pump controller exposes Modbus RTU over its physical RS485 connection. This integration therefore requires an external RS485-to-Ethernet gateway that converts Modbus TCP requests from Home Assistant to Modbus RTU on the KHX bus.

The integration currently owns one TCP connection per configured heat pump to that external gateway through Home Assistant's `modbus-connection` Python package and its pymodbus backend. It does not depend on a nonexistent Home Assistant `modbus_connection` integration. Device logic accepts only the backend-neutral `ModbusUnit` protocol, keeping transport code isolated for a future shared Core connection API.

```mermaid
flowchart LR
    HA["`Home Assistant
    KAISAI KHX integration
    Owns the TCP connection`"]

    GATEWAY["`RS485-to-Ethernet gateway
    For example, Waveshare RS485 TO ETH (B)
    Converts Modbus TCP to Modbus RTU`"]

    KHX["`KAISAI KHX heat pump
    Modbus RTU device
    No built-in Modbus TCP`"]

    HA ==>|"Ethernet · Modbus TCP · port 502"| GATEWAY
    GATEWAY ==>|"RS485 cable · Modbus RTU · 9600 baud · 8N1"| KHX
```

## Disclaimer

This is an independent, unofficial project and is not affiliated with, endorsed by, or supported by KAISAI, Klima-Therm, Waveshare, or Home Assistant.

Use this integration and the associated wiring and gateway configuration entirely at your own risk. Incorrect wiring, configuration, register mappings, or Modbus commands may cause unexpected operation, equipment damage, loss of heating or hot water, or unsafe conditions.

Always verify compatibility with the exact heat-pump model, firmware, register documentation, and gateway in use. Electrical and RS485 installation must comply with local regulations and, where required, be performed by a qualified installer.

This integration must not be used as a safety, protection, emergency, or frost-protection system. The heat pump's built-in protections and manufacturer-approved controls must remain operational.

The authors and contributors accept no responsibility for damage, loss, injury, additional energy consumption, or equipment malfunction resulting from use of this project.

## Installation and setup

### HACS installation

1. Open HACS in Home Assistant.
2. Select **Integrations**.
3. Open the three-dot menu and choose **Custom repositories**.
4. Add `https://github.com/Nicolai96dk/kaisai-khx-modbus-tcp` with category **Integration**.
5. Search for **Kaisai KHX Modbus TCP**, install it, and restart Home Assistant.
6. Open **Settings → Devices & services → Add integration → Kaisai KHX Modbus TCP**.

For a manual installation, copy `custom_components/kaisai_khx` into Home Assistant's `custom_components` directory and restart.

Setup asks for the gateway connection, one of the three exact models, and the features to enable. On the first screen, **Gateway host/IP** is the address of the external RS485 gateway—not an address belonging to the heat pump. The port is the gateway's Modbus TCP listening port, normally `502`, and Unit ID is the KHX Modbus RTU slave address, normally `1`. Advanced options include the polling interval, the climate entity's current-temperature source, an optional Home Assistant weather entity for predictive control, and an optional indoor temperature sensor for indoor compensation. The climate source can be water inlet, water outlet (default), or DHW tank temperature when DHW is enabled.

The feature page supports Heating, Cooling, optional DHW, monitoring-only operation, a separate power switch, actual power-state readback, fault monitoring, individual fault sensors, performance diagnostics, hardware input/output diagnostics, the read-only maximum outlet-temperature diagnostic, connection diagnostics, **Debug diagnostics**, and optional COP and seasonal efficiency estimates. Debug diagnostics enables every applicable diagnostic entity for the selected model without expanding write access. Fan 2 remains model-controlled.

### RS485-to-Ethernet gateway

A compatible gateway must act as a Modbus TCP-to-RTU bridge. One example is the [Waveshare RS485 TO POE ETH (B)](https://www.waveshare.com/wiki/RS485_TO_ETH_%28B%29); other gateways can be used when they provide equivalent protocol conversion and serial settings.

The following Waveshare configuration is derived from a working KHX installation:

#### Network

| Setting | Value | Notes |
|---|---:|---|
| Work Mode | TCP Server | Home Assistant connects to the gateway |
| Device Port | 502 | Enter this as **Port** in the integration |
| Device Web Port | 80 | Gateway administration only |
| Device IP | User-specific | Enter this address as **Gateway host/IP**; keep it stable with a DHCP reservation or static configuration |
| Subnet Mask | Network-specific | Example: `255.255.255.0` |
| Gateway | User-specific | The router/gateway for the local network |
| IP mode | DHCP | The working example uses DHCP; a reservation is recommended |
| Destination IP/DNS | User-specific | Not used by this integration when the converter operates as a TCP server |
| Destination Port | 4196 | Shown in the working example; not used by this integration in TCP Server mode |

#### Serial

| Setting | Value | Notes |
|---|---:|---|
| Baud Rate | 9600 | Must match the KHX RS485 bus |
| Databits | 8 | 8N1 |
| Parity | None | 8N1 |
| Stopbits | 1 | 8N1 |
| Flow control | None | No serial flow control |

#### Advanced

| Setting | Value | Notes |
|---|---:|---|
| No-Data-Restart | Disable | Working example |
| No Data Restart Time | 300 seconds | Inactive while No-Data-Restart is disabled |
| Reconnect-time | 12 seconds | Working example |

#### Multi-host

| Setting | Value | Notes |
|---|---:|---|
| Protocol | Modbus TCP to RTU | Required protocol conversion |
| Instruction Time out | 224 ms | Waveshare requires a multiple of 32 ms |
| Enable Multi-host | Yes | Allows the gateway's Modbus multi-host mode |
| RS485 Conflict Time Gap | 20 ms | Working example |

Connect the gateway's RS485 terminals to the KHX RS485 bus according to the KHX and gateway wiring documentation. RS485 polarity labels vary between manufacturers, so verify the `A/B` or `+/-` mapping before applying power. Do not expose TCP port 502 to the public internet.

## Entities and fault support

The integration provides climate control (`off`, `heat`, `cool`), inlet/outlet/ambient temperatures, compressor frequency, operating status, model-aware fan diagnostics, and optional DHW entities.

### Heat curve

When heating control is enabled, the device provides persistent configuration entities:

- **Heat curve mode** selects **Manual**, **Ambient heat curve**, **Predictive heat curve**, **Predictive + indoor compensation**, or **Adaptive learning**;
- **Ambient temperature starting point** sets the target at an ambient temperature of 0 °C (`30 °C` by default, range `10–50 °C`);
- **Ambient temperature curve** sets the curve slope (`0.40` by default, range `0.00–1.00` in steps of `0.01`);
- **Heat curve high limit** caps the calculated target (`35 °C` by default, range `10–50 °C`);
- **Heat curve low limit** sets its floor (`20 °C` by default, range `10–50 °C`);
- **Prediction horizon** selects `1–12` hours ahead (`8` by default);
- **Indoor target temperature** selects `15–27 °C` (`21 °C` by default);
- **Indoor compensation factor** sets the water-target change per degree of room error outside the tolerance (`1.0` by default, range `0–3`);
- **Indoor compensation limit** caps the magnitude of the room correction (`2 °C` by default, range `0–5 °C`);
- **Indoor temperature tolerance** sets the room-error deadband (`0.3 °C` by default, range `0–1 °C`).

The calculation is:

```text
heating target = ambient temperature × (ambient temperature curve × -1) + starting point
```

The result is constrained by the low and high limits and rounded to the active model profile's heating-target step. The profile's safe target range is also enforced. The low limit cannot be set above the high limit. Settings are stored separately for each configured heat pump and survive Home Assistant restarts.

**Ambient heat curve** uses the KHX ambient sensor directly. **Predictive heat curve** uses the time-weighted average from the current KHX ambient temperature through the selected horizon, based on the selected Home Assistant weather entity's hourly forecast. **Predictive + indoor compensation** adds a bounded proportional correction to the room error outside the configurable tolerance. **Adaptive learning** uses exactly that same calculation and automatically tunes the shared sliders. The weather entity and optional indoor temperature sensor are selected in Advanced options; both are required for adaptive learning.

| Configuration | Ambient | Predictive | Predictive + indoor | Adaptive | Automatically tuned |
|---|---|---|---|---|---|
| Starting point | Yes | Yes | Yes | Yes | Yes |
| Curve | Yes | Yes | Yes | Yes | Yes |
| Prediction horizon | | Yes | Yes | Yes | Yes |
| Indoor compensation factor | | | Yes | Yes | Yes |
| Indoor target, tolerance and compensation limit | | | Yes | Yes | No |
| Low and high limit | Yes | Yes | Yes | Yes | No |

Adaptive learning observes naturally occurring room-temperature responses, rather than deliberately perturbing the heat pump. It samples every 15 minutes, requires at least 48 hours of continuous valid observations and can make at most one adjustment per 48-hour observation window. The maximum single adjustment is 0.5 °C to the starting point, 0.01 to the curve slope, one hour to the prediction horizon, or 0.1 to the indoor compensation factor. Persistent room error and weather-dependent error inform the curve adjustments. Horizon and indoor factor adjustments require sufficiently clear natural changes in water target and room temperature during stable weather; these are conservative response heuristics, not a guaranteed thermal-model identification. With insufficient evidence the parameter stays unchanged.

All learned changes are persisted as ordinary configuration settings and are visible in slider history. They remain in effect after switching to another mode where relevant. Manual edits invalidate the current observation window; learning resumes from the new values. The user-defined low and high limits, room target, tolerance and compensation limit are never changed by learning. Model-specific safe limits still apply. Learning pauses if the target is bounded by the effective limits, required data is missing, heating is inactive or communication fails.

The **Heat curve status** sensor explains the selected and effective modes, reason for the current decision, whether the target was constrained by a low or high limit, configured input sources, forecast and write errors, last successful write and last adaptive adjustment. Configuration values and measurements are available in their respective Number and Sensor entities rather than duplicated in status attributes. Diagnostic sensors expose indoor temperature input, effective and predicted ambient temperature, indoor correction, calculated target, learning phase, sampling interval, minimum observation period, maximum gap, history window and the four adjustment steps. **Adaptive learning evidence** exposes the current retained observation count and fixed statistical evidence thresholds in its attributes.

On upgrading from the earlier bucket-based implementation, existing slider settings are preserved, but the separate bucket corrections are discarded because they cannot be uniquely converted into a single curve. The previous learned-correction and confidence entities are retired. Observations are kept in memory only, and the persisted learning state records aggregate counts and the last adjustment; a restart begins a fresh observation window. **Reset adaptive learning** clears learning observations and metadata, not the current configuration sliders or the Modbus state.

If an hourly forecast is unavailable, predictive control falls back to the KHX ambient curve. If the indoor sensor is unavailable, indoor compensation is omitted. Adaptive learning pauses while the normal fallback continues. If no usable outdoor temperature remains, control is suspended and no write is sent.

### Energy price optimization (optional)

In **Advanced** setup or **Configure**, select the Energi Data Service electricity price sensor. The
selector is limited to the EDS integration and the selected sensor can be replaced or cleared without
reinstalling KAISAI. Only published timestamped `raw_today` and valid `raw_tomorrow` prices are used;
hourly and quarter-hourly rates are supported. Danish kroner/øre rates are normalized to DKK/kWh.
Configure EDS with the electricity taxes, tariffs and additional charges that you want included in the decision.

An optional **Energy price optimization** switch (off by default) enables bounded heating-target
adjustments on any automatic heating-curve mode, not Manual. Configure the indoor temperature sensor
and the optional COP/SCOP electrical power meter and water flow calibration first. The optimizer
needs at least 48 hours of valid measured space-heating observations, plus sufficient variation and
model fit, before making adjustments. It estimates the building's usable thermal capacity and heat
loss and compares upcoming heat costs using condition-specific measured space-heating COP when available. It does not
turn the heat pump on/off, change DHW settings, or change the heat curve's high/low limits.
Missing data or inadequate model evidence leaves the normal heating curve in charge.

| Configuration slider | Default |
| --- | --- |
| Minimum room temperature | 20.7 °C |
| Maximum room temperature | 21.3 °C |
| Maximum heating target boost | +2 °C |
| Maximum heating target reduction | −2 °C |
| Minimum expected saving per shifted kWh | 10% |
| Price comparison period | 2 hours |
| Price adjustment interval | 30 minutes |
| Minimum adjustment direction duration | 60 minutes |
| Minimum observed compressor run before price adjustment | 20 minutes |

The comfort band must include the configured indoor target. Price shifting prioritizes the selected
temperature band and uses an additional safety margin, estimated heat loss and a conservative
cool-down prediction. The existing heat curve remains responsible for heating comfort; a supply
target adjustment cannot guarantee a particular room temperature, especially with underfloor heating.
Adaptive curve learning pauses during price shifts and for 12 hours afterward to avoid learning from
intentional preheating/reduction. When both features are enabled, a 72-hour clean observation window
is reserved every 14 days so frequent price shifting cannot indefinitely prevent adaptive learning.
The separate thermal model continues observing valid measurements.

Price decisions compare complete multi-hour periods using duration-weighted EDS prices; at least
75% of each comparison period must support the same direction of price difference, so an isolated
cheap or expensive quarter-hour is insufficient. New shifts are avoided near the end of a period.
The price offset changes by nominal 0.5 °C steps (or one controller step if larger), at most once
per configured adjustment interval. Reversals pass through zero and respect the configured minimum
direction duration. Comfort limits, lack of safe evidence for a reduction, missing data, disabled
or inactive control bypass the hold immediately. The ordinary weather/room-compensated curve is
not artificially slowed.

The integration observes compressor frequency, falling back to the available compressor output bit.
It never starts or stops the compressor directly. Price adjustments wait until a natural compressor
run has lasted the configured minimum, and pause after a verified short run for the direction
duration. This helps avoid short cycling but cannot guarantee a minimum compressor on/off time:
the heat pump firmware remains responsible for compressor protection and modulation.
Observed starts (total and today), current observed run duration, last complete run, average
complete run duration, and completed-run count are exposed. These are all-mode measurements;
only verified transitions are counted, so restarts, invalid readings and communication gaps
do not create artificial starts or completed runs. Totals persist, while live run observations
restart without assuming continuity.

COP learning uses measured electrical and thermal energy during valid space-heating operation,
after 15 minutes of stable valid readings. It groups actual leaving-water temperature in 2 °C
intervals and outdoor temperature in 5 °C intervals, requiring at least 2 hours and 1 kWh of
electricity in a condition before using its COP. The comparison estimates COP at the baseline
and boosted supply temperature and forecast outdoor conditions where measured buckets exist;
otherwise it uses the recent measured COP and a conservative boost penalty. The learned
condition map survives restarts; it is reset when the indoor/efficiency calibration changes.
These are empirical estimates, not a manufacturer's compressor performance map.

Diagnostic sensors expose the current price, estimated COP and price per kWh of heat, thermal capacity,
heat loss, usable stored heat, observation history, estimated price offset, prospective savings per
shifted kWh and the fixed evidence/safety parameters. Estimated actual space-heating cost today and
this month uses measured electrical power and EDS rates only for covered space-heating intervals;
coverage hours are shown separately. Timing savings compare that cost against spreading the same
electricity evenly over those same covered intervals. This is a reference comparison, not a measured
saving attributable to the optimizer and not a prediction of the utility bill.
The thermal model, price settings and measured cost/reference totals survive reloads and restarts.
Changing the price source resets cost/reference totals; changing the indoor or efficiency calibration
resets the model and totals. No solar, battery or domestic hot water optimization is performed.



The integration writes the calculated value only when an automatic mode is selected, the heat pump is powered on, and its operating mode is **Heating**. It writes again only when the rounded calculated target differs from the target read from the controller. Manual changes made while an automatic mode is enabled can therefore be replaced on the next update. Selecting **Manual** stops automatic writes and leaves the latest target unchanged.

Forecasts are read through Home Assistant's standard `weather.get_forecasts` action with `type: hourly`; the integration never contacts MET.no or another forecast provider directly. MET.no supports hourly forecasts, but any Home Assistant weather entity providing hourly forecasts can be selected.

### Estimated COP and seasonal efficiency

Enable **Estimate COP and seasonal efficiency** during setup or from **Settings → Devices & services → Kaisai KHX → Configure**. Select an electrical power sensor in `W` or `kW`. The circulating water flow field starts with the selected model’s reference flow in `m³/h` when available. Enter the measured flow through the heat pump while its circulation pump is running if you know it. You can change either input from **Configure**.

- **Heat output** shows the estimated heat transferred to the water in kW. It shows zero when circulation stops and can go negative when heat is drawn from the water during cooling or defrost. The sensor appears once COP/SCOP, a power sensor and the flow rate are configured. A temporary gap in the power sensor readings does not affect the heat estimate.
- **COP** is a numeric sensor. It divides `1.16 × flow × (water outlet temperature − water inlet temperature)` by electrical input in kW. It becomes unavailable when there is no valid heating reading, leaving a gap in its history.
- **SCOP** reports the estimated seasonal performance factor (SPF) for the installation. It divides net estimated thermal energy by electrical energy over the last 365 local calendar days, using the data collected so far. Heating, hot water and disinfection reported by the KHX are included. Defrost heat loss and electricity use during standby in a heating mode count toward the estimate. Intervals with unknown inputs or active cooling are skipped. The sensor attributes show the accumulated heat, electricity and observed hours.

Enabling the feature also exposes **Water-flow switch** (active-low input 2034, bit 2) and **Main circulating water pump** (output 2019, bit 4). When both readings are available they must both indicate circulation. If only one is readable, the integration uses it. With neither readable, efficiency sampling pauses.

Heat output, COP and SCOP display one decimal place by default. The calculation assumes water and a constant configured flow while circulating. Changing either input starts a fresh seasonal estimate. Totals survive restarts, and the seasonal result is specific to the installation. The manufacturer’s SCOP uses standardized test conditions.

### Faults and diagnostics

Fault registers 2081, 2082, 2083, 2085–2090 are decoded into:

- an enabled **Fault** problem binary sensor;
- an enabled **Active fault** diagnostic sensor with controller codes where the manual supports an exact mapping, descriptions, categories, source registers/bits, and raw words;
- individual documented fault binary sensors, disabled by default;
- raw register words in downloaded diagnostics, without creating raw state entities.

Immediate/current protections and three-or-more-times repeated/latched protections are identified separately. Single-phase-only faults are omitted for three-phase profiles, and Fan 2 faults are omitted for one-fan profiles. If an optional fault register is unavailable, normal climate polling continues.

The published Modbus table does not document the controller's historical fault-log records or occurrence timestamps. v1 therefore reports current bitfields and repeated/latched indicators only; it does not fabricate fault history.

Output register 2019 and active-low input register 2034 are represented by profile-defined diagnostic binary sensors. Register 2013 is decoded from real-device behaviour at 0.1 °C resolution (`206` becomes `20.6 °C`); register 2014 uses the documented `TEMP` decoder. Register 1238 is a read-only diagnostic. These extended diagnostics are enabled automatically by Debug diagnostics.

## Write safety

Profiles never authorize Modbus writes. The integration has a hard-coded semantic allowlist containing only:

- power;
- operating mode;
- heating target temperature;
- cooling target temperature;
- DHW target temperature.

Every permitted value is checked against the active built-in profile and hard integration-level sanity limits. Factory, installer, compressor, EEV, defrost, fan, electrical, phase, protection, fault, status, and arbitrary registers remain read-only even if a manual labels them read/write. Register 1238 is never exposed as a writable Number. No arbitrary-register editor, test, or write service is exposed in the UI.

Heat-curve control does not expand the allowlist: it can write only the existing `heating_target_temperature` semantic control, through the same profile limits, integration-level safety limits, encoding, and readback verification as a manual climate target change.

Power commands are sent to 1011. When optional actual-state register 2011 is readable, it is used for confirmation with a bounded transition delay; otherwise confirmation safely falls back to 1011. A readable mismatch that persists after the retry window is reported as a failed write.

## KAISAI data types

The internal decoder implements `TEMP`, `DIGI1`, `DIGI2`, `DIGI3`, `DIGI4`, `DIGI5`, `DIGI6`, and `DIGI9` as first-class types. `TEMP` is signed 16-bit at 0.1 °C resolution, and raw value 32767 is invalid.

## Validation and troubleshooting

The device's configuration dialog repeats the **Choose features** and **Advanced options** steps from initial setup. Saving reloads the integration, so features such as DHW and their related controls and sensors can be added or removed without deleting the device. The selected model is intentionally locked after setup; changing it requires removing the integration entry and setting it up again. **Reconfigure** can change only the gateway connection, Modbus unit ID, and device name.

- Keep Modbus TCP on a trusted network; do not expose port 502 publicly.
- Confirm whether another client is monopolizing a single-connection gateway.
- This integration sends configured addresses unchanged; verify whether external documents/tools display addresses as zero- or one-based.
- Download diagnostics from the integration entry. The host address is deliberately excluded. Diagnostics include profile/capability metadata, connection health, decoded data, active and repeated faults, raw fault words, and unavailable optional registers.
- The manual calls several measured/status registers function 16 or “write.” This integration conservatively treats them as read-only unless their semantic function is in the allowlist above.

## Development

Run:

```text
python -m pytest
ruff check .
python -m compileall custom_components
```

CI also runs HACS and hassfest validation.

## License

MIT
