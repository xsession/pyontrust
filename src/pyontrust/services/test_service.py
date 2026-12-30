"""Test campaign management service.

Wraps :class:`~pyontrust.core.runner.PowerTestRunner` and the profile
system with a stateful campaign model that the gateway can query for
run/stop/status/history.
"""
from __future__ import annotations

import enum
import json
import logging
import pathlib
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from pyontrust.core.models import PowerTest, TestArtifacts
from pyontrust.core.runner import PowerTestRunner, RunStopped
from pyontrust.core.profiles import load_profile, run_profile

logger = logging.getLogger("pyontrust.services.test_service")

PROFILES_DIR = pathlib.Path("data/profiles")
DEFAULT_PROFILE = "default"


def resolve_profile_path(profile: Any = None) -> pathlib.Path:
    """The file of a profile: by its path, as written from ``data/`` or by its bare name; none is the default profile."""
    if profile is not None and not isinstance(profile, str):
        raise ValueError("name the profile's file")
    ref = (profile or "").strip() or DEFAULT_PROFILE
    for path in (pathlib.Path(ref), pathlib.Path("data") / ref, PROFILES_DIR / ref, PROFILES_DIR / f"{ref}.json",
                 PROFILES_DIR / pathlib.Path(ref).name):
        if path.is_file():
            return path
    raise FileNotFoundError(f"Profile not found: {ref}")


def list_profiles() -> list[dict[str, Any]]:
    """Profiles in ``data/profiles`` (default first)."""
    out: list[dict[str, Any]] = []
    if PROFILES_DIR.is_dir():
        for f in sorted(PROFILES_DIR.glob("*.json")):
            try:
                raw = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(raw, dict):
                continue
            named = raw.get("instruments")
            out.append({"instruments": [str(i.get("type", "")) for i in named.values() if isinstance(i, dict)] if isinstance(named, dict) else [],
                        "limits": bool(raw.get("limits")), "name": f.stem, "path": str(f), "title": raw.get("name", f.stem),
                        "description": raw.get("description", ""), "default": f.stem == DEFAULT_PROFILE,
                        "steps": len(raw.get("steps") or [a for a in raw.get("actions") or [] if a.get("type") == "run"])})
    out.sort(key=lambda d: (not d["default"], d["name"].startswith("_"), d["name"]))
    return out


class RunState(enum.Enum):
    IDLE = "idle"
    RUNNING = "running"
    STOPPING = "stopping"
    FINISHED = "finished"
    ERROR = "error"
    STOPPED = "stopped"


@dataclass
class RunRecord:
    """Immutable snapshot of a completed (or failed) test run."""

    run_id: str
    profile_name: str
    state: RunState
    started_at: float
    finished_at: float | None = None
    artifacts_dir: str | None = None
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


