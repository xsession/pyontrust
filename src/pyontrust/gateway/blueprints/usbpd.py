"""USB-C Power Delivery page: what charger, cable and device agree on over the CC wire, and what VBUS does.

Mounts at ``/usbpd/``:

- ``POST /api/start``     listen to CC (and VBUS) with an Analog Discovery's scope inputs
- ``POST /api/stop``      end it
- ``GET  /api/result``    the messages, the offers, the contract, the mistakes, and VBUS over time
- ``GET  /api/wave``      the CC line during one message
- ``POST /api/open``      a recording as CSV: time in s, CC in V, and VBUS in V if there is one (the request body)
- ``POST /api/example``   a made-up 65 W charger
- ``GET  /api/ports``     this computer's own USB-C ports, as Linux knows them

Listening only: nothing is sent on CC, and no voltage is asked for.
"""
from __future__ import annotations

import csv
import io
import logging
import pathlib
import threading
import time
from typing import Any

from flask import Blueprint, Response, jsonify, request, send_from_directory

logger = logging.getLogger("pyontrust.gateway.usbpd")
_WEB_DIR = pathlib.Path(__file__).resolve().parent.parent / "web" / "usbpd"
bp = Blueprint("usbpd", __name__, static_folder=str(_WEB_DIR), static_url_path="/static")

RATE = 1e6                                                       # of both inputs: an Analog Discovery loses samples above 2 MS/s in all
SLOW = 500                                                       # samples that make one point of VBUS
TAIL = 60_000                                                    # samples of CC that are kept to show a message
MAX_MESSAGES = 5000
_TYPEC = pathlib.Path("/sys/class/typec")


class _BadRequest(ValueError):
    pass


class Recording:
    """CC and VBUS as they come in, and the messages found in them."""

    def __init__(self, rate_hz: float, name: str, source: str, threshold: float | None = None, has_vbus: bool = True) -> None:
        import numpy as np
        from pyontrust.analysis.usb import pd

        self.rate, self.name, self.source, self.has_vbus = rate_hz, name, source, has_vbus
        self.listener = pd.Listener(rate_hz, threshold or pd.THRESHOLD)
        self.slow = max(1, int(SLOW * rate_hz / RATE))
        self.messages: list[Any] = []
        self.waves: list[Any] = []
        self.vbus: list[float] = []
        self.rest = np.empty(0)
        self.tail = np.empty(0)
        self.cc = 0.0                                                # the resting voltage of the line
        self.lost = self.count = 0
        self.error = ""
        self.ready = source != "scope"                               # it listens: now the plug may go in
        self.lock = threading.Lock()

    def feed(self, cc: Any, vbus: Any, done: bool = False) -> None:
        import numpy as np

        with self.lock:
            self.tail = np.concatenate([self.tail, cc])[-max(TAIL, len(cc)):]
            found = self.listener.feed(cc, done)
            self.count += len(cc)
            first = self.count - len(self.tail)
            for m in found:
                a, b = int(m.t * self.rate) - first - 20, int(m.end * self.rate) - first + 20
                self.waves.append(np.round(self.tail[a:b], 3) if a >= 0 else None)
            self.messages += found
            if len(cc):
                self.cc = float(np.median(cc[-2000:]))
            if self.has_vbus:
                all_ = np.concatenate([self.rest, vbus])
                n = len(all_) // self.slow
                self.vbus += all_[:n * self.slow].reshape(n, self.slow).mean(1).tolist()
                self.rest = all_[n * self.slow:]

    def result(self) -> dict[str, Any]:
        import numpy as np
        from pyontrust.analysis.usb import pd

        with self.lock:
            messages, volts = list(self.messages), np.array(self.vbus)
            line, seen = self.cc, self.count
        rate = self.rate / self.slow
        out = pd.analyse(messages, (volts, rate) if len(volts) else None)
        step = max(1, int(np.ceil(len(volts) / 1500)))
        out["vbus"] = {"t": (np.arange(0, len(volts), step) / rate).tolist(), "v": np.round(volts[::step], 3).tolist()}
        out["now"] = {"cc": line, "cc_text": pd.cc_state(line), "vbus": float(volts[-1]) if len(volts) else None, "seconds": seen / self.rate}
        return out


