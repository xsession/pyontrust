# pyontrust

A flexible, hardware-agnostic **embedded test & measurement system** for automated power profiling, RF testing, flash programming, CAN bus capture, and visual inspection of embedded hardware designs.

## Documentation

The user documentation is in [`docs/`](docs/index.md):

| Page | For |
|---|---|
| [Getting Started](docs/getting-started.md) | install and start, also with Docker |
| [First steps](docs/first-steps.md) | your first test, step by step, without hardware |
| [User guide](docs/user-guide.md) | every page of the web UI |
| [Test profiles and limits](docs/test-profiles.md) | the JSON formats, the verdicts, the result files |
| [Reference](docs/reference.md) | commands, environment variables, HTTP API |
| [Troubleshooting](docs/troubleshooting.md) | error messages and their fixes |

## Architecture

```
src/pyontrust/
├── core/          # profiles, limits and verdicts, runner, bench files, reports
├── instruments/   # instrument drivers (simulated, AD3, CSV, cameras, ...)
├── recorders/     # background recorders (process, CAN, IQ, video, thermal)
├── hal/           # the interfaces the drivers implement
├── services/      # test, bench, artifact and config services
├── gateway/       # Flask application: one blueprint and one web page per tool
├── analysis/      # signal, vision, thermal and RF analysis
└── mobile/, phone/  # phones as sensors
data/              # sample profiles, limits and bench files
scripts/           # launchers and command line tools
```

## Getting started

### Quick start (no hardware)

Run the sample profile with the simulated power meter, from the repository
root. It needs only Python 3.10 or newer and writes its result below
`artifacts/`:

```bash
python scripts/run_profile_new.py data/profiles/sleep_current.json
```

Start the web UI at `http://127.0.0.1:5200`:

```bash
pip install -e ".[gui]"
python scripts/start_lab_bench.py
```

Run the unit tests:

```bash
python -m pytest tests/
```

### Real and simulated hardware

Every tool, API, FlowLab block and profile uses the real driver by default. A
missing device is reported as missing: it is never silently replaced by
synthetic data. A simulated device is used only when it is asked for by name
(or by a profile without any instrument), and its results are marked
`simulated`. On a station that must take real hardware only, set
`PYONTRUST_ALLOW_SIMULATION=0`: every simulated device is then refused.

Hardware access on Linux:

- **PPK2 / serial devices** — add yourself to `dialout` (`sudo usermod -aG dialout $USER`, then log in again).
- **PEAK PCAN-USB** (kernel `peak_usb`) — bring the link up once: `sudo ip link set can0 up type can bitrate 500000`.
- **Android phones** — enable USB debugging and tap *Allow USB debugging* on the phone.

### Lab bench configuration

Define your physical hardware setup once in `lab_bench.json`:

```json
{
  "name": "my_lab_bench",
  "instruments": {
    "power_meter": {"type": "ppk2", "serial_port": "auto", "mode": "source", "source_voltage_mv": 3300},
    "psu":         {"type": "sk120", "port": "COM5", "voltage_v": 3.3, "current_limit_a": 0.5},
    "jlink":       {"type": "jlink", "device": "nRF9160_xxAA", "interface": "swd"},
    "hackrf":      {"type": "hackrf", "freq_hz": 2402000000},
    "webcam":      {"type": "webcam", "input_device": "HD USB Camera"}
  }
}
```

### Test profiles (repeatable lab runs)

Profiles are JSON files describing timed steps with actions:

```bash
python scripts/run_profile_new.py data/profiles/tx_burst.json --artifacts artifacts
```

The format is described in [Test profiles and limits](docs/test-profiles.md).

Available action types:
- `flash` — program firmware via J-Link
- `reset_target` — reset DUT via J-Link
- `set_voltage` — change PSU output voltage
- `enable_output` — turn PSU on/off
- `snapshot` — capture webcam frame
- `inspect` — AOI board inspection (grab frame + defect detection)
- `thermal_capture` — grab thermal frame, analyse zones, save heatmap
- `rf_sweep` — HackRF frequency sweep
- `run` — execute a program (`command` is a list)
- `mark` — insert a timestamp marker
- `sleep` — wait a duration
- `set_power_mode` — switch power meter mode

### Pass/fail limits

Add limits to your profile to get automatic PASS/FAIL/WARN verdicts:

```json
{
  "limits": {
    "steps": {
      "idle_sleep": {
        "avg_current_a": {"max": 10e-6, "warn_max": 7e-6},
        "max_current_a": {"max": 50e-6}
      }
    }
  }
}
```

## Automated Optical Inspection (AOI)

Full machine vision pipeline documentation for PCB inspection is available in
[`docs/modules/aoi-machine-vision.md`](docs/modules/aoi-machine-vision.md), covering:

- **Pipeline architecture** — camera → frame grabber → image processing → decision engine
- **Hardware** — camera interface comparison (GigE / USB3 / CoaXPress), lighting systems (ring, dome, dark field, backlight, structured light)
- **Software stack** — GenICam / Harvesters acquisition, OpenCV defect detection, scikit-image solder & via analysis
- **System integration** — complete inspector with SQLite storage, JSON config, image archiving
- **BOM** — example hardware bill of materials with estimated costs

## Thermal Monitoring (Seek Thermal)

Board-level temperature monitoring during test runs using Seek Thermal USB cameras
(Compact, CompactPRO, CompactXR). Provides:

- **Zone-based ROI tracking** — define named regions (MCU, regulator, antenna) with per-zone warn/max thresholds
- **Rate-of-rise detection** — RUNAWAY verdict when temperature climbs faster than a configurable °C/s limit
- **Radiometric frames** — float32 °C-per-pixel for quantitative analysis
- **Colourised heatmaps** — inferno/jet/hot/rainbow/turbo palettes with zone overlays
- **Background recorder** — `thermal` recorder captures + analyses at configurable intervals
- **Service façade** — `ThermalService` for gateway / CLI integration

### pyontrust Thermal — Android app (`android-thermal/`)

The Thermal workspace on a phone. Two image sources:

- **Seek camera on the phone (USB OTG).** The driver is a Java port of `libseek_driver.py`: the same init sequence, shutter flat-field, bad-pixel map, destriping and raw → °C mapping. The app opens by itself when the camera is plugged in.
- **Seek camera on the lab PC**, through the gateway's `GET /thermal/api/frame_raw` (float32 °C). Over the cable, `adb reverse tcp:5210 tcp:5210` makes the gateway reachable at `http://127.0.0.1:5210`.

```bash
cd android-thermal && ./build.sh install   # build, install on every adb phone, set up adb reverse
```

**Features shared with the PC workspace:**
- point and area regions with warn/max limits;
- tracking to CSV, with the same columns as the PC;
- continuous, soak, delta and gradient measurements, each with an HTML report;
- one-point calibration and a learnt flat-field;
- region import from the gateway and export to it.

