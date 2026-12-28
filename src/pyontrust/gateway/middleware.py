"""Cross-cutting middleware — security policy, error handlers, audit trail, request logging.

Who may call the gateway, and who may show it in a frame, is decided in :mod:`pyontrust.gateway.security`; its settings
are PYONTRUST_CORS_ORIGINS, PYONTRUST_EMBED_ORIGINS, PYONTRUST_ALLOWED_HOSTS and PYONTRUST_TOKEN.
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from flask import Flask, Response, jsonify, request
from werkzeug.exceptions import HTTPException

logger = logging.getLogger("pyontrust.gateway.middleware")

# The name a package is installed under, where it is not the name it is imported under
INSTALL_NAMES = {"cv2": "opencv-python-headless", "serial": "pyserial", "can": "python-can", "usb": "pyusb",
                 "PIL": "pillow", "yaml": "pyyaml", "sklearn": "scikit-learn", "skimage": "scikit-image",
                 "flask_sock": "flask-sock", "pylink": "pylink-square"}

AUDITED_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# Read-only endpoints that happen to use POST (bodies are queries, not actions).
AUDIT_SKIP = {"/thermal/api/zone_readings", "/micro/api/release"}


def register_middleware(app: Flask) -> None:
    """Attach all middleware hooks to *app*."""

    # Security (cross-site blocking, CORS allowlist, station token, headers)
    # comes first: see pyontrust.gateway.security.
    from pyontrust.gateway.security import register_security

    register_security(app)

    # ── Request id + timing ─────────────────────────────────────────
    @app.before_request
    def _start_timer() -> None:
        request._start_time = time.perf_counter()  # type: ignore[attr-defined]
        incoming = request.headers.get("X-Request-ID", "")
        request.request_id = incoming[:64] if incoming.isalnum() else uuid.uuid4().hex[:12]  # type: ignore[attr-defined]

    @app.after_request
    def _log_request(response: Response) -> Response:
        elapsed = time.perf_counter() - getattr(request, "_start_time", time.perf_counter())
        response.headers["X-Request-ID"] = getattr(request, "request_id", "")
        if elapsed > 1.0 or response.status_code >= 400:
            logger.info("%s %s → %s (%.3fs) [%s]", request.method, request.path,
                        response.status, elapsed, getattr(request, "request_id", ""))
        _audit(response, elapsed)
        return response

    # ── Audit trail: every state-changing request ───────────────────
    def _audit(response: Response, elapsed: float) -> None:
        if request.method not in AUDITED_METHODS or request.path in AUDIT_SKIP:
            return
        try:
            from pyontrust.gateway import context
            from pyontrust.gateway.blueprints.station import audit_log
            from pyontrust.services.audit import redact

            body = request.get_json(silent=True) if request.is_json else None
            if body is None and request.form:
                body = {k: v for k, v in request.form.items()}
            if request.files:
                body = {**(body if isinstance(body, dict) else {}), "_files": [f.filename for f in request.files.values()]}
            audit_log().append({
                **context.actor(),
                "action": f"{request.method} {request.path}",
                "tool": request.path.strip("/").split("/")[0] or "shell",
                "status": response.status_code,
                "duration_ms": round(elapsed * 1000),
                "request_id": getattr(request, "request_id", ""),
                "body": redact(body) if body is not None else None,
            })
        except Exception:  # the audit trail must never break the action itself
            logger.exception("audit append failed for %s %s", request.method, request.path)

    # ── Error handlers: one envelope for every API error ────────────
    def _envelope(status: int, message: str, **more: Any) -> tuple:
        return jsonify({"ok": False, "error": message, "status": status,
                        "request_id": getattr(request, "request_id", ""), **more}), status

    @app.errorhandler(HTTPException)
    def _http_error(e: HTTPException) -> Any:
        if e.response is not None:                             # abort() with an answer of its own
            return e
        if not (request.path.startswith("/api") or "/api/" in request.path) and e.code != 404:
            return e
        message = "Not found" if e.code == 404 else (e.description or e.name)
        return _envelope(e.code or 500, message)

    @app.errorhandler(Exception)
    def _internal_error(e: Exception) -> Any:
        if isinstance(e, HTTPException):
            return _http_error(e)
        # A tool that needs an optional package says which one, and how to get it: not "Internal error". Only a package
        # from outside, or a tool that says itself what it lacks ("OpenCV (cv2) is required … Install with: pip install
        # …"): an ImportError of our own code (a wrong name, a circular import) is a fault and stays one.
        package = (getattr(e, "name", "") or "").split(".")[0] if isinstance(e, ImportError) else ""
        if isinstance(e, ModuleNotFoundError) and package not in ("", "pyontrust"):
            install = INSTALL_NAMES.get(package, package)
            logger.warning("%s %s needs the Python package %s", request.method, request.path, package)
            return _envelope(503, f"This needs the Python package '{package}', which is not installed. "
                                  f"Install it into the Python that runs the gateway: pip install {install}",
                             missing_package=package, install=f"pip install {install}")
        says_so = isinstance(e, (RuntimeError, ImportError)) and "pip install" in str(e) and "required" in str(e).lower()
        if package not in ("", "pyontrust") or says_so:
            logger.warning("%s %s: %s", request.method, request.path, e)
            return _envelope(503, str(e), missing_package=True)
        logger.exception("Unhandled error on %s %s [%s]", request.method, request.path,
                         getattr(request, "request_id", ""))
        return _envelope(500, f"Internal error ({type(e).__name__}) — quote request id "
                              f"{getattr(request, 'request_id', '')} when reporting")
