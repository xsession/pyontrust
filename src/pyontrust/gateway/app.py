"""Flask gateway — unified application factory.

Assembles every tool declared in :mod:`pyontrust.gateway.tools` (the single
source of truth for tools) under one Flask app with a shared app-shell.

Run standalone::

    python -m pyontrust.gateway.app          # default port 5200
    python -m pyontrust.gateway.app --port 8080
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import logging
import math
import os
import pathlib
from importlib.metadata import entry_points
from typing import Any

try:
    from flask import Blueprint, Flask, jsonify
except ModuleNotFoundError:                                 # the gateway's own package: nothing below works without it
    if __name__ != "__main__" or os.environ.get("PYONTRUST_AUTO_INSTALL", "1").lower() in ("0", "no", "false", "off"):
        raise
    from pyontrust import deps

    deps.ensure(say=lambda line: print(line, flush=True), force=True)       # python -m pyontrust.gateway.app: install, go on
    importlib.invalidate_caches()
    from flask import Blueprint, Flask, jsonify
from flask.json.provider import DefaultJSONProvider
from markupsafe import escape

from pyontrust.gateway import tools as tool_registry

logger = logging.getLogger("pyontrust.gateway")

_HERE = pathlib.Path(__file__).resolve().parent


# ── Safe JSON provider (NaN / Infinity → null) ─────────────────────────

class SafeJSONProvider(DefaultJSONProvider):
    """Replace NaN / Infinity with ``null`` so browsers can parse it."""

    def dumps(self, obj: Any, **kwargs: Any) -> str:
        kwargs.setdefault("allow_nan", False)
        kwargs.setdefault("default", self._default)
        try:
            return json.dumps(obj, **kwargs)
        except ValueError:
            return json.dumps(self._sanitise(obj), **kwargs)

    @staticmethod
    def _default(o: Any) -> Any:
        try:
            import numpy as np

            if isinstance(o, np.integer):
                return int(o)
            if isinstance(o, np.floating):
                v = float(o)
                return None if (math.isnan(v) or math.isinf(v)) else v
            if isinstance(o, np.ndarray):
                return [
                    None if (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) else x
                    for x in o.tolist()
                ]
        except ImportError:
            pass
        raise TypeError(f"Object of type {type(o)} is not JSON serializable")

    @classmethod
    def _sanitise(cls, obj: Any) -> Any:
        if isinstance(obj, dict):
            return {k: cls._sanitise(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [cls._sanitise(v) for v in obj]
        if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
            return None
        return obj


# ── Pages ───────────────────────────────────────────────────────────────

# module in pyontrust.gateway.blueprints, where it is served: the shell (/ and /static/shell/), then every tool of the registry
BLUEPRINTS: tuple[tuple[str, str | None], ...] = (
    ("shell", None), *((tool.module, f"/{tool.id}") for tool in tool_registry.TOOLS))


# The optional package a tool cannot work without, where its page itself loads without it
TOOL_PACKAGES = {"micro": "cv2", "scan3d": "cv2"}


def _missing_page(module: str, package: str) -> Blueprint:
    """Stands in for a page whose Python package is not installed; the others go on working."""
    bp = Blueprint(module, __name__)
    text = f"This page needs the Python package '{package}'"

    @bp.route("/", defaults={"path": ""}, methods=["GET", "POST", "DELETE"])
    @bp.route("/<path:path>", methods=["GET", "POST", "DELETE"])
    def missing(path: str) -> Any:
        if path:
            return jsonify({"error": text}), 503
        from pyontrust.gateway.middleware import INSTALL_NAMES
        return (f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Not installed</title>
<link rel="stylesheet" href="/static/shell/tokens.css"><link rel="stylesheet" href="/static/shell/components.css">
<link rel="stylesheet" href="/static/shell/ui-foundation.css">
<link rel="stylesheet" href="/static/shell/host-theme.css"><script src="/static/shell/host-theme.js"></script></head>
<body><main class="empty-state" style="margin:24px;min-height:220px">
<div><h1 style="margin:0 0 8px;font-size:15px;color:var(--fg)">{escape(text)}.</h1>
<p style="margin:0 0 10px">The other tools work without it. Install it into the Python that runs the gateway, then start the
gateway again:</p>
<code style="display:inline-block;padding:5px 10px;border:1px solid var(--border);background:var(--bg3);color:var(--fg);
user-select:all">pip install {escape(INSTALL_NAMES.get(package, package))}</code></div></main></body></html>"""), 503

    return bp


