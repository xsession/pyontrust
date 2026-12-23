"""SDR page: the HackRF One as a spectrum analyser, recorder and receiver.

Mounts at ``/sdr/``:

- ``GET  /api/devices``      the HackRFs that are plugged in, and which of the hackrf tools are installed
- ``POST /api/start``        start the live view, or give it new settings
- ``POST /api/stop``         stop it
- ``GET  /api/spectrum``     the live spectrum, peak hold and peaks
- ``POST /api/hold/clear``   forget the peak hold
- ``POST /api/sweep``        power over a wide band (hackrf_sweep)
- ``POST /api/record``       an IQ recording into ``artifacts/sdr``
- ``POST /api/listen``       demodulate a few seconds to a WAV file
- ``GET  /api/recordings``   what is in ``artifacts/sdr``
- ``GET  /files/<name>``     one of those files

The radio is the one FlowLab's SDR blocks use (:func:`pyontrust.sdr.receiver.get_receiver`). The source
``simulated`` is a made-up band for trying the page without a radio; every answer says ``simulated`` then.
"""
from __future__ import annotations

import logging
import pathlib
import re
import threading
import time
from typing import Any

from flask import Blueprint, current_app, jsonify, request, send_from_directory

logger = logging.getLogger("pyontrust.gateway.sdr")

_WEB_DIR = pathlib.Path(__file__).resolve().parent.parent / "web" / "sdr"
bp = Blueprint("sdr", __name__, static_folder=str(_WEB_DIR), static_url_path="/static")

MAX_RECORD_S = 30.0
MAX_LISTEN_S = 20.0
_NAME = re.compile(r"[\w-][\w.-]{0,79}")


class _BadRequest(ValueError):
    pass


def _folder() -> pathlib.Path:
    service = current_app.extensions.get("artifact_service")
    root = pathlib.Path(service.root) if service is not None else pathlib.Path("artifacts")
    return root / "sdr"


def _body() -> dict[str, Any]:
    body = request.get_json(silent=True)
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise _BadRequest("the request body is a JSON object")
    return body


def _num(body: dict, name: str, default: float, low: float | None = None, high: float | None = None) -> float:
    value = body.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise _BadRequest(f"'{name}' must be a number")
    try:
        number = float(value)
    except ValueError:
        raise _BadRequest(f"'{name}' must be a number") from None
    if number != number or (low is not None and number < low) or (high is not None and number > high):
        raise _BadRequest(f"'{name}' must be between {low:g} and {high:g}")
    return number


def _source(body: dict) -> str:
    source = body.get("source", "hackrf")
    if source not in ("hackrf", "simulated"):
        raise _BadRequest("'source' is 'hackrf' or 'simulated'")
    return source


def _config(body: dict) -> Any:
    from pyontrust.sdr.hackrf import HackRFConfig

    serial = body.get("serial") or None
    if serial is not None and not isinstance(serial, str):
        raise _BadRequest("'serial' is text")
    return HackRFConfig(freq_hz=_num(body, "freq_mhz", 100.0, 1, 6000) * 1e6,
                        sample_rate_hz=_num(body, "sample_rate_msps", 2.0, 2, 20) * 1e6,
                        lna_gain_db=int(_num(body, "lna_gain_db", 16, 0, 40)), vga_gain_db=int(_num(body, "vga_gain_db", 20, 0, 62)),
                        amp_enable=bool(body.get("amp_enable", False)), serial=serial).checked()