class _Session:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.recording: Recording | None = None
        self.thread: threading.Thread | None = None
        self.stopping = threading.Event()
        self.turn = 0

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def begin(self, recording: Recording) -> None:
        with self.lock:
            self.stop()
            self.recording, self.thread = recording, None
            self.turn += 1

    def stop(self) -> None:
        self.stopping.set()
        if self.running and self.thread is not None:
            self.thread.join(3)

    def listen(self, recording: Recording, device: int, cc: int, vbus: int | None, seconds: float, cc_probe: float, vbus_probe: float) -> None:
        self.begin(recording)
        self.stopping.clear()
        self.thread = threading.Thread(target=self._run, args=(recording, device, cc, vbus, seconds, cc_probe, vbus_probe), name="usb-pd", daemon=True)
        self.thread.start()

    def _run(self, r: Recording, device: int, cc: int, vbus: int | None, seconds: float, cc_probe: float, vbus_probe: float) -> None:
        import numpy as np
        from pyontrust.gateway.blueprints.waveforms import lend
        from pyontrust.instruments import dwf_stream

        try:
            with lend(device, "the Power Delivery page listens") as serial:
                end = time.monotonic() + seconds + 5                               # the device takes a moment to open
                channels = [cc] + ([vbus] if vbus is not None else [])
                ranges = {cc: 5.0, **({vbus: 50.0} if vbus is not None else {})}
                for volts, lost in dwf_stream.listen(serial, channels, r.rate, ranges, lambda: self.stopping.is_set() or time.monotonic() > end or len(r.messages) >= MAX_MESSAGES):
                    if not r.ready:
                        r.ready, end = True, time.monotonic() + seconds
                    r.lost += lost
                    r.feed(volts[0] * cc_probe, volts[1] * vbus_probe if vbus is not None else np.empty(0))
            r.feed(np.empty(0), np.empty(0), True)
        except Exception as exc:  # noqa: BLE001 - shown on the page
            logger.info("usb pd: %s", exc)
            r.error = str(exc)


_session = _Session()


def activity() -> dict[str, str] | None:
    return {"state": "running", "label": "Power Delivery capture"} if _session.running else None


def _status() -> dict[str, Any]:
    r = _session.recording
    return {"turn": _session.turn, "running": _session.running, "ready": bool(r and r.ready), "name": r.name if r else "", "source": r.source if r else "", "error": r.error if r else "",
            "note": f"{r.lost} samples were lost: the computer was too slow, messages may be missing" if r and r.lost else ""}


def _body() -> dict[str, Any]:
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        raise _BadRequest("the request body is a JSON object")
    return body


def _num(body: dict[str, Any], name: str, default: float, low: float, high: float) -> float:
    try:
        v = float(body.get(name, default))
    except (TypeError, ValueError):
        raise _BadRequest(f"'{name}' must be a number") from None
    if not low <= v <= high:
        raise _BadRequest(f"'{name}' must be between {low:g} and {high:g}")
    return v


@bp.errorhandler(_BadRequest)
def _bad(exc: _BadRequest) -> Any:
    return jsonify({"ok": False, "error": str(exc)}), 400


@bp.route("/")
def index() -> Response:
    return send_from_directory(str(_WEB_DIR), "index.html")


@bp.route("/api/ports")
def ports() -> Any:
    def text(p: pathlib.Path) -> str:
        try:
            return p.read_text(errors="replace").strip()
        except OSError:
            return ""

    chosen = lambda s: next((x[1:-1] for x in s.split() if x.startswith("[")), s)                                    # noqa: E731 - "[source] sink": the one in brackets is on
    out = []
    for d in sorted(_TYPEC.glob("port[0-9]*")) if _TYPEC.is_dir() else []:
        if "-" in d.name:
            continue
        out.append({"name": d.name, "data": chosen(text(d / "data_role")), "power": chosen(text(d / "power_role")), "mode": text(d / "power_operation_mode"), "revision": text(d / "usb_power_delivery_revision"),
                    "partner": (_TYPEC / f"{d.name}-partner").exists(), "cable": text(_TYPEC / f"{d.name}-cable" / "type")})
    return jsonify({"ok": True, "ports": out})