def _live_run(log: Any, rate_hz: float = 100.0) -> Any:
    """Puts a test run on the event channels as it goes, so the HIL Dashboard draws it: the power trace (thinned to
    ``rate_hz``, a meter may give many thousand samples a second) and a marker for every step."""
    from pyontrust.core.events import MarkerEvent, PowerEvent, TimestampedEvent

    last = [-1.0]

    def tell(kind: str, fields: dict[str, Any]) -> None:
        t_s = float(fields.get("t_s") or 0.0)
        if kind == "run":                                      # a new run: the last one's trace goes
            for name in ("power", "marker", "can", "rf"):
                channel = log.bus.get_channel(name)
                if channel is not None:
                    channel.clear()
            last[0] = -1.0
            log.publish("marker", MarkerEvent(t_s=0.0, wall_time=TimestampedEvent.now_wall(), source="runner",
                                              label="run_start", fields={"test": fields.get("test")}))
        elif kind == "power":
            if t_s - last[0] >= 1.0 / rate_hz:
                last[0] = t_s
                log.publish("power", PowerEvent(t_s=t_s, wall_time=TimestampedEvent.now_wall(), source="power_meter",
                                                current_a=float(fields.get("current_a") or 0.0),
                                                voltage_v=float(fields.get("voltage_v") or 0.0)))
        elif kind == "step":
            log.publish("marker", MarkerEvent(t_s=t_s, wall_time=TimestampedEvent.now_wall(), source="runner",
                                              label=f"step {fields.get('state')}",
                                              fields={k: v for k, v in fields.items() if k in ("step", "error")}))

    return tell


# ── Application factory ─────────────────────────────────────────────────

def create_app(
    *,
    artifacts_root: str = "artifacts",
    bench_path: str | None = None,
    extra_config: dict[str, Any] | None = None,
) -> Flask:
    """Create and configure the unified Flask application.

    Parameters
    ----------
    artifacts_root : str
        Path to the artifacts storage directory.
    bench_path : str | None
        Path to the default lab-bench JSON config.
    extra_config : dict | None
        Additional Flask config overrides.
    """
    app = Flask(
        __name__,
        static_folder=str(_HERE / "web" / "shell"),
        static_url_path="/static",
    )
    app.json_provider_class = SafeJSONProvider
    app.json = SafeJSONProvider(app)
    app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024  # 500 MB

    if extra_config:
        app.config.update(extra_config)

    # ── Initialise services and store on app ────────────────────────
    from pyontrust.services import (
        ArtifactService,
        BenchService,
        ConfigService,
        LogService,
        TestService,
    )

    app.extensions["test_service"] = TestService(artifacts_root=artifacts_root)
    app.extensions["log_service"] = LogService()
    app.extensions["artifact_service"] = ArtifactService(root=artifacts_root)
    app.extensions["bench_service"] = BenchService(bench_path=bench_path)
    # default bench (data/benches/default.json or PYONTRUST_BENCH) — only parsed, instruments open on Connect
    app.extensions["bench_service"].load()
    app.extensions["config_service"] = ConfigService(base_dir="data")

    # Ensure default event channels exist
    app.extensions["log_service"].ensure_channels()
    app.extensions["test_service"].on_telemetry = _live_run(app.extensions["log_service"])

    # ── Register built-in Blueprints (from the tool registry) ───────
    app.extensions["unavailable"] = {}
    for module, prefix in BLUEPRINTS:
        try:
            blueprint = importlib.import_module(f"pyontrust.gateway.blueprints.{module}").bp
        except ModuleNotFoundError as exc:
            if (exc.name or "").split(".")[0] == "pyontrust":
                raise                                          # a mistake of ours, not a package that is not installed
            logger.warning("%s is not available: it needs the Python package %s", prefix, exc.name)
            app.extensions["unavailable"][prefix.strip("/")] = exc.name
            blueprint = _missing_page(module, str(exc.name))
        app.register_blueprint(blueprint, url_prefix=prefix)

    # ── Auto-discover plugin Blueprints ─────────────────────────────
    try:
        eps = entry_points(group="pyontrust.blueprints")
        for ep in eps:
            try:
                plugin_bp = ep.load()
                app.register_blueprint(plugin_bp, url_prefix=f"/{ep.name}")
                logger.info("Registered plugin blueprint: /%s", ep.name)
            except Exception:
                logger.warning("Failed to load blueprint plugin %s", ep.name, exc_info=True)
    except Exception:
        pass

    # ── Register middleware ──────────────────────────────────────────
    from pyontrust.gateway.middleware import register_middleware
    register_middleware(app)

    # ── The guide layer on every page ─────────────────────────────
    # What each tab and setting is for, ranges, changed-from-default marks, the settings finder and the command
    # palette live in one script (web/shell/ui-guide.js). It is added here, so that no page has to name it and a new
    # page has it from the start. PYONTRUST_GUIDE=0 leaves the pages as they are.
    if os.environ.get("PYONTRUST_GUIDE", "1").strip().lower() not in {"0", "false", "no", "off"}:
        guide = (b'<link rel="stylesheet" href="/static/shell/ui-guide.css">'
                 b'<script defer src="/static/shell/ui-guide.js"></script>')

        from flask import request

        @app.after_request
        def _add_guide(response):  # type: ignore[no-untyped-def]
            if response.status_code != 200 or response.mimetype != "text/html" or request.path.startswith("/static/"):
                return response
            response.direct_passthrough = False
            body = response.get_data()
            at = body.find(b"</head>")
            if at < 0 or b"ui-guide.js" in body:
                return response
            response.set_data(body[:at] + guide + body[at:])
            response.headers.pop("ETag", None)            # the file's tag no longer names what is sent
            response.headers.pop("Last-Modified", None)
            return response

    # ── Health-check endpoint ───────────────────────────────────────
    @app.route("/api/health")
    def health():
        # A tool whose page loads but whose work needs a package that is not there is told apart as well
        lacking = {tool: package for tool, package in TOOL_PACKAGES.items()
                   if tool not in app.extensions["unavailable"] and importlib.util.find_spec(package) is None}
        return {"status": "ok", "version": _get_version(), "unavailable": {**lacking, **app.extensions["unavailable"]}}

    @app.route("/api/deps")
    def dependencies() -> dict[str, Any]:
        """Every package and program the tools need, with whether it is there (python -m pyontrust.deps)."""
        from pyontrust import deps

        return deps.report()

    @app.route("/api/tools")
    def tools_index():
        """The tool registry (navigation, titles, URLs) as JSON."""
        return {"default": tool_registry.DEFAULT_TOOL,
                "groups": [{"id": k, "title": t} for k, t in tool_registry.GROUPS],
                "tools": [t.to_dict() for t in tool_registry.TOOLS]}

    @app.route("/api/activity")
    def tools_activity():
        """Busy tools right now: ``{tool_id: {state, label}}`` (idle tools omitted)."""
        from pyontrust.gateway import context

        a = context.actor()
        return {"activity": tool_registry.activity(), "version": _get_version(),
                "session": {"operator": a["operator"], "dut": a["dut"], "station": a["station"]}}

    logger.info("Gateway app created — %d blueprints registered", len(app.blueprints))
    return app


