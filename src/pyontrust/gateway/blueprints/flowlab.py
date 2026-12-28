"""FlowLab blueprint — LabVIEW-style visual dataflow experiment designer.

Mounts at ``/flowlab/`` and provides:

- ``GET  /flowlab/``              → block-diagram SPA
- ``POST /flowlab/api/execute``   → execute a diagram (topological sort)
- ``POST /flowlab/api/save``      → persist diagram JSON
- ``GET  /flowlab/api/load``      → retrieve saved diagram
- ``POST /flowlab/api/stop``      → request execution abort
- ``GET  /flowlab/api/blocks``    → available block types
"""
from __future__ import annotations

import json
from typing import Any
import logging
import pathlib
import re
import threading

from flask import Blueprint, current_app, jsonify, request, send_from_directory

from pyontrust.gateway.flowlab_engine import FlowLabEngine
from pyontrust.gateway.hil_flowlab_converter import diagram_to_hil, hil_to_diagram
from pyontrust.gateway.flowlab_codegen import diagram_to_python, extract_diagram_from_python

logger = logging.getLogger("pyontrust.gateway.flowlab")


_NAME_RE = re.compile(r"^[\w][\w .\-]{0,79}$")


def _safe_json_path(base: pathlib.Path, name: Any) -> pathlib.Path:
    """``base/<name>.json`` for a plain file name only (no paths, no '..').

    Raises ValueError for anything that could escape ``base``.
    """
    name = name.strip() if isinstance(name, str) else ""
    if not _NAME_RE.match(name) or ".." in name:
        raise ValueError("Invalid name — use letters, digits, space, '.', '-', '_' (max 80)")
    path = (base / f"{name}.json").resolve()
    if path.parent != base.resolve():
        raise ValueError("Invalid name")
    return path

_WEB_DIR = pathlib.Path(__file__).resolve().parent.parent / "web" / "flowlab"
_SAVE_DIR = pathlib.Path("data") / "flowlab_diagrams"
_HIL_DIR = pathlib.Path("data") / "profiles"        # the folder the Configuration page lists

bp = Blueprint(
    "flowlab",
    __name__,
    static_folder=str(_WEB_DIR),
    static_url_path="/static",
)


@bp.errorhandler(ValueError)
def _bad_value(exc: ValueError):
    """Invalid user input (e.g. an unsafe file name) is a 400, not a crash."""
    return jsonify({"ok": False, "error": str(exc)}), 400

# Shared engine instance per process
_engine: FlowLabEngine | None = None
_lock = threading.Lock()


def _get_engine() -> FlowLabEngine:
    global _engine
    if _engine is None:
        _engine = FlowLabEngine()
    return _engine


# ── SPA ──────────────────────────────────────────────────────────────

@bp.route("/")
def index():
    return send_from_directory(str(_WEB_DIR), "index.html")


# ── Execute diagram ──────────────────────────────────────────────────

@bp.route("/api/execute", methods=["POST"])
def execute():
    body = request.get_json(force=True)
    if not body or "blocks" not in body:
        return jsonify({"error": "Invalid diagram — missing 'blocks'"}), 400

    from pyontrust.gateway import context
    from pyontrust.gateway.blueprints.station import runs

    engine = _get_engine()
    actor = context.actor()
    run_id = runs().start("flowlab", "diagram", actor,
                          {"name": str(body.get("name", ""))[:80], "blocks": len(body.get("blocks", []))})
    try:
        with _lock:
            result = engine.execute(body)
    except Exception as exc:
        runs().finish(run_id, "error", {"error": str(exc)})
        raise
    verdict = str(result.get("verdict") or "").upper()
    errors = [bid for bid, r in (result.get("block_results") or {}).items()
              if isinstance(r, dict) and r.get("error")]
    outcome = "pass" if verdict == "PASS" else "fail" if verdict == "FAIL" else "error" if errors else "done"
    runs().finish(run_id, outcome, {"verdict": verdict or None, "failed_blocks": errors[:20],
                                    "elapsed_s": result.get("elapsed_s")})
    result["run_id"] = run_id
    return jsonify(result)


@bp.route("/api/stop", methods=["POST"])
def stop():
    engine = _get_engine()
    engine.request_stop()
    return jsonify({"stopped": True})


# ── Save / Load ──────────────────────────────────────────────────────

@bp.route("/api/save", methods=["POST"])
def save():
    body = request.get_json(force=True)
    name = body.get("name", "autosave")
    diagram = body.get("diagram", {})

    _SAVE_DIR.mkdir(parents=True, exist_ok=True)
    path = _safe_json_path(_SAVE_DIR, name)
    path.write_text(json.dumps(diagram, indent=2), encoding="utf-8")
    logger.info("FlowLab diagram saved: %s", path)
    return jsonify({"success": True, "path": str(path)})


