"""USB analyser page: what goes over USB, from this computer, from a file, or from the wire.

Mounts at ``/usb/``:

- ``GET  /api/state``         can this computer be listened to, what is plugged in, what is running
- ``POST /api/live/start``    listen to one device or bus with the kernel's USB monitor (Linux)
- ``POST /api/live/unlock``   load that monitor and let this user read it; the system asks for the password
- ``POST /api/wire/start``    low or full speed from D+ and D- with an Analog Discovery's digital inputs
- ``POST /api/stop``          end either
- ``POST /api/open``          a pcap or pcapng file (the request body)
- ``POST /api/example``       a made-up capture
- ``GET  /api/rows``          the transfers from ``start`` on, with the devices and the mistakes
- ``GET  /api/save.pcap``     the capture as a file for Wireshark

Listening only: nothing is ever sent to a device.
"""
from __future__ import annotations

import logging
import os
import pathlib
import shutil
import subprocess
import threading
import time
from typing import Any

from flask import Blueprint, Response, jsonify, request, send_from_directory

logger = logging.getLogger("pyontrust.gateway.usb")
_WEB_DIR = pathlib.Path(__file__).resolve().parent.parent / "web" / "usb"
bp = Blueprint("usb", __name__, static_folder=str(_WEB_DIR), static_url_path="/static")

LOW_RATE, FULL_RATE = 12.5e6, 100e6
MAX_ROWS = 20_000
MAX_SECONDS = 60.0
CHUNK = 1000                                                    # rows in one answer


class _BadRequest(ValueError):
    pass


class WireJob:
    """Captures D+ and D- in the background."""

    def __init__(self, device: int, dp: int, dm: int, speed: str, seconds: float) -> None:
        self.device, self.dp, self.dm, self.speed, self.seconds = device, dp, dm, speed, seconds
        self.rows: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.error, self.note = "", ""
        self.packets = 0
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="usb-wire", daemon=True)

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(3)

    def snapshot(self) -> list[dict[str, Any]]:
        return list(self.rows)

    def _run(self) -> None:
        from pyontrust.analysis.usb import packets as p
        from pyontrust.gateway.blueprints.waveforms import hold

        try:
            with hold(self.device, "the USB analyser listens") as dev:
                began = time.monotonic()
                over = lambda: self._stop.is_set() or time.monotonic() - began > self.seconds              # noqa: E731
                if self.speed == "auto":
                    raw, _, ok = dev.logic_capture(FULL_RATE, timeout_s=0.5)
                    a, b = self._split(raw)
                    if not ok or not (a.any() or b.any()):
                        raise RuntimeError("both wires are low: is the device plugged in, and are D+, D- and GND connected?")
                    self.speed = p.find_speed(a, b)
                self._windows(dev, p, over, began)
        except Exception as exc:  # noqa: BLE001 - shown on the page
            logger.info("usb wire capture: %s", exc)
            self.error = str(exc)

    def _split(self, raw: Any) -> tuple[Any, Any]:
        return raw >> self.dp & 1, raw >> self.dm & 1

    def _windows(self, dev: Any, p: Any, over: Any, began: float) -> None:
        """One full buffer after another. The device cannot send the inputs on as fast as this without losing some of them."""
        low = self.speed == "low"
        self.note = f"The wire is read {'about a millisecond' if low else 'a sixth of a millisecond'} at a time, each begun by a packet: what lies between is not seen."
        start = {"rise": 1 << self.dp} if low else {"fall": 1 << self.dp}                 # D+ leaves its resting level: a packet begins
        while not over() and len(self.rows) < MAX_ROWS:
            raw, rate, ok = dev.logic_capture(LOW_RATE if low else FULL_RATE, timeout_s=0.3, **start)
            if ok:
                t0 = time.monotonic() - began
                got = p.decode_wire(*self._split(raw), rate, self.speed, t0)
                self.packets += len(got["packets"])
                self.events += got["events"]
                self.rows += p.piece(got, t0)


class _Session:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.job: Any = None                                          # capture.Live or WireJob
        self.rows: list[dict[str, Any]] = []
        self.source, self.name = "", ""
        self.names: dict[tuple[int, int], str] = {}
        self.turn = 0                                                 # a new capture: the page starts its list anew
        self.cache: tuple[Any, dict[str, Any]] | None = None

    def begin(self, source: str, name: str, rows: list[dict[str, Any]] | None = None, job: Any = None, names: dict[tuple[int, int], str] | None = None) -> None:
        with self.lock:
            if self.job is not None:
                self.job.stop()
            self.job, self.rows, self.source, self.name, self.names, self.cache = job, rows or [], source, name, names or {}, None
            self.turn += 1

    def result(self) -> dict[str, Any]:
        from pyontrust.analysis.usb import transfers

        with self.lock:
            rows = self.job.snapshot() if self.job is not None else self.rows
            key = (self.turn, len(rows))
            if self.cache is None or self.cache[0] != key:
                self.cache = (key, transfers.analyse(rows, self.names))
            return self.cache[1]

    def status(self) -> dict[str, Any]:
        job = self.job
        return {"turn": self.turn, "source": self.source, "name": self.name, "running": bool(job is not None and job.running), "error": getattr(job, "error", ""),
                "note": getattr(job, "note", "") or ("The capture is full and has stopped." if getattr(job, "full", False) else ""), "speed": getattr(job, "speed", "") if self.source == "wire" else ""}