def _get_version() -> str:
    try:
        from pyontrust import __version__
        return __version__
    except Exception:
        return "dev"


# ── CLI entry point ─────────────────────────────────────────────────────

def main() -> None:
    """CLI entry point: ``python -m pyontrust.gateway.app``."""
    import argparse

    from pyontrust.gateway.security import LOOPBACK

    parser = argparse.ArgumentParser(description="pyontrust gateway server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PYONTRUST_PORT", "5200")))
    parser.add_argument("--artifacts", default=os.environ.get("PYONTRUST_ARTIFACTS", "artifacts"))
    parser.add_argument("--bench", default=os.environ.get("PYONTRUST_BENCH"))
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--no-install", action="store_true",
                        help="do not install missing Python packages at start (also PYONTRUST_AUTO_INSTALL=0)")
    args = parser.parse_args()

    logging.basicConfig(
        level=os.environ.get("PYONTRUST_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    # Before the pages are loaded: a tool whose package is missing would be replaced by a "not installed" page.
    if not args.no_install and os.environ.get("PYONTRUST_AUTO_INSTALL", "1").lower() not in ("0", "no", "false", "off"):
        from pyontrust import deps

        deps.ensure(say=lambda line: print(line, flush=True))

    app = create_app(
        artifacts_root=args.artifacts,
        bench_path=args.bench,
        extra_config={"LOCAL_ONLY": args.host in LOOPBACK},
    )
    serve(app, host=args.host, port=args.port, debug=args.debug)


def serve(app: Flask, host: str = "127.0.0.1", port: int = 5200, debug: bool = False) -> None:
    """Run the gateway: waitress (production) unless ``debug``.

    Live MJPEG streams each hold a worker thread for their whole lifetime,
    so the pool is sized well above the number of concurrent viewers
    (``PYONTRUST_THREADS``, default 48).
    """
    import ipaddress

    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if not loopback:
        from pyontrust.gateway.security import load_token, token_path

        token = load_token()
        logger.warning("Gateway reachable from the network on %s:%s — remote clients need the "
                       "station token (%s). One-time login link: http://<this-pc>:%s/?token=%s",
                       host, port, "PYONTRUST_TOKEN" if os.environ.get("PYONTRUST_TOKEN") else token_path(),
                       port, token)

    if debug:
        logger.warning("Debug mode: Flask development server (not for production use)")
        app.run(host=host, port=port, debug=True, threaded=True)
        return
    try:
        from waitress import serve as waitress_serve
    except ImportError:
        logger.warning("waitress not installed — falling back to the Flask development server "
                       "(pip install 'pyontrust[gui]')")
        app.run(host=host, port=port, threaded=True)
        return
    threads = int(os.environ.get("PYONTRUST_THREADS", "48"))
    logger.info("pyontrust gateway on http://%s:%s (waitress, %d threads)", host, port, threads)
    waitress_serve(app, host=host, port=port, threads=threads, ident="pyontrust",
                   channel_timeout=300, connection_limit=200, clear_untrusted_proxy_headers=True)


if __name__ == "__main__":
    main()
