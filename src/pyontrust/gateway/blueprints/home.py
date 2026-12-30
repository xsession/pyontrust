"""Home blueprint — where an engineer starts: is the station ready, what runs, what came out last, where to go.

- ``GET /home/``              the page
- ``GET /home/api/overview``  everything the page shows, in one answer

The page is the first one opened, so **nothing here touches an instrument**: the readiness is that of the last
self-test, which runs when its button is pressed.
"""
from __future__ import annotations

import pathlib
import re

from flask import Blueprint, Response, jsonify, send_from_directory

from pyontrust.gateway import context
from pyontrust.gateway import tools as registry

_WEB_DIR = pathlib.Path(__file__).resolve().parent.parent / "web" / "home"
bp = Blueprint("home", __name__, static_folder=str(_WEB_DIR), static_url_path="/static")

RECENT_RUNS = 8
_UNIT = re.compile(r"_(a|v|w|s|hz|j|c|dbm)$")                 # avg_current_a is said "avg current"


@bp.route("/")
def index() -> Response:
    return send_from_directory(str(_WEB_DIR), "index.html")


@bp.route("/api/overview")
def overview() -> Response:
    from pyontrust.gateway.blueprints.station import readiness_now, runs
    from pyontrust.services.test_service import list_profiles

    actor = context.actor()
    names = {t.id: t.nav_label for t in registry.TOOLS}
    recent = [{"id": r["id"], "tool": r["tool"], "tool_name": names.get(r["tool"], r["tool"]), "kind": r["kind"],
               "title": _title(r), "outcome": r["outcome"], "dut": r["dut"], "operator": r["operator"],
               "started_at": r["started_at"], "duration_s": r["duration_s"],
               "simulated": bool(r["summary"].get("simulated")), "note": _note(r["summary"]),
               "url": next((a for a in r["artifacts"] if a.startswith("/") and not a.startswith("//")), "")}
              for r in runs().list(limit=RECENT_RUNS)]
    return jsonify({
        "ok": True,
        "station": context.station_config(),
        "session": {"operator": actor["operator"], "dut": actor["dut"]},
        "readiness": readiness_now(),
        "profiles": [{k: p[k] for k in ("name", "path", "title", "description", "steps", "instruments", "limits")}
                     for p in list_profiles() if not p["name"].startswith("_")],
        "activity": [{"tool": tool, "name": names.get(tool, tool), "url": f"/{tool}/", **entry}
                     for tool, entry in registry.activity().items()],
        "runs": recent,
        "tasks": [{"group": title, "tools": [{"id": t.id, "url": t.url, "icon": t.icon, "task": t.task, "name": t.nav_label}
                                             for t in registry.TOOLS if t.group == key and t.task]}
                  for key, title in registry.GROUPS if any(t.group == key and t.task for t in registry.TOOLS)],
    })


def _title(run: dict) -> str:
    """What was run, as somebody would call it: the profile's name, or the kind of the run."""
    profile = run["summary"].get("profile")
    return pathlib.PurePath(profile.replace("\\", "/")).stem if isinstance(profile, str) and profile else run["kind"]


def _note(summary: dict) -> str:
    """Why a run is not a pass, in a few words."""
    if summary.get("error"):
        return str(summary["error"])[:160]
    failed = summary.get("failed")
    return ("outside its limit: " + ", ".join(_UNIT.sub("", str(f)).replace("_", " ") for f in failed))[:160] if isinstance(failed, list) and failed else ""
