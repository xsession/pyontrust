"""Tool registry — the single source of truth for the gateway's tools.

Every tool (id, title, icon, description, navigation group, URL, blueprint,
web directory, activity provider) is declared once here.  Consumers:

* :mod:`pyontrust.gateway.app`             registers the blueprints from it;
* the shell blueprint renders the navigation from it (server-side);
* ``GET /api/tools`` and ``GET /api/activity`` expose it to the browser;
* the UI contract tests enumerate pages / routes from it.

Pure Python on purpose (no Flask import at module level) so the static UI
contract tests can use it without the web stack.
"""
from __future__ import annotations

import html
import importlib
import logging
from dataclasses import asdict, dataclass
from typing import Any, Callable

logger = logging.getLogger("pyontrust.gateway.tools")


@dataclass(frozen=True)
class Tool:
    id: str                 # URL prefix and shell deep-link (#id)
    title: str              # full title (shell header, <title>)
    nav_label: str          # short label in the sidebar
    icon: str
    description: str
    group: str              # key of GROUPS
    blueprint: str          # "module:attr"
    web_dir: str            # folder under gateway/web holding index.html
    activity: str | None = None   # "module:function" -> {"state", "label"} | None
    selftest: str | None = None   # "module:function" -> [{"name", "status", "detail"}]
    task: str = ""                # what somebody wants who needs it: the entry on the Home page

    @property
    def module(self) -> str:
        """The blueprint's module below ``pyontrust.gateway.blueprints``."""
        return self.blueprint.split(":")[0].rsplit(".", 1)[-1]

    @property
    def url(self) -> str:
        return f"/{self.id}/"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("blueprint"); d.pop("activity"); d.pop("selftest")
        d["has_selftest"] = self.selftest is not None
        d["url"] = self.url
        return d


# The order of the work: get the station ready, measure by hand, automate, look at what came out.
GROUPS: list[tuple[str, str]] = [
    ("home", ""),
    ("prepare", "Prepare"),
    ("measure", "Measure"),
    ("test", "Automate tests"),
    ("results", "Results"),
]

_BP = "pyontrust.gateway.blueprints"

