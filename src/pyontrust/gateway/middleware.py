"""Cross-cutting middleware — who may call the gateway, error handlers, request logging.

The gateway can run shell commands (FlowLab, profiles), switch supplies and delete results, and it has no login. So only
its own pages may call it: a page of another site that is open in the same browser is refused, also when it reaches the
gateway under a name of its own (DNS rebinding).

``PYONTRUST_CORS_ORIGINS``   further origins that may call the API (space separated, e.g. ``http://localhost:3000``)
``PYONTRUST_EMBED_ORIGINS``  origins that may show the gateway in a frame (embeddyn Lab sets it to its own address)
``PYONTRUST_ALLOWED_HOSTS``  further host names the gateway answers to when it listens on this computer only
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any
from urllib.parse import urlsplit

from flask import Flask, Response, jsonify, request

logger = logging.getLogger("pyontrust.gateway.middleware")

LOOPBACK = {"localhost", "127.0.0.1", "::1"}


# The name a package is installed under, where it is not the name it is imported under
INSTALL_NAMES = {"cv2": "opencv-python-headless", "serial": "pyserial", "can": "python-can", "usb": "pyusb",
                 "PIL": "pillow", "yaml": "pyyaml", "sklearn": "scikit-learn", "skimage": "scikit-image",
                 "flask_sock": "flask-sock", "pylink": "pylink-square"}

def _listed(app: Flask, name: str) -> set[str]:
    """The entries of a setting: from the app's config, else the environment."""
    value = app.config.get(name)
    if value is None:
        value = os.environ.get(f"PYONTRUST_{name}", "")
    return {item.rstrip("/") for item in (value.split() if isinstance(value, str) else value)}


def _foreign(app: Flask) -> str:
    """Why this request is refused, or an empty text."""
    if app.config.get("LOCAL_ONLY"):
        host = (urlsplit(f"//{request.host}").hostname or "").lower()
        if host not in LOOPBACK | _listed(app, "ALLOWED_HOSTS"):
            return f"unknown host {host!r}"
    origin = request.headers.get("Origin")
    if origin:
        if urlsplit(origin).netloc != request.host and origin.rstrip("/") not in _listed(app, "CORS_ORIGINS"):
            return f"origin {origin!r} may not call the gateway"
    elif request.headers.get("Sec-Fetch-Site") == "cross-site" and request.headers.get("Sec-Fetch-Mode") != "navigate":
        return "another site may not call the gateway"
    return ""


def register_middleware(app: Flask) -> None:
    """Attach all middleware hooks to *app*."""

    # ── Who may call ────────────────────────────────────────────────
    @app.before_request
    def _guard() -> tuple | Response | None:
        reason = _foreign(app)
        if reason:
            logger.warning("Refused %s %s: %s", request.method, request.path, reason)
            return jsonify({"error": f"Refused: {reason}"}), 403
        return Response("", status=204) if request.method == "OPTIONS" else None

    @app.after_request
    def _headers(response: Response) -> Response:
        origin = request.headers.get("Origin", "")
        if origin and origin.rstrip("/") in _listed(app, "CORS_ORIGINS"):
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
            response.headers["Access-Control-Max-Age"] = "3600"
            response.headers.add("Vary", "Origin")
        frames = " ".join(["'self'", *sorted(_listed(app, "EMBED_ORIGINS"))])
        response.headers.setdefault("Content-Security-Policy", f"frame-ancestors {frames}")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response

    # ── Request timing ──────────────────────────────────────────────
    @app.before_request
    def _start_timer() -> None:
        request._start_time = time.perf_counter()  # type: ignore[attr-defined]

    @app.after_request
    def _log_request(response: Response) -> Response:
        elapsed = time.perf_counter() - getattr(request, "_start_time", time.perf_counter())
        if elapsed > 1.0 or response.status_code >= 400:
            logger.info(
                "%s %s → %s (%.3fs)",
                request.method,
                request.path,
                response.status,
                elapsed,
            )
        return response

    # ── Error handlers ──────────────────────────────────────────────
    @app.errorhandler(404)
    def _not_found(e: Any) -> tuple:
        return jsonify({"error": "Not found", "path": request.path}), 404

    @app.errorhandler(ModuleNotFoundError)
    def _not_installed(e: ModuleNotFoundError) -> tuple:
        """A tool that needs an optional package says which one, and how to get it: not "Internal server error"."""
        package = (e.name or "").split(".")[0]
        if not package or package == "pyontrust":
            logger.exception("Internal server error on %s %s", request.method, request.path)
            return jsonify({"error": "Internal server error"}), 500
        install = INSTALL_NAMES.get(package, package)
        logger.warning("%s %s needs the Python package %s", request.method, request.path, package)
        return jsonify({"error": f"This needs the Python package '{package}', which is not installed. "
                                 f"Install it into the Python that runs the gateway: pip install {install}",
                        "missing_package": package, "install": f"pip install {install}"}), 503

    @app.errorhandler(500)
    def _internal_error(e: Any) -> tuple:
        original = getattr(e, "original_exception", None)
        # A tool that says itself what it lacks ("OpenCV (cv2) is required … Install with: pip install …") is passed
        # on. Only that: an ImportError of our own code (a wrong name, a circular import) is a fault and stays one,
        # with its traceback in the log.
        outside = isinstance(original, ImportError) and (getattr(original, "name", "") or "").split(".")[0] not in ("", "pyontrust")
        says_so = isinstance(original, (RuntimeError, ImportError)) and "pip install" in str(original) and "required" in str(original).lower()
        if outside or says_so:
            logger.warning("%s %s: %s", request.method, request.path, original)
            return jsonify({"error": str(original), "missing_package": True}), 503
        logger.exception("Internal server error on %s %s", request.method, request.path)
        return jsonify({"error": "Internal server error"}), 500