@bp.route("/api/load")
def load():
    name = request.args.get("name", "autosave")
    path = _safe_json_path(_SAVE_DIR, name)
    if not path.exists():
        return jsonify({"diagram": None})
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return jsonify({"diagram": data})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@bp.route("/api/list")
def list_diagrams():
    _SAVE_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(_SAVE_DIR.glob("*.json"))
    return jsonify({"diagrams": [f.stem for f in files]})


# ── Block catalogue (mirror of JS catalogue for tooling) ─────────────

@bp.route("/api/blocks")
def block_types():
    engine = _get_engine()
    return jsonify({"blocks": list(engine.block_registry.keys())})


# ── Export as Python source ──────────────────────────────────────────

@bp.route("/api/export_python", methods=["POST"])
def export_python():
    """Convert the current FlowLab diagram to a standalone Python script.

    Accepts:
        {"diagram": {...}, "name": "optional_script_name"}
    Returns:
        {"source": "#!/usr/bin/env python3\\n..."}
    """
    body = request.get_json(force=True)
    diagram = body.get("diagram")
    if not diagram or not diagram.get("blocks"):
        return jsonify({"error": "Empty or invalid diagram"}), 400

    name = body.get("name", "flowlab_export")

    try:
        source = diagram_to_python(diagram, script_name=name)
        return jsonify({"source": source, "name": name})
    except Exception as exc:
        logger.exception("Python export failed")
        return jsonify({"error": str(exc)}), 500


# ── Import diagram from file ────────────────────────────────────────

@bp.route("/api/import_diagram", methods=["POST"])
def import_diagram():
    """Import a FlowLab diagram from a JSON file or Python script.

    Accepts multipart/form-data with a ``file`` field, or JSON body:
        - ``{"source": "...python source..."}`` — extract embedded diagram
        - ``{"diagram": {...}}`` — direct diagram JSON
    Returns:
        {"diagram": {...FlowLab diagram...}}
    """
    # Handle file upload (multipart)
    if request.content_type and "multipart" in request.content_type:
        f = request.files.get("file")
        if not f:
            return jsonify({"error": "No file uploaded"}), 400

        text = f.read().decode("utf-8", errors="replace")
        fname = f.filename or ""

        if fname.endswith(".py"):
            diagram = extract_diagram_from_python(text)
            if not diagram:
                return jsonify({"error": "No embedded FlowLab diagram found in .py file"}), 400
            return jsonify({"diagram": diagram, "source": "python"})

        elif fname.endswith(".json"):
            try:
                data = json.loads(text)
                # Could be a direct diagram or a wrapper
                if "blocks" in data:
                    return jsonify({"diagram": data, "source": "json"})
                elif "diagram" in data:
                    return jsonify({"diagram": data["diagram"], "source": "json"})
                else:
                    return jsonify({"error": "JSON file does not contain a FlowLab diagram (no 'blocks' key)"}), 400
            except json.JSONDecodeError as exc:
                return jsonify({"error": f"Invalid JSON: {exc}"}), 400

        else:
            return jsonify({"error": f"Unsupported file type: {fname}. Use .py or .json"}), 400

    # Handle JSON body
    body = request.get_json(force=True, silent=True) or {}

    # Direct diagram JSON
    if body.get("diagram") and body["diagram"].get("blocks"):
        return jsonify({"diagram": body["diagram"], "source": "json"})

    # Python source string
    source = body.get("source", "")
    if source:
        diagram = extract_diagram_from_python(source)
        if diagram:
            return jsonify({"diagram": diagram, "source": "python"})
        return jsonify({"error": "No embedded FlowLab diagram found in Python source"}), 400

    # Load from saved diagrams by name
    name = body.get("name", "")
    if name:
        path = _safe_json_path(_SAVE_DIR, name)
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return jsonify({"diagram": data, "source": "saved"})
            except Exception as exc:
                return jsonify({"error": f"Failed to load: {exc}"}), 500
        return jsonify({"error": f"Diagram not found: {name}"}), 404

    return jsonify({"error": "Provide a file upload, 'source' (Python), 'diagram' (JSON), or 'name'"}), 400


# ── HIL ↔ FlowLab conversion ─────────────────────────────────────────

@bp.route("/api/export_hil", methods=["POST"])
def export_hil():
    """Convert the current FlowLab diagram to a HIL test profile JSON.

    Accepts:
        {"diagram": {...}, "name": "optional_name"}
    Returns:
        {"profile": {...HIL profile JSON...}}
    """
    body = request.get_json(force=True)
    diagram = body.get("diagram")
    if not diagram or not diagram.get("blocks"):
        return jsonify({"error": "Empty or invalid diagram"}), 400

    # Allow overriding name
    name = body.get("name", "flowlab_export")
    diagram["name"] = name

    try:
        profile = diagram_to_hil(diagram)
        return jsonify({"profile": profile})
    except Exception as exc:
        logger.exception("HIL export failed")
        return jsonify({"error": str(exc)}), 500


