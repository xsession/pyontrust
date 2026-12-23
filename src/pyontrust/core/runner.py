"""Test execution engine — PowerTestRunner.

Orchestrates instrument open/close, recorder start/stop, parallel
power capture + step actions, and artifact writing.
"""

from __future__ import annotations

import json
import logging
import math
import os
import pathlib
import threading
import time
from typing import Any, Callable, Optional

from pyontrust.core.limits import TestSpec, TestVerdict, Verdict, evaluate
from pyontrust.core.models import (
    PowerSample,
    PowerSummary,
    PowerTest,
    PowerTrace,
    TestArtifacts,
    TestContext,
    join_summaries,
)
from pyontrust.core.reporting import write_power_trace_csv, write_report_md, write_summary_json
from pyontrust.core.utils import utc_timestamp_id
from pyontrust.hal.recorder import Recorder


logger = logging.getLogger("pyontrust.runner")


def _json(value: Any) -> str:
    """JSON as every reader takes it: a value that is not a number is null."""
    def clean(item: Any) -> Any:
        if isinstance(item, dict):
            return {str(k): clean(v) for k, v in item.items()}
        if isinstance(item, (list, tuple)):
            return [clean(v) for v in item]
        return None if isinstance(item, float) and not math.isfinite(item) else item
    return json.dumps(clean(value), indent=2, default=str)


def is_simulated(instrument: Any) -> bool:
    """Whether this instrument makes its values up. Results carry it, so that nobody takes them for a measurement."""
    return bool(getattr(instrument, "simulated", False)) or getattr(instrument, "mode", None) == "simulated"


ACTION_GRACE_S = 30.0                                       # how long an action may go on after its step was measured


class RunStopped(Exception):
    """The user stopped the run; what was measured until then is kept."""


