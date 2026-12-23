"""Artifacts blueprint — browse, download, and manage test artifacts.

Mounts at ``/artifacts/`` and provides:

- ``GET  /artifacts/``                      → artifact browser SPA
- ``GET  /artifacts/api/list``              → list artifact entries
- ``GET  /artifacts/api/<run_id>``          → single entry detail
- ``GET  /artifacts/api/<run_id>/files``    → file listing
- ``GET  /artifacts/api/<run_id>/file/<name>`` → download file
- ``POST /artifacts/api/scan``              → re-index artifacts
- ``DELETE /artifacts/api/<run_id>``        → delete a run
"""
from __future__ import annotations

import json
import pathlib

from flask import Blueprint, Response, current_app, jsonify, request, send_from_directory

_WEB_DIR = pathlib.Path(__file__).resolve().parent.parent / "web" / "artifacts"

bp = Blueprint(
    "artifacts",
    __name__,
    static_folder=str(_WEB_DIR),
    static_url_path="/static",
)


@bp.route("/")
def index():
    return send_from_directory(str(_WEB_DIR), "index.html")


@bp.route("/api/list")
def list_artifacts():
    svc = current_app.extensions.get("artifact_service")
    if svc is None:
        return jsonify({"error": "Artifact service not available"}), 503
    limit = request.args.get("limit", 100, type=int)
    name_filter = request.args.get("q")
    entries = svc.list_entries(limit=limit, name_filter=name_filter)
    for entry in entries:                                      # what a run found, so the list says it without a click
        folder = svc.root / str(entry.get("run_id", ""))
        verdict, summary, meta = (_read_json(folder / name) for name in ("verdict.json", "summary.json", "meta.json"))
        entry["verdict"] = verdict.get("verdict")
        results = verdict.get("results")
        entry["failed"] = [f"{r.get('step') or 'run'}: {r.get('metric')}" for r in (results if isinstance(results, list) else [])
                           if isinstance(r, dict) and r.get("verdict") not in (None, "PASS")]
        entry["summary"] = {k: v for k, v in summary.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
        entry["simulated"], entry["error"] = bool(meta.get("simulated")), str(meta.get("error") or "")
    return jsonify(entries)


def _read_json(path: pathlib.Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


_TRACES: dict[tuple[str, int, float, int], dict] = {}        # (file, size, time, points) -> the thinned trace
LARGEST_TRACE = 512 * 1024 ** 2


def _thinned(path: pathlib.Path, points: int) -> dict:
    """At most ``points`` of a power trace: the lowest and the highest of each stretch, so peaks stay. The file is read
    line by line (a long run at a fast meter is hundreds of megabytes), and the result is kept until the file changes:
    the list asks for it again at every load."""
    info = path.stat()
    key = (str(path), info.st_size, info.st_mtime, points)
    if key in _TRACES:
        return _TRACES[key]
    if info.st_size > LARGEST_TRACE:
        raise ValueError(f"this trace is larger than {LARGEST_TRACE // 1024 ** 2} MiB")
    # the number of samples, to know how many go into one stretch (about 30 bytes a line: a first guess, then exact)
    with path.open("rb") as handle:
        samples = max(0, sum(1 for _ in handle) - 1)
    stretch = max(1, -(-samples * 2 // points))
    out_t: list[float] = []
    out_i: list[float] = []
    low = high = None                                        # (current, time) of the stretch
    count = 0
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        next(handle, None)                                   # the heading
        for line in handle:
            cells = line.split(",", 2)
            try:
                t, current = float(cells[0]), float(cells[1])
            except (ValueError, IndexError):
                continue
            if current != current:                           # NaN
                continue
            if low is None or current < low[0]:
                low = (current, t)
            if high is None or current > high[0]:
                high = (current, t)
            count += 1
            if count == stretch:
                for value, at in sorted({low, high}, key=lambda pair: pair[1]):
                    out_t.append(at)
                    out_i.append(value)
                low = high = None
                count = 0
    if low is not None and high is not None:
        for value, at in sorted({low, high}, key=lambda pair: pair[1]):
            out_t.append(at)
            out_i.append(value)
    result = {"t_s": out_t, "current_a": out_i, "samples": samples}
    if len(_TRACES) > 400:
        _TRACES.clear()
    _TRACES[key] = result
    return result


@bp.route("/api/<run_id>/trace")
def trace(run_id: str):
    """The power trace of a run, thinned to at most ``points`` (min and max of each stretch, so peaks stay)."""
    svc = current_app.extensions.get("artifact_service")
    if svc is None:
        return jsonify({"error": "Artifact service not available"}), 503
    entry = svc.get(run_id)                                  # only a run that is in the index: no path from the request
    path = pathlib.Path(entry.run_dir) / "power_trace.csv" if entry is not None else None
    if path is None or not path.is_file():
        return jsonify({"error": "This run has no trace"}), 404
    points = max(10, min(4000, request.args.get("points", 300, type=int)))
    try:
        return jsonify(_thinned(path, points))
    except (OSError, ValueError) as error:
        return jsonify({"error": str(error)}), 413 if "larger" in str(error) else 500


@bp.route("/api/<run_id>/files")
def list_files(run_id: str):
    svc = current_app.extensions.get("artifact_service")
    if svc is None:
        return jsonify({"error": "Artifact service not available"}), 503
    return jsonify(svc.list_files(run_id))


@bp.route("/api/<run_id>/file/<path:filename>")
def download_file(run_id: str, filename: str):
    svc = current_app.extensions.get("artifact_service")
    if svc is None:
        return jsonify({"error": "Artifact service not available"}), 503

    # Determine content type
    ext = pathlib.Path(filename).suffix.lower()
    mime_map = {
        ".json": "application/json",
        ".csv": "text/csv",
        ".md": "text/markdown",
        ".txt": "text/plain",
        ".png": "image/png",
        ".svg": "image/svg+xml",
        ".html": "text/html",
    }
    mime = mime_map.get(ext, "application/octet-stream")

    if mime.startswith("text") or ext in (".json", ".csv", ".md"):
        content = svc.read_file(run_id, filename)
        if content is None:
            return jsonify({"error": "File not found"}), 404
        return Response(content, mimetype=mime)
    else:
        data = svc.read_binary(run_id, filename)
        if data is None:
            return jsonify({"error": "File not found"}), 404
        return Response(data, mimetype=mime)


@bp.route("/api/<run_id>", methods=["DELETE"])
def delete_artifact(run_id: str):
    svc = current_app.extensions.get("artifact_service")
    if svc is None:
        return jsonify({"error": "Artifact service not available"}), 503
    ok = svc.delete(run_id)
    return jsonify({"deleted": ok})