@bp.route("/api/save_hil", methods=["POST"])
def save_hil():
    """Export diagram as HIL profile and save to profiles/ directory.

    Accepts:
        {"diagram": {...}, "name": "profile_name"}
    Returns:
        {"success": true, "path": "profiles/profile_name.json", "profile": {...}}
    """
    body = request.get_json(force=True)
    diagram = body.get("diagram")
    name = body.get("name", "flowlab_export")

    if not diagram or not diagram.get("blocks"):
        return jsonify({"error": "Empty or invalid diagram"}), 400

    diagram["name"] = name

    try:
        profile = diagram_to_hil(diagram)

        _HIL_DIR.mkdir(parents=True, exist_ok=True)
        path = _safe_json_path(_HIL_DIR, name)
        path.write_text(json.dumps(profile, indent=2), encoding="utf-8")

        logger.info("HIL profile saved: %s", path)
        return jsonify({"success": True, "path": str(path), "profile": profile})
    except Exception as exc:
        logger.exception("HIL save failed")
        return jsonify({"error": str(exc)}), 500


@bp.route("/api/import_hil", methods=["POST"])
def import_hil():
    """Import a HIL test profile and convert to a FlowLab diagram.

    Accepts:
        {"profile": {...HIL profile JSON...}}
      OR
        {"name": "profile_name"}  (load from profiles/ directory)
    Returns:
        {"diagram": {...FlowLab diagram...}}
    """
    body = request.get_json(force=True)

    profile = body.get("profile")
    if not profile:
        # Try loading from file
        name = body.get("name", "")
        if not name:
            return jsonify({"error": "Provide 'profile' JSON or 'name' to load from disk"}), 400

        path = _safe_json_path(_HIL_DIR, name)
        if not path.exists():
            return jsonify({"error": f"Profile not found: {path}"}), 404
        try:
            profile = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            return jsonify({"error": f"Failed to load profile: {exc}"}), 500

    try:
        diagram = hil_to_diagram(profile)
        return jsonify({"diagram": diagram})
    except Exception as exc:
        logger.exception("HIL import failed")
        return jsonify({"error": str(exc)}), 500


@bp.route("/api/hil_profiles")
def list_hil_profiles():
    """List available HIL profile JSON files from profiles/ directory."""
    _HIL_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(_HIL_DIR.glob("*.json"))
    profiles = []
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            profiles.append({
                "name": f.stem,
                "description": data.get("description", ""),
                "steps": len(data.get("steps", data.get("actions", []))),
            })
        except Exception:
            profiles.append({"name": f.stem, "description": "(parse error)", "steps": 0})
    return jsonify({"profiles": profiles})


@bp.route("/api/run_hil", methods=["POST"])
def run_hil():
    """Export diagram to HIL, then execute via /hil/api/start.

    Accepts:
        {"diagram": {...}}
    Returns:
        {"profile": {...}, "execution": "started"|"error"}
    """
    body = request.get_json(force=True)
    diagram = body.get("diagram")
    if not diagram or not diagram.get("blocks"):
        return jsonify({"error": "Empty or invalid diagram"}), 400

    try:
        # Convert diagram to profile
        name = body.get("name", "flowlab_hil_run")
        diagram["name"] = name
        profile = diagram_to_hil(diagram)

        # Save as temp profile
        _HIL_DIR.mkdir(parents=True, exist_ok=True)
        path = _HIL_DIR / "_flowlab_run.json"
        path.write_text(json.dumps(profile, indent=2), encoding="utf-8")

        # Try to start via test service
        try:
            from pyontrust.services.test_service import TestService
            svc = current_app.extensions.get("test_service")
            if svc and isinstance(svc, TestService):
                result = svc.start_profile(str(path))
                return jsonify({
                    "profile": profile,
                    "execution": "started",
                    "run_id": result.get("run_id") if isinstance(result, dict) else str(result),
                })
            else:
                return jsonify({
                    "profile": profile,
                    "execution": "no_test_service",
                    "message": "Profile exported but TestService not available. Use /hil/ to run manually.",
                    "profile_path": str(path),
                })
        except Exception as exc:
            logger.warning("Could not auto-start HIL run: %s", exc)
            return jsonify({
                "profile": profile,
                "execution": "saved_only",
                "message": f"Profile saved to {path}. Start via HIL dashboard.",
                "profile_path": str(path),
            })

    except Exception as exc:
        logger.exception("Run as HIL failed")
        return jsonify({"error": str(exc)}), 500