**Added in the app:**
- 9 palettes and a manual or locked range;
- isotherms (above / below / between);
- line profiles and a histogram;
- emissivity with a material table, plus the reflected temperature;
- high/low and per-region alarms with sound and vibration;
- tap-to-read spot, hottest/coldest/centre markers, °C/°F;
- rotate/mirror, pinch zoom, and temporal noise reduction;
- **radiometric** snapshots and recordings (`.thr`, every pixel's °C). These reopen in the Gallery and can be re-measured with new regions, palettes or emissivity.
- sharing of images, CSVs and reports.

The AOI camera also supports a **webcam mode** (`mode="webcam"`) using OpenCV `VideoCapture`
for visual inspection without a GenICam industrial camera.

## Supported hardware

| Instrument | Type | Driver | Optional Dependency |
|------------|------|--------|-------------------|
| Analog Discovery 3 (single) | Power meter | `ad3_dwf` | DWF SDK (Digilent WaveForms) |
| Analog Discovery 3 (cluster) | Power meter | `ad3_cluster` | DWF SDK |
| Nordic PPK2 | Power meter | `ppk2` | `ppk2-api` |
| SK120 / Korad PSU | Power supply | `sk120` | `pyserial` |
| SEGGER J-Link | Debug probe | `jlink` | J-Link Software |
| HackRF One | RF analyzer | `hackrf` | `hackrf_transfer` / `hackrf_sweep` |
| Webcam (no IR filter) | Visual inspection | `webcam` | `ffmpeg` |
| PEAK-CAN | CAN bus recorder | `pcan_can` | `python-can` |
| nRF52840 Dongle | Serial recorder | `nrf52840_dongle` | `pyserial` |
| Industrial Camera (GenICam) | AOI inspection | `aoi_camera` | `opencv-python`, `harvesters` |
| USB Webcam (OpenCV) | AOI inspection | `aoi_camera` (webcam mode) | `opencv-python` |
| Seek Thermal Compact/Pro/XR | Thermal imaging | `seek_thermal` | `seekcamera-python` or `seek_thermal` |
| AOI Recorder | Background capture | `aoi` recorder | `numpy` |
| Thermal Recorder | Background thermal logging | `thermal` recorder | `numpy`, `opencv-python` (optional) |
| Android phone back cameras | Microscopy, 3D scan, spectroscopy | `phone_camera` (pyontrust camera app, ADB) | Android SDK build-tools (to build the app) |

## Cameras: Android phones and USB microscopes

Microscopy, 3D Scan and Spectroscopy use any mix of cameras **at the same
time**, each with a live feed: every back camera of every connected Android
phone (`phone:<serial>:<camera id>`) and USB/UVC cameras (`usb:<index>`).

Phones stream through the **pyontrust camera app** (`android-camera/`, plain
Java, Camera2): MJPEG preview at ~25 fps, full-resolution stills and manual
lens focus over HTTP on the phone, reached through `adb forward`.  The gateway
installs and starts the app automatically on every authorised phone; to build
it (needs the Android SDK `build-tools` and `platforms;android-34`):

```bash
cd android-camera && ./build.sh            # → build/pyontrust-camera.apk
./build.sh install                         # install on every authorised phone
```

- **Every camera of a phone** — main, other back cameras (wide/tele/depth,
  including vendor cameras Android hides from apps, opened directly) and
  front.  A phone runs one of its cameras at a time, so each phone gets a
  camera switcher; cameras without manual focus are skipped by focus sweeps.
- **App updates** — bump `android-camera/VERSION` when the app changes; the
  gateway upgrades phones running an older version automatically.
- **Microscopy** — tick several cameras; *Capture* takes one still from each
  simultaneously into per-camera stacks.  *Focus sweep* drives each phone's
  lens from far to near (diopters = 1000 / mm) for a metric height map.
- **3D Scan** — left/right cameras (two phones by default), both live, plus a
  live SGBM depth map; capture a synchronised live pair or full-res stills.
  fx is derived from the phone's lens and sensor size.

## Web UI

One Flask gateway serves all tools, in the order of the work: Home; Diagnostic,
Lab Bench, Station; Oscilloscope, CAN Bus, USB, USB-C power, Device registers, SDR, Thermal,
Microscopy, 3D Scan, Spectroscopy; HIL Dashboard, Configuration, FlowLab; Test
results, CSV Plotter. See the
[User guide](docs/user-guide.md).

```bash
pip install -e ".[gui,analysis]"
python scripts/start_lab_bench.py          # http://127.0.0.1:5200
```

Open <http://127.0.0.1:5200>.  The gateway is served by **waitress**
(production WSGI server); `--debug` uses Flask's development server.

### Security model

The gateway drives real hardware, so every request is a physical action.

| Protection | Behaviour |
|---|---|
| Cross-site requests | Refused (`Sec-Fetch-Site` / `Origin` checks, and foreign host names while it listens on this computer only). A web page on another site cannot trigger or read anything. Extra origins: `PYONTRUST_CORS_ORIGINS`; who may show it in a frame: `PYONTRUST_EMBED_ORIGINS`; further host names: `PYONTRUST_ALLOWED_HOSTS`. |
| Remote clients | Loopback is trusted. Any other client needs the **station token** — `Authorization: Bearer <token>`, or open `http://<pc>:5200/?token=<token>` once (sets an HttpOnly cookie). Token: `PYONTRUST_TOKEN` or `~/.pyontrust/gateway_token` (created on first non-loopback start and logged). |
| FlowLab | Expressions use an AST-checked evaluator (no `eval`). **Shell** and **HTTP** blocks are disabled unless `PYONTRUST_FLOWLAB_UNSAFE=1`. Diagram / profile names cannot contain paths. |
| Headers | `nosniff`, framing only by its own pages and the named origins, same-origin referrer. |
| Errors | One JSON envelope `{ok:false, error, status, request_id}`; `X-Request-ID` on every response. |

Binding to the network (`--host 0.0.0.0`, the Docker image) therefore
requires the token; read it from the container log or set `PYONTRUST_TOKEN`.

### Station: traceability and readiness

The **Station** tool (and the shell header chip) holds the session:
**operator** and **device under test**.  Every state-changing request is
appended to a **hash-chained audit log** (`~/.pyontrust/audit/`; any edit or
deletion is detected by *Verify chain*), and every run — thermal measurement
and tracking, microscopy stack, FlowLab diagram, HIL profile — is recorded in
the **run registry** (`~/.pyontrust/runs.sqlite`) with operator, DUT,
station, outcome, summary and artifacts, exportable as CSV, with first-pass
yield per tool.

Station also keeps the **instrument register** with calibration due dates
(overdue → station *not ready*, red dot in the navigation) and runs the
**self-tests** of every tool (drivers, attached hardware, configuration
risks).  Data location: `PYONTRUST_DATA_DIR` (default `~/.pyontrust`).

### Adding a tool

Tools are declared once in `src/pyontrust/gateway/tools.py` (title, icon,
group, blueprint, page folder, optional activity and self-test providers).
The app registers the blueprint, the shell renders the navigation, and the UI
contract tests check the page from that single entry.  Pages use the shared
design system: `/static/shell/tokens.css` + `components.css`.

## MCP server

This repository includes a local MCP server for LM Studio and other tool-using agents. Install the optional dependency and run it from the repository root:

```powershell
python -m pip install -e .[mcp]
python scripts/mcp_server.py
```

Setup details and example LM Studio configuration are in [docs/modules/lm-studio-mcp.md](docs/modules/lm-studio-mcp.md).

## Design principles

- **Stdlib-only core** — no mandatory third-party dependencies
- **Protocol-based** — instruments and recorders are duck-typed protocols
- **JSON-driven** — lab bench + test profiles are plain JSON files
- **Artifact-centric** — every run produces CSV trace, JSON summary, and Markdown report
- **Hardware-optional** — all drivers skip gracefully when tools aren't installed

## Licence

MIT (see `pyproject.toml`).