class PowerTestRunner:
    """Executes a PowerTest against real or simulated instruments."""

    def __init__(
        self,
        artifacts_root: str | os.PathLike[str] = "artifacts",
        stop: threading.Event | None = None,
        telemetry: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self._artifacts_root = pathlib.Path(artifacts_root)
        self._stop = stop
        self._telemetry = telemetry                           # told of the run as it goes: "run", "step", "power"
        self._traces: list[tuple[str, PowerTrace]] = []

    def run(
        self,
        test: PowerTest,
        instruments: dict[str, Any],
        recorders: Optional[list[Recorder]] = None,
        meta: Optional[dict[str, Any]] = None,
        post_run: Optional[Callable[[TestContext], None]] = None,
        limits: Optional[TestSpec] = None,
    ) -> TestArtifacts:
        if not test.steps:
            raise ValueError(f"Test {test.name!r} has no steps, so it would measure nothing")
        self._artifacts_root.mkdir(parents=True, exist_ok=True)
        run_id = utc_timestamp_id()
        safe_test_name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in test.name)
        for number in range(1, 1000):                          # two runs within one second
            root_dir = self._artifacts_root / f"{safe_test_name}_{run_id}{f'_{number}' if number > 1 else ''}"
            try:
                root_dir.mkdir(parents=True, exist_ok=False)
                break
            except FileExistsError:
                continue

        artifacts = TestArtifacts(
            root_dir=root_dir,
            meta_path=root_dir / "meta.json",
            markers_json_path=root_dir / "markers.json",
            recorders_dir=root_dir / "recorders",
            trace_csv_path=root_dir / "power_trace.csv",
            summary_json_path=root_dir / "summary.json",
            report_md_path=root_dir / "report.md",
        )
        artifacts.recorders_dir.mkdir(parents=True, exist_ok=True)

        missing = test.required_instruments() - set(instruments.keys())
        if missing:
            raise KeyError(f"Missing required instruments: {sorted(missing)}")

        ctx = TestContext(
            artifacts=artifacts,
            instruments=instruments,
            start_time_s=time.perf_counter(),
            markers=[],
            recorder_outputs={},
        )

        # Open instruments if they support it.
        opened: list[tuple[str, Any]] = []
        started_recorders: list[Recorder] = []
        trace: PowerTrace | None = None
        summary: PowerSummary | None = None
        run_error: str | None = None
        post_run_error: str | None = None
        close_errors: dict[str, str] = {}
        verdict: TestVerdict | None = None
        simulated = sorted(name for name, inst in instruments.items() if is_simulated(inst))
        self._traces = []

        test_meta: dict[str, Any] = {
            "name": test.name,
            "description": test.description,
            "power_meter_key": test.power_meter_key,
            "steps": [{"name": s.name, "duration_s": s.duration_s} for s in test.steps],
        }

        try:
            for name, inst in instruments.items():
                if hasattr(inst, "open"):
                    opened.append((name, inst))                # before: one that fails halfway is closed as well
                    inst.open()

            for rec in recorders or []:
                started_recorders.append(rec)
                rec.start(ctx)
                ctx.mark("recorder_start", recorder=rec.name)

            self._run_steps_with_power_capture(test=test, ctx=ctx)
        except BaseException as exc:  # noqa: BLE001
            run_error = repr(exc)
            raise
        finally:
            # Stop recorders first so their outputs/exit codes land in meta.
            for rec in reversed(started_recorders):
                try:
                    rec.stop(ctx)
                    ctx.mark("recorder_stop", recorder=rec.name)
                except BaseException as exc:  # noqa: BLE001
                    ctx.recorder_outputs.setdefault(rec.name, {})
                    ctx.recorder_outputs[rec.name]["stop_error"] = repr(exc)

            if post_run is not None:
                try:
                    post_run(ctx)
                except BaseException as exc:  # noqa: BLE001
                    post_run_error = repr(exc)
                    ctx.mark("post_run_error", error=post_run_error)

            for name, inst in reversed(opened):
                if hasattr(inst, "close"):
                    try:
                        inst.close()
                    except BaseException as exc:  # noqa: BLE001 - the others must still be switched off
                        close_errors[name] = f"{exc!r}: it was not closed, an output may still be on"
                        logger.error("Closing %s failed: %r", name, exc)

            steps = {name: part.summary() for name, part in self._traces}
            if self._traces:
                trace = PowerTrace([s for _, part in self._traces for s in part.samples])
                summary = join_summaries(list(steps.values()))
            if limits is not None:
                measured = {name: vars(part) for name, part in steps.items() if part.samples}
                verdict = evaluate(limits, vars(summary) if summary and summary.samples else {}, measured)
                if run_error and verdict.overall is not Verdict.FAIL:
                    verdict.overall = Verdict.ERROR            # a test that did not end has not passed
                    verdict.summary = f"The test did not end: {run_error}\n{verdict.summary}"

            # Write best-effort artifacts even on failure.
            meta_out: dict[str, Any] = {
                "test": test_meta,
                "markers": ctx.markers,
                "recorders": ctx.recorder_outputs,
            }
            if run_error:
                meta_out["error"] = run_error
            if post_run_error:
                meta_out["post_run_error"] = post_run_error
            if close_errors:
                meta_out["close_errors"] = close_errors
            if simulated:
                meta_out["simulated"] = simulated
            if meta:
                meta_out["meta"] = meta

            if summary is not None:
                meta_out["summary"] = summary.__dict__
                meta_out["step_summaries"] = {name: vars(part) for name, part in steps.items()}
            if verdict is not None:
                meta_out["verdict"] = verdict.overall.value
                (root_dir / "verdict.json").write_text(_json(verdict.to_dict()), encoding="utf-8")

            artifacts.meta_path.write_text(_json(meta_out), encoding="utf-8")
            artifacts.markers_json_path.write_text(json.dumps(ctx.markers, indent=2), encoding="utf-8")

            if trace is not None and summary is not None:
                write_power_trace_csv(artifacts.trace_csv_path, trace)
                write_summary_json(artifacts.summary_json_path, summary)
                write_report_md(artifacts.report_md_path, test=test, summary=summary, artifacts=artifacts, verdict=verdict,
                                simulated=simulated)

        if close_errors:
            raise RuntimeError("; ".join(f"{name}: {text}" for name, text in close_errors.items()))
        return artifacts

    def _run_steps_with_power_capture(self, test: PowerTest, ctx: TestContext) -> list[tuple[str, PowerTrace]]:
        """Each step's own trace. The action runs in a thread while the meter is read."""
        meter = ctx.instruments[test.power_meter_key]
        traces: list[tuple[str, PowerTrace]] = []
        last = 0.0
        self._tell("run", test=test.name, steps=[step.name for step in test.steps])

        told: set[str] = set()                               # the steps whose end has been told
        step_name = ""
        try:
            for step in test.steps:
                self._check_stop()
                ctx.mark("step_start", step=step.name)
                step_name = step.name
                error: list[BaseException] = []

                def _action_wrapper(step: Any = step, error: list[BaseException] = error) -> None:
                    try:
                        step.action(ctx)
                    except BaseException as exc:  # noqa: BLE001
                        error.append(exc)

                # A daemon: an action that hangs must not keep the program from ending.
                thread = threading.Thread(target=_action_wrapper, name=f"step:{step.name}", daemon=True)
                begin = max(ctx.now_s(), last)
                self._tell("step", step=step.name, state="active", t_s=begin)
                thread.start()
                samples: list[PowerSample] = []
                capture = iter(meter.capture(duration_s=step.duration_s))
                try:
                    for sample in capture:
                        samples.append(sample)
                        self._tell("power", t_s=begin + sample.t_s - samples[0].t_s, current_a=sample.current_a,
                                   voltage_v=sample.voltage_v)
                        if error or (self._stop is not None and self._stop.is_set()):
                            break
                finally:
                    if hasattr(capture, "close"):
                        capture.close()
                until = time.monotonic() + step.duration_s + ACTION_GRACE_S
                while thread.is_alive() and time.monotonic() < until and not (self._stop is not None and self._stop.is_set()):
                    thread.join(timeout=0.1)

                if any(b.t_s < a.t_s for a, b in zip(samples, samples[1:])):
                    raise RuntimeError(f"Step {step.name!r}: the meter's time runs backwards")
                # Meters count from their own zero: put the samples on the clock of the markers.
                shift = begin - samples[0].t_s if samples else 0.0
                samples = [PowerSample(s.t_s + shift, s.current_a, s.voltage_v) for s in samples]
                last = samples[-1].t_s if samples else last
                traces.append((step.name, PowerTrace(samples)))
                self._traces = traces
                if error:
                    raise error[0]
                self._check_stop()
                if thread.is_alive():
                    raise TimeoutError(f"Step {step.name!r}: its action did not end within {step.duration_s + ACTION_GRACE_S:.0f} s")
                ctx.mark("step_end", step=step.name)
                self._tell("step", step=step.name, state="done", t_s=last)
                told.add(step.name)
        except BaseException as broke:
            # Stopped by the user, timed out, the meter failed, the action raised: whoever watches must not see the
            # step as still going for ever.
            if step_name and step_name not in told:
                self._tell("step", step=step_name, state="stopped" if isinstance(broke, RunStopped) else "fail", t_s=last,
                           error=str(broke))
            raise

        return traces

    def _tell(self, kind: str, **fields: Any) -> None:
        """Whoever watches the run hears of it; a watcher that fails does not end the measurement."""
        if self._telemetry is not None:
            try:
                self._telemetry(kind, fields)
            except Exception:  # noqa: BLE001
                pass

    def _check_stop(self) -> None:
        if self._stop is not None and self._stop.is_set():
            raise RunStopped("Stopped by the user")