@bp.route("/api/start", methods=["POST"])
def start() -> Any:
    body = _body()
    cc, has_vbus = int(_num(body, "cc_channel", 0, 0, 1)), bool(body.get("vbus", True))
    recording = Recording(RATE, "Analog Discovery", "scope", _num(body, "threshold_v", 0.55, 0.3, 0.8), has_vbus)
    _session.listen(recording, int(_num(body, "device_index", -1, -1, 63)), cc, 1 - cc if has_vbus else None, _num(body, "seconds", 30, 1, 600), _num(body, "cc_probe", 1, 1, 10), _num(body, "vbus_probe", 1, 1, 100))
    return jsonify({"ok": True, **_status()})


@bp.route("/api/stop", methods=["POST"])
def stop() -> Any:
    _session.stop()
    return jsonify({"ok": True, **_status()})


@bp.route("/api/example", methods=["POST"])
def example() -> Any:
    from pyontrust.analysis.usb import examples

    cc, vbus, rate = examples.charger(2e6)
    r = Recording(rate, "Example: a 65 W charger and a laptop (made up)", "example")
    for i in range(0, len(cc), 40_000):
        r.feed(cc[i:i + 40_000], vbus[i:i + 40_000])
    r.feed(cc[:0], vbus[:0], True)
    _session.begin(r)
    return jsonify({"ok": True, **_status()})


def read_csv(text: str) -> tuple[Any, Any, float]:
    """CC and VBUS (or None) in V, and the sample rate. Head lines are passed over; the rate comes from the times."""
    import numpy as np

    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
    if not lines:
        raise _BadRequest("the file is empty")
    delimiter = next((d for d in (";", "\t", ",") if d in lines[-1]), ",")
    out = []
    for row in csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter):
        try:
            out.append([float(c.replace(",", ".")) for c in row[:3] if c.strip()])
        except ValueError:
            if out:
                raise _BadRequest(f"line {len(out) + 1} has something that is not a number") from None
    if len(out) < 100 or len(out[0]) < 2 or any(len(r) != len(out[0]) for r in out):
        raise _BadRequest("the file needs the columns time (s), CC (V) and, if measured, VBUS (V)")
    a = np.array(out)
    step = float(np.median(np.diff(a[:, 0])))
    if not step > 0:
        raise _BadRequest("the times in the first column must grow")
    return a[:, 1], a[:, 2] if a.shape[1] > 2 else None, 1 / step


@bp.route("/api/open", methods=["POST"])
def open_file() -> Any:
    cc, vbus, rate = read_csv(request.get_data().decode("utf-8", "replace"))
    try:
        r = Recording(rate, str(request.args.get("name") or "recording")[:120], "file", has_vbus=vbus is not None)
    except ValueError as exc:
        raise _BadRequest(str(exc)) from None
    r.feed(cc, vbus if vbus is not None else cc[:0], True)
    _session.begin(r)
    return jsonify({"ok": True, **_status()})


@bp.route("/api/result")
def result() -> Any:
    r = _session.recording
    return jsonify({"ok": True, **_status(), "result": r.result() if r else None})


@bp.route("/api/wave")
def wave() -> Any:
    from pyontrust.analysis.usb import pd

    r = _session.recording
    try:
        n = int(request.args.get("n", 0))
    except ValueError:
        raise _BadRequest("'n' must be a whole number") from None
    w = r.waves[n] if r and 0 <= n < len(r.waves) else None
    if w is None:
        return jsonify({"ok": False, "error": "this message's line is not kept"}), 404
    import numpy as np

    rate = r.rate if r else 0
    if rate < 1.9e6 and len(w) > 2 * pd.REACH:
        w, rate = pd.finer(w).round(3), rate * pd.FINE
    high, low = float(np.percentile(w, 90)), float(np.percentile(w, 10))
    return jsonify({"ok": True, "v": w.tolist(), "rate_hz": rate, "high": high, "low": low})