class TestService:
    """Manages test campaigns — start / stop / status / history.

    Thread-safe: runs execute on a background thread; the gateway can
    poll ``status()`` or ``history()`` concurrently.
    """

    def __init__(
        self,
        artifacts_root: str | pathlib.Path = "artifacts",
        max_history: int = 200,
    ) -> None:
        self._artifacts_root = pathlib.Path(artifacts_root)
        self._max_history = max_history

        self._lock = threading.Lock()
        self._state = RunState.IDLE
        self._current_thread: threading.Thread | None = None
        self._current_profile: str | None = None
        self._stop_requested = threading.Event()

        self._history: list[RunRecord] = []
        self._on_state_change: list[Callable[[RunState, dict[str, Any]], None]] = []
        self._steps: list[dict[str, Any]] = []               # of the run that goes, or of the last one
        self.on_telemetry: Callable[[str, dict[str, Any]], None] | None = None   # the gateway shows the run live

    # ── Public API ──────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        """Return current run status (thread-safe)."""
        with self._lock:
            return {
                "state": self._state.value,
                "profile": self._current_profile,
                "history_count": len(self._history),
                "last_error": self._history[-1].error if self._history else None,
                "steps": [dict(step) for step in self._steps],
                "current_step": next((i for i, step in enumerate(self._steps) if step["status"] == "active"), None),
            }

    def _telemetry(self, kind: str, fields: dict[str, Any]) -> None:
        """What the runner tells of a run: the steps are kept for status(), all of it is passed on."""
        with self._lock:
            if kind == "run":
                self._steps = [{"name": name, "status": ""} for name in fields.get("steps", [])]
            elif kind == "step":
                for step in self._steps:
                    if step["name"] == fields.get("step") and step["status"] in ("", "active"):
                        step["status"] = fields.get("state", "")
                        break
        if self.on_telemetry is not None:
            self.on_telemetry(kind, fields)

    def history(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return recent run history (newest first)."""
        with self._lock:
            records = list(reversed(self._history[-limit:]))
        return [
            {
                "run_id": r.run_id,
                "profile": r.profile_name,
                "state": r.state.value,
                "started_at": r.started_at,
                "finished_at": r.finished_at,
                "artifacts_dir": r.artifacts_dir,
                "error": r.error,
            }
            for r in records
        ]

    def start_profile(
        self,
        profile_path: str,
        *,
        bench_overrides: dict[str, Any] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        """Start a test profile on a background thread.

        Returns ``{"run_id": ..., "state": "running"}`` immediately.
        """
        for given, what in ((bench_overrides, "bench_overrides"), (meta, "meta")):
            if given is not None and not isinstance(given, dict):
                return {"error": f"{what} is an object", "state": "refused"}
        try:
            profile = load_profile(resolve_profile_path(profile_path))
        except FileNotFoundError as exc:
            return {"error": str(exc), "state": "not_found"}
        except (OSError, TypeError, ValueError) as exc:
            return {"error": f"The profile cannot be read: {exc}", "state": "refused"}
        profile_path = str(profile.path)
        with self._lock:
            if self._state in (RunState.RUNNING, RunState.STOPPING):
                return {"error": "A test is already running", "state": self._state.value}
            self._state = RunState.RUNNING
            self._stop_requested.clear()
            self._current_profile = profile_path
            self._steps = []

        run_id = f"{int(time.time())}_{pathlib.Path(profile_path).stem}"

        def _worker() -> None:
            record = RunRecord(
                run_id=run_id,
                profile_name=profile_path,
                state=RunState.RUNNING,
                started_at=time.time(),
                meta=meta or {},
            )
            try:
                result = run_profile(
                    profile, artifacts_root=self._artifacts_root, stop=self._stop_requested,
                    bench_overrides=bench_overrides, meta=meta, telemetry=self._telemetry,
                )
                record.artifacts_dir = str(result) if result else None
                record.state = RunState.FINISHED
            except RunStopped as exc:
                record.state, record.error = RunState.STOPPED, str(exc)
            except Exception as exc:
                logger.exception("Profile run failed: %s", exc)
                record.state = RunState.ERROR
                record.error = str(exc)
            finally:
                record.finished_at = time.time()
                with self._lock:
                    self._state = record.state
                    self._history.append(record)
                    if len(self._history) > self._max_history:
                        self._history = self._history[-self._max_history:]
                    self._current_profile = None
                self._fire_state_change(record.state, {"run_id": run_id, "error": record.error,
                                                       "artifacts_dir": record.artifacts_dir})

        t = threading.Thread(target=_worker, name=f"test-{run_id}", daemon=True)
        with self._lock:
            self._current_thread = t
        t.start()

        self._fire_state_change(RunState.RUNNING, {"run_id": run_id})
        return {"run_id": run_id, "state": RunState.RUNNING.value, "profile": profile_path}

    def start_test(
        self,
        test: PowerTest,
        instruments: dict[str, Any],
        *,
        recorders: list[Any] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        """Start a PowerTest directly (non-profile path)."""
        with self._lock:
            if self._state in (RunState.RUNNING, RunState.STOPPING):
                return {"error": "A test is already running", "state": self._state.value}
            self._state = RunState.RUNNING
            self._stop_requested.clear()
            self._current_profile = test.name

        run_id = f"{int(time.time())}_{test.name}"
        runner = PowerTestRunner(artifacts_root=self._artifacts_root, stop=self._stop_requested)

        def _worker() -> None:
            record = RunRecord(
                run_id=run_id,
                profile_name=test.name,
                state=RunState.RUNNING,
                started_at=time.time(),
                meta=meta or {},
            )
            try:
                artifacts = runner.run(
                    test, instruments,
                    recorders=recorders, meta=meta,
                )
                record.artifacts_dir = str(artifacts.root_dir)
                record.state = RunState.FINISHED
            except RunStopped as exc:
                record.state, record.error = RunState.STOPPED, str(exc)
            except Exception as exc:
                logger.exception("Test run failed: %s", exc)
                record.state = RunState.ERROR
                record.error = str(exc)
            finally:
                record.finished_at = time.time()
                with self._lock:
                    self._state = record.state
                    self._history.append(record)
                    self._current_profile = None
                self._fire_state_change(record.state, {"run_id": run_id, "error": record.error,
                                                       "artifacts_dir": record.artifacts_dir})

        t = threading.Thread(target=_worker, name=f"test-{run_id}", daemon=True)
        with self._lock:
            self._current_thread = t
        t.start()
        return {"run_id": run_id, "state": RunState.RUNNING.value}

    def request_stop(self) -> dict[str, str]:
        """Request that the current run stop gracefully."""
        with self._lock:
            if self._state != RunState.RUNNING:
                return {"state": self._state.value, "message": "Not running"}
            self._state = RunState.STOPPING
        self._stop_requested.set()
        return {"state": RunState.STOPPING.value, "message": "Stop requested"}

    def on_state_change(self, cb: Callable[[RunState, dict[str, Any]], None]) -> None:
        """Register a callback for state transitions."""
        self._on_state_change.append(cb)

    # ── Internals ───────────────────────────────────────────────────

    def _fire_state_change(self, state: RunState, info: dict[str, Any]) -> None:
        for cb in self._on_state_change:
            try:
                cb(state, info)
            except Exception:
                logger.debug("State change callback error", exc_info=True)