_session = _Session()


def activity() -> dict[str, str] | None:
    return {"state": "running", "label": "USB capture"} if _session.status()["running"] else None


def _body() -> dict[str, Any]:
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        raise _BadRequest("the request body is a JSON object")
    return body


def _whole(body: dict[str, Any], name: str, default: int, low: int, high: int) -> int:
    try:
        v = int(body.get(name, default))
    except (TypeError, ValueError):
        raise _BadRequest(f"'{name}' must be a whole number") from None
    if not low <= v <= high:
        raise _BadRequest(f"'{name}' must be between {low} and {high}")
    return v


@bp.errorhandler(_BadRequest)
def _bad(exc: _BadRequest) -> Any:
    return jsonify({"ok": False, "error": str(exc)}), 400


@bp.route("/")
def index() -> Response:
    return send_from_directory(str(_WEB_DIR), "index.html")


@bp.route("/api/state")
def state() -> Any:
    from pyontrust.analysis.usb import capture

    return jsonify({"ok": True, "live": capture.live_state(), "devices": capture.devices(), **_session.status()})


@bp.route("/api/live/unlock", methods=["POST"])
def unlock() -> Any:
    from pyontrust.analysis.usb import capture

    if not capture.live_state()["can_fix"]:
        return jsonify({"ok": True, "live": capture.live_state()})
    if not shutil.which("pkexec"):
        return jsonify({"ok": False, "error": "pkexec is not installed, so the system cannot ask for the password. As administrator: modprobe usbmon, then let this user read /dev/usbmon*"}), 409
    try:
        done = subprocess.run(capture.unlock_command(os.getuid()), capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return jsonify({"ok": False, "error": "nobody answered the system's question for the password"}), 409
    if done.returncode:
        why = "it was not allowed" if done.returncode in (126, 127) else done.stderr.strip()[-300:] or f"code {done.returncode}"
        return jsonify({"ok": False, "error": f"The USB monitor stays off: {why}"}), 409
    return jsonify({"ok": True, "live": capture.live_state()})


@bp.route("/api/live/start", methods=["POST"])
def live_start() -> Any:
    from pyontrust.analysis.usb import capture

    body = _body()
    bus, dev = _whole(body, "bus", 0, 0, 255), _whole(body, "dev", 0, 0, 127)
    job = capture.Live(bus, dev)
    try:
        job.start()
    except capture.CaptureError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 409
    names = {(d["bus"], d["dev"]): d["name"] for d in capture.devices()}
    _session.begin("computer", names.get((bus, dev)) or (f"bus {bus}" if bus else "all buses"), job=job, names=names)
    return jsonify({"ok": True, **_session.status()})


@bp.route("/api/wire/start", methods=["POST"])
def wire_start() -> Any:
    body = _body()
    dp, dm = _whole(body, "dp", 0, 0, 15), _whole(body, "dm", 1, 0, 15)
    if dp == dm:
        raise _BadRequest("D+ and D- need an input each")
    speed = body.get("speed", "auto")
    if speed not in ("auto", "low", "full"):
        raise _BadRequest("the speed is 'auto', 'low' or 'full'")
    job = WireJob(_whole(body, "device_index", -1, -1, 63), dp, dm, speed, _whole(body, "seconds", 5, 1, int(MAX_SECONDS)))
    _session.begin("wire", f"D+ on DIO {dp}, D- on DIO {dm}", job=job)
    job.start()
    return jsonify({"ok": True, **_session.status()})


@bp.route("/api/stop", methods=["POST"])
def stop() -> Any:
    if _session.job is not None:
        _session.job.stop()
    return jsonify({"ok": True, **_session.status()})


@bp.route("/api/open", methods=["POST"])
def open_file() -> Any:
    from pyontrust.analysis.usb import capture

    try:
        got = capture.read(request.get_data())
    except capture.CaptureError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    _session.begin("file", str(request.args.get("name") or "capture")[:120], got["rows"])
    return jsonify({"ok": True, **_session.status()})


@bp.route("/api/example", methods=["POST"])
def example() -> Any:
    from pyontrust.analysis.usb import examples

    _session.begin("example", "Example: a serial adapter starts (made up)", examples.computer())
    return jsonify({"ok": True, **_session.status()})


@bp.route("/api/rows")
def rows() -> Any:
    from pyontrust.analysis.usb import transfers

    try:
        start = max(0, int(request.args.get("start", 0)))
    except ValueError:
        raise _BadRequest("'start' must be a whole number") from None
    return jsonify({"ok": True, **_session.status(), "events": list(getattr(_session.job, "events", []))[-50:], **transfers.to_json(_session.result(), CHUNK, start)})


@bp.route("/api/save.pcap")
def save() -> Response:
    from pyontrust.analysis.usb import capture

    raw = capture.write(_session.result()["rows"])
    return Response(raw, mimetype="application/vnd.tcpdump.pcap", headers={"Content-Disposition": f"attachment; filename=usb_{time.strftime('%Y%m%d_%H%M%S')}.pcap"})
