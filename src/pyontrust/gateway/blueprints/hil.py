"""HIL Dashboard blueprint — real-time test execution UI + API.

Mounts at ``/hil/`` and provides:

- ``GET  /hil/``                  → SPA dashboard
- ``GET  /hil/api/profiles``      → available profiles (the default one first)
- ``POST /hil/api/start``         → start a profile run (no profile → the default)
- ``POST /hil/api/stop``          → request stop
- ``GET  /hil/api/status``        → current run status
- ``GET  /hil/api/history``       → run history
- ``GET  /hil/api/events/<ch>``   → recent events from a channel
- ``GET  /hil/api/channels``      → list event channels
"""
from __future__ import annotations

import json
import pathlib
import threading
from urllib.parse import quote

from flask import Blueprint, current_app, jsonify, request, send_from_directory

_WEB_DIR = pathlib.Path(__file__).resolve().parent.parent / "web" / "hil"

bp = Blueprint(
    "hil",
    __name__,
    static_folder=str(_WEB_DIR),
    static_url_path="/hil/static",
)


# ── SPA ─────────────────────────────────────────────────────────────────

@bp.route("/")
def index():
    return send_from_directory(str(_WEB_DIR), "index.html")


# ── Test execution API ──────────────────────────────────────────────────

@bp.route("/api/profiles")
def profiles():
    from pyontrust.services.test_service import DEFAULT_PROFILE, list_profiles

    return jsonify({"default": DEFAULT_PROFILE, "profiles": list_profiles()})


@bp.route("/api/start", methods=["POST"])
def start_test():
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    profile_path = body.get("profile") or ""      # empty: the default profile

    test_svc = current_app.extensions.get("test_service")
    if test_svc is None:
        return jsonify({"error": "Test service not available"}), 503

    _listen(test_svc)
    result = test_svc.start_profile(
        profile_path,
        bench_overrides=body.get("bench_overrides"),
        meta=body.get("meta"),
    )
    if "error" in result:
        status_code = {"refused": 400, "not_found": 404}.get(result["state"], 409)
    else:
        status_code = 200
        try:
            _track_run(test_svc, result.get("run_id", ""), result.get("profile", profile_path))
        except Exception:      # the run has started; station bookkeeping must not turn it into an error
            current_app.logger.warning("HIL run %s not recorded in the run registry",
                                       result.get("run_id"), exc_info=True)
    return jsonify(result), status_code


# ── run registry: HIL runs finish on the service's thread ───────────────
_PENDING: dict[str, tuple] = {}        # HIL run id -> (run registry, id there)
_EARLY: dict[str, tuple] = {}          # HIL run id -> how it ended, of runs that were over before they were registered
_TRACK_LOCK = threading.Lock()
_OUTCOMES = {"PASS": "pass", "WARN": "pass", "FAIL": "fail", "ERROR": "error"}


def _read_json(path: pathlib.Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _close_run(reg, run_id: str, state: str, info: dict) -> None:
    """Write how a run ended: the verdict of its limits, not merely that it ended."""
    summary = {"error": info["error"]} if info.get("error") else {}
    folder = pathlib.Path(info["artifacts_dir"]) if info.get("artifacts_dir") else None
    kind, artifacts = None, []
    outcome = {"finished": "done", "stopped": "aborted"}.get(state, "error")
    if folder is not None:
        summary["artifact"] = folder.name
        artifacts = [f"/artifacts/?q={quote(folder.name)}"]
        verdict = _read_json(folder / "verdict.json")
        if state == "finished" and verdict.get("verdict"):
            summary["verdict"] = verdict["verdict"]
            outcome = _OUTCOMES.get(str(verdict["verdict"]).upper(), "done")
            results = verdict.get("results")
            summary["failed"] = [f"{r.get('step') or 'run'}: {r.get('metric')}" for r in (results if isinstance(results, list) else [])
                                 if isinstance(r, dict) and r.get("verdict") not in (None, "PASS")][:20]
        if _read_json(folder / "meta.json").get("simulated"):
            summary["simulated"] = True
            kind = "profile (simulated)"                       # its yield is not that of real devices
    reg.finish(run_id, outcome, summary, artifacts, kind=kind)


def _listen(test_svc) -> None:
    """Hear of the end of every run; called before a run starts, so that a short one is not missed."""
    with _TRACK_LOCK:
        if getattr(test_svc, "_registry_listens", False):
            return
        test_svc._registry_listens = True

    def _on_change(state, info) -> None:
        value = getattr(state, "value", str(state)).lower()
        if value not in ("finished", "error", "stopped"):
            return
        hil_run_id = str(info.get("run_id", ""))
        with _TRACK_LOCK:
            known = _PENDING.pop(hil_run_id, None)
            if known is None:
                _EARLY[hil_run_id] = (value, info)
                while len(_EARLY) > 20:
                    _EARLY.pop(next(iter(_EARLY)))
        if known is not None:
            _close_run(*known, value, info)

    test_svc.on_state_change(_on_change)


def _track_run(test_svc, hil_run_id: str, profile_path: str) -> None:
    from pyontrust.gateway import context
    from pyontrust.gateway.blueprints.station import runs

    reg = runs()
    run_id = reg.start("hil", "profile", context.actor(), {"profile": profile_path, "hil_run_id": hil_run_id})
    with _TRACK_LOCK:
        early = _EARLY.pop(hil_run_id, None)
        if early is None:
            _PENDING[hil_run_id] = (reg, run_id)
    if early is not None:
        _close_run(reg, run_id, *early)


@bp.route("/api/stop", methods=["POST"])
def stop_test():
    test_svc = current_app.extensions.get("test_service")
    if test_svc is None:
        return jsonify({"error": "Test service not available"}), 503
    return jsonify(test_svc.request_stop())


@bp.route("/api/status")
def status():
    test_svc = current_app.extensions.get("test_service")
    if test_svc is None:
        return jsonify({"error": "Test service not available"}), 503
    return jsonify(test_svc.status())


@bp.route("/api/history")
def history():
    test_svc = current_app.extensions.get("test_service")
    if test_svc is None:
        return jsonify({"error": "Test service not available"}), 503
    limit = request.args.get("limit", 50, type=int)
    runs = test_svc.history(limit=limit)
    for run in runs:                                           # what the limits said of it, and where its files are
        folder = pathlib.Path(run["artifacts_dir"]) if run.get("artifacts_dir") else None
        if folder is None:
            continue
        run["artifact"] = folder.name
        try:
            verdict = json.loads((folder / "verdict.json").read_text(encoding="utf-8"))
            if isinstance(verdict, dict):
                results = verdict.get("results")
                run["verdict"] = verdict.get("verdict")
                run["results"] = [r for r in results if isinstance(r, dict)] if isinstance(results, list) else []
        except (OSError, ValueError):
            pass
        try:
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
            run["simulated"] = bool(meta.get("simulated")) if isinstance(meta, dict) else False
        except (OSError, ValueError):
            pass
    return jsonify(runs)


# ── Event channels ──────────────────────────────────────────────────────

@bp.route("/api/channels")
def channels():
    log_svc = current_app.extensions.get("log_service")
    if log_svc is None:
        return jsonify({"error": "Log service not available"}), 503
    return jsonify(log_svc.list_channels())


@bp.route("/api/events/<channel_name>")
def recent_events(channel_name: str):
    log_svc = current_app.extensions.get("log_service")
    if log_svc is None:
        return jsonify({"error": "Log service not available"}), 503
    n = request.args.get("n", 500, type=int)
    events = log_svc.recent_as_dicts(channel_name, n=n)
    return jsonify(events)