TOOLS: list[Tool] = [
    Tool("home", "Home", "Home", "⌂",
         "Is the station ready, what is running, what came out last, and where to go next",
         "home", f"{_BP}.home:bp", "home"),
    # ── prepare ─────────────────────────────────────────────────────
    Tool("diag", "Hardware Diagnostic", "Diagnostic", "⌁",
         "Find the instruments, sensors and phones that are plugged in, and test them",
         "prepare", f"{_BP}.diagnostic:bp", "diagnostic", task="See what is plugged in"),
    Tool("bench", "Lab Bench", "Lab Bench", "▦",
         "Load a set of instruments, connect them and see their state",
         "prepare", f"{_BP}.bench:bp", "bench", task="Check that my instruments connect"),
    Tool("station", "Station", "Station", "🛡",
         "Self-test, operator and device, calibration dates, run history and audit trail",
         "prepare", f"{_BP}.station:bp", "station", task="Check calibration and records",
         activity="pyontrust.gateway.tools:station_activity"),
    # ── measure ─────────────────────────────────────────────────────
    Tool("waveforms", "Oscilloscope & generator", "Oscilloscope", "∿",
         "Voltage over time, its spectrum, and a signal generator, with a Digilent Analog Discovery (WaveForms)",
         "measure", f"{_BP}.waveforms:bp", "waveforms", task="Look at a voltage, or put out a signal",
         activity="pyontrust.gateway.tools:waveforms_activity",
         selftest="pyontrust.gateway.selftests:waveforms"),
    Tool("can", "CAN Bus", "CAN Bus", "⇄",
         "Capture, send, decode and replay CAN traffic",
         "measure", f"{_BP}.can_diag:bp", "can", task="Watch or send CAN frames",
         activity="pyontrust.gateway.tools:can_activity",
         selftest="pyontrust.gateway.selftests:can"),
    Tool("usb", "USB analyser", "USB", "⑂",
         "What goes over USB: requests, descriptors, data and mistakes, from this computer, a capture file, or the wire",
         "measure", f"{_BP}.usb:bp", "usb", task="Find out why a USB device does not work",
         activity=f"{_BP}.usb:activity"),
    Tool("usbpd", "USB-C Power Delivery", "USB-C power", "⚡",
         "What a charger offers, what a device asks for, what the cable carries, and whether the voltage follows",
         "measure", f"{_BP}.usbpd:bp", "usbpd", task="See what a USB-C charger and a device agree on",
         activity=f"{_BP}.usbpd:activity"),
    Tool("ifdoc", "Device registers", "Device registers", "≡",
         "Read and write a device's registers over CANopen, UART, RS-485, TCP, I²C or SPI (Interfaces)",
         "measure", f"{_BP}.ifdoc:bp", "ifdoc", task="Read or write a device's registers"),
    Tool("sdr", "SDR — HackRF One", "SDR", "📡",
         "Live radio spectrum and waterfall, sweeps, IQ recordings and FM / AM reception with a HackRF One",
         "measure", f"{_BP}.sdr:bp", "sdr", task="Look at radio signals"),
    Tool("thermal", "Thermal", "Thermal", "♨",
         "Live thermal image, regions with limits, measurements and long-term tracking",
         "measure", f"{_BP}.thermal_measurement:bp", "thermal", task="Find out where a board gets hot",
         activity="pyontrust.gateway.tools:thermal_activity",
         selftest="pyontrust.gateway.selftests:thermal"),
    Tool("micro", "Microscopy", "Microscopy", "🔬",
         "Focus stacking, depth-from-focus, and surface height maps",
         "measure", f"{_BP}.microscopy:bp", "micro", task="Look at a small part, sharp all over",
         selftest="pyontrust.gateway.selftests:micro"),
    Tool("scan3d", "3D Scan", "3D Scan", "⬡",
         "Depth, disparity and point clouds from two cameras",
         "measure", f"{_BP}.scan3d:bp", "scan3d", task="Get the shape of a part"),
    Tool("spec", "Spectroscopy", "Spectroscopy", "🌈",
         "Slit-image spectrometer: calibrated spectra and emission-line detection",
         "measure", f"{_BP}.spectroscopy:bp", "spec", task="Measure the colours of a light"),
    # ── automate ────────────────────────────────────────────────────
    Tool("hil", "HIL Dashboard", "HIL Dashboard", "◉",
         "Run a test profile on the hardware, watch it live, get PASS or FAIL",
         "test", f"{_BP}.hil:bp", "hil", task="Run a test and get PASS or FAIL",
         activity="pyontrust.gateway.tools:hil_activity",
         selftest="pyontrust.gateway.selftests:hil"),
    Tool("config", "Configuration", "Configuration", "⚙",
         "Edit the test profiles, their limits and the benches",
         "test", f"{_BP}.config:bp", "config", task="Change a test's steps or limits"),
    Tool("flowlab", "FlowLab", "FlowLab", "◇",
         "Build a test from connected blocks, and run or export it",
         "test", f"{_BP}.flowlab:bp", "flowlab", task="Build a test from blocks",
         selftest="pyontrust.gateway.selftests:flowlab"),
    # ── results ─────────────────────────────────────────────────────
    Tool("artifacts", "Test results", "Test results", "▣",
         "Every test run with its verdict, trace, report and files (Artifacts)",
         "results", f"{_BP}.artifacts:bp", "artifacts", task="Open the files of a test run"),
    Tool("csv", "CSV Plotter", "CSV Plotter", "📈",
         "Plot, compare, measure and export recorded signals",
         "results", f"{_BP}.csv_plotter:bp", "csv", task="Plot a recording"),
]

DEFAULT_TOOL = "home"            # touches no hardware, unlike Diagnostic, which looks at every instrument


def get(tool_id: str) -> Tool:
    for t in TOOLS:
        if t.id == tool_id:
            return t
    raise KeyError(tool_id)


def load(ref: str) -> Any:
    module, _, attr = ref.partition(":")
    return getattr(importlib.import_module(module), attr)


# ═══════════════════════════════════════════════════════════════════════
#  Activity — "what is running on the bench right now", one call per tool
# ═══════════════════════════════════════════════════════════════════════