def _answer(work: Any) -> Any:
    """Run *work*; what the user got wrong is a 400, what the radio got wrong a 503."""
    from pyontrust.sdr.hackrf import HackRFError

    try:
        return jsonify(work())
    except (_BadRequest, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    except HackRFError as exc:
        return jsonify({"error": str(exc)}), 503


def _stamp(prefix: str) -> str:
    return f"{prefix}_{time.strftime('%Y%m%d_%H%M%S')}"


def _name(body: dict, prefix: str) -> str:
    name = body.get("name") or _stamp(prefix)
    if not isinstance(name, str) or not _NAME.fullmatch(name) or ".." in name:
        raise _BadRequest("a name has letters, digits and - _ . only")
    return name


# ── Page ────────────────────────────────────────────────────────────────

def _warm_up() -> None:
    """Import the signal processing while the page loads, so that its first request does not wait for SciPy."""
    def load() -> None:
        try:
            import pyontrust.sdr.receiver  # noqa: F401
        except ImportError:                                    # the request that needs it reports it
            pass

    threading.Thread(target=load, name="sdr-import", daemon=True).start()


@bp.route("/")
def index() -> Any:
    _warm_up()
    return send_from_directory(str(_WEB_DIR), "index.html")


# ── Devices ─────────────────────────────────────────────────────────────

@bp.route("/api/devices")
def devices() -> Any:
    from pyontrust.sdr.hackrf import HackRFError, find_tool, list_devices
    from pyontrust.sdr.receiver import get_receiver

    tools = {name: bool(find_tool(name)) for name in ("hackrf_info", "hackrf_transfer", "hackrf_sweep")}
    receiver = get_receiver()
    found: list[dict[str, Any]] = []
    error = None
    if receiver.running and receiver.source == "hackrf":
        # hackrf_info cannot look at a radio that is streaming; it is there, or the stream would have ended
        serial = receiver.config.serial or ""
        found = [{"device_id": serial, "label": "HackRF One (streaming)", "driver": "hackrf", "serial": serial, "hardware": None}]
    else:
        try:
            found = [{"device_id": d.device_id, "label": d.label, "driver": d.driver, "serial": d.serial, "hardware": d.hardware}
                     for d in list_devices()]
        except HackRFError as exc:
            error = str(exc)
    return jsonify({"tools": tools, "devices": found, "error": error, "status": receiver.status()})


# ── Live view ───────────────────────────────────────────────────────────

@bp.route("/api/start", methods=["POST"])
def start() -> Any:
    from pyontrust.sdr.receiver import get_receiver

    def work() -> dict:
        body = _body()
        receiver = get_receiver()
        receiver.start(_source(body), _config(body), int(_num(body, "fft_size", 2048, 64, 65536)), _num(body, "average", 0.6, 0, 0.98))
        return receiver.status()

    return _answer(work)


@bp.route("/api/stop", methods=["POST"])
def stop() -> Any:
    from pyontrust.sdr.receiver import get_receiver

    receiver = get_receiver()
    receiver.stop()
    return jsonify(receiver.status())


@bp.route("/api/status")
def status() -> Any:
    from pyontrust.sdr.receiver import get_receiver

    return jsonify(get_receiver().status())


@bp.route("/api/spectrum")
def spectrum() -> Any:
    from pyontrust.sdr.receiver import get_receiver

    try:
        bins = min(4096, max(64, int(request.args.get("bins", 1024))))
    except ValueError:
        return jsonify({"error": "'bins' must be a number"}), 400
    return jsonify(get_receiver().spectrum(bins))


@bp.route("/api/hold/clear", methods=["POST"])
def clear_hold() -> Any:
    from pyontrust.sdr.receiver import get_receiver

    get_receiver().clear_hold()
    return jsonify({"ok": True})


# ── Sweep ───────────────────────────────────────────────────────────────

@bp.route("/api/sweep", methods=["POST"])
def sweep() -> Any:
    import numpy as np
    from pyontrust.sdr import dsp
    from pyontrust.sdr.receiver import get_receiver, reduce_spectrum

    def work() -> dict:
        body = _body()
        source = _source(body)
        start_mhz, stop_mhz = int(_num(body, "start_mhz", 80, 0, 7250)), int(_num(body, "stop_mhz", 110, 0, 7250))
        result = get_receiver().sweep(start_mhz, stop_mhz, int(_num(body, "bin_width_khz", 500, 2.445, 5000) * 1e3),
                                      int(_num(body, "sweeps", 1, 1, 50)), source, _config(dict(body, freq_mhz=100, sample_rate_msps=20)))
        freqs, level = result["freq_hz"], result["level_db"]
        plot_f, plot_level = reduce_spectrum(freqs, level, 2048)
        return {"freq_hz": plot_f.tolist(), "level_db": np.round(plot_level, 2).tolist(), "bins": len(freqs),
                "peaks": dsp.find_peaks(freqs, level, 8), "simulated": source == "simulated",
                "start_mhz": start_mhz, "stop_mhz": stop_mhz}

    return _answer(work)


# ── Recording and listening ─────────────────────────────────────────────

def _capture(body: dict, seconds: float) -> Any:
    """Samples for a recording: from the live view if it runs, with the settings of the request otherwise."""
    from pyontrust.sdr.receiver import get_receiver

    receiver = get_receiver()
    if receiver.running:
        return receiver.capture(int(receiver.config.sample_rate_hz * seconds))
    config = _config(body)
    return receiver.capture(int(config.sample_rate_hz * seconds), _source(body), config)


@bp.route("/api/record", methods=["POST"])
def record() -> Any:
    from pyontrust.sdr.receiver import write_recording

    def work() -> dict:
        body = _body()
        fmt = body.get("format", "cs8")
        if fmt not in ("cs8", "cu8", "cs16", "cf32"):
            raise _BadRequest("'format' is cs8, cu8, cs16 or cf32")
        name = _name(body, "iq")
        iq = _capture(body, _num(body, "duration_s", 1.0, 0.01, MAX_RECORD_S))
        meta = write_recording(_folder(), name, iq, fmt)
        return dict(meta, url=f"files/{meta['file']}")

    return _answer(work)


@bp.route("/api/listen", methods=["POST"])
def listen() -> Any:
    import numpy as np
    from pyontrust.sdr.blocks import write_wav
    from pyontrust.sdr.receiver import demodulate

    def work() -> dict:
        body = _body()
        mode = body.get("mode", "wbfm")
        if mode not in ("wbfm", "nbfm", "am"):
            raise _BadRequest("'mode' is wbfm, nbfm or am")
        offset = _num(body, "offset_khz", 0.0, -10000, 10000) * 1e3
        name = _name(body, f"audio_{mode}")
        iq = _capture(body, _num(body, "duration_s", 3.0, 0.2, MAX_LISTEN_S))
        audio, rate = demodulate(iq, mode, offset, 48000.0)
        folder = _folder()
        folder.mkdir(parents=True, exist_ok=True)
        write_wav(folder / f"{name}.wav", audio, rate)
        rms = float(np.sqrt(np.mean(np.asarray(audio, dtype=np.float64) ** 2))) if len(audio) else 0.0
        return {"file": f"{name}.wav", "url": f"files/{name}.wav", "audio_rate_hz": rate, "duration_s": round(len(audio) / rate, 3),
                "station_mhz": round((iq.center_freq_hz + offset) / 1e6, 6), "mode": mode, "rms": round(rms, 5),
                "simulated": iq.simulated}

    return _answer(work)


@bp.route("/api/recordings")
def recordings() -> Any:
    folder = _folder()
    files = []
    if folder.is_dir():
        for path in sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if path.is_file() and path.suffix.lower() in (".cs8", ".cu8", ".cs16", ".cf32", ".wav"):
                files.append({"file": path.name, "url": f"files/{path.name}", "bytes": path.stat().st_size,
                              "modified": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(path.stat().st_mtime))})
    return jsonify({"folder": str(folder), "files": files[:200]})


@bp.route("/files/<name>")
def recording_file(name: str) -> Any:
    if not _NAME.fullmatch(name) or ".." in name:
        return jsonify({"error": "no such file"}), 404
    return send_from_directory(str(_folder().resolve()), name, as_attachment=not name.endswith(".wav"))