def activity() -> dict[str, dict[str, str]]:
    """``{tool_id: {"state": "running"|"error", "label": "…"}}`` for busy tools only.

    A provider that raises (or whose module is not loaded) is skipped: the
    activity view must never break the shell.
    """
    out: dict[str, dict[str, str]] = {}
    for t in TOOLS:
        if not t.activity:
            continue
        try:
            fn: Callable[[], dict[str, str] | None] = load(t.activity)
            state = fn()
        except Exception:
            logger.debug("activity provider for %s failed", t.id, exc_info=True)
            continue
        if state:
            out[t.id] = state
    return out


def hil_activity() -> dict[str, str] | None:
    from flask import current_app

    svc = current_app.extensions.get("test_service")
    if svc is None:
        return None
    st = svc.status()
    state = str(st.get("state", "idle")).lower()
    if state in ("running", "stopping"):
        return {"state": "running", "label": f"HIL {state}" + (f" · {st['profile']}" if st.get("profile") else "")}
    if state == "error":
        return {"state": "error", "label": "HIL run error"}
    return None


def thermal_activity() -> dict[str, str] | None:
    import sys

    tm = sys.modules.get(f"{_BP}.thermal_measurement")
    if tm is None:
        return None
    if tm._job.running:
        return {"state": "running", "label": "Thermal measurement"}
    if tm._tracking.running:
        return {"state": "running", "label": f"Thermal tracking · {tm._tracking.samples} samples"}
    return None


def waveforms_activity() -> dict[str, str] | None:
    """A generator output that is on drives somebody's board: it is shown wherever one is."""
    import sys

    wf = sys.modules.get(f"{_BP}.waveforms")
    on = wf.generating() if wf else {}
    if on:
        return {"state": "running", "label": f"Generator output on ({sum(map(len, on.values()))})"}
    return None


def station_activity() -> dict[str, str] | None:
    """Overdue calibration is a station-level problem: flag it in the nav."""
    from pyontrust.gateway.blueprints.station import instruments

    overdue = instruments().summary()["overdue"]
    if overdue:
        return {"state": "error", "label": f"{overdue} instrument(s) overdue calibration"}
    return None


def can_activity() -> dict[str, str] | None:
    import sys

    can = sys.modules.get(f"{_BP}.can_diag")
    svc = getattr(can, "_service", None) if can else None   # never create it just to ask
    if svc is not None and svc.is_running:
        return {"state": "running", "label": "CAN capture"}
    return None


# ═══════════════════════════════════════════════════════════════════════
#  Shell navigation (rendered server-side from the registry)
# ═══════════════════════════════════════════════════════════════════════


def render_nav(active: str = DEFAULT_TOOL) -> str:
    """Sidebar navigation HTML — the only place nav entries are produced."""
    parts: list[str] = []
    for key, heading in GROUPS:
        tools = [t for t in TOOLS if t.group == key]
        if not tools:
            continue
        if heading:
            parts.append(f'<p class="nav-heading">{html.escape(heading)}</p>')
        for t in tools:
            current = ' class="active" aria-current="page"' if t.id == active else ""
            parts.append(
                f'<a{current} href="{t.url}" data-tool="{t.id}" '
                f'data-title="{html.escape(t.title, quote=True)}" '
                f'data-description="{html.escape(t.description, quote=True)}">'
                f'<span class="nav-icon" aria-hidden="true">{html.escape(t.icon)}</span>'
                f'<span class="nav-label">{html.escape(t.nav_label)}</span>'
                f'<span class="nav-activity" aria-hidden="true"></span></a>')
    return "\n        ".join(parts)


def render_shell(template: str) -> str:
    """Fill the shell template's placeholders from the registry."""
    default = get(DEFAULT_TOOL)
    return (template
            .replace("{{NAV}}", render_nav(DEFAULT_TOOL))
            .replace("{{DEFAULT_ID}}", default.id)
            .replace("{{DEFAULT_URL}}", default.url)
            .replace("{{DEFAULT_TITLE}}", html.escape(default.title))
            .replace("{{DEFAULT_DESCRIPTION}}", html.escape(default.description)))
