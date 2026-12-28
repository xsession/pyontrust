"""Profile loading, instrument factory, and test building.

Handles JSON profile parsing, instrument instantiation via the plugin
registry, recorder building, and test step composition.
"""

from __future__ import annotations

import json
import math
import os
import pathlib
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Optional

from pyontrust.core import simulation_guard
from pyontrust.core.limits import TestSpec
from pyontrust.core.models import PowerSample, PowerTest, TestContext, TestStep
from pyontrust.core.runner import PowerTestRunner
from pyontrust.instruments import create_instrument
from pyontrust.instruments.simulated import SimulatedPowerMeter
from pyontrust.recorders import create_recorder


@dataclass(frozen=True)
class Profile:
    """Loaded test profile wrapping raw JSON config."""

    raw: dict[str, Any]
    path: Optional[pathlib.Path] = None

    @property
    def name(self) -> str:
        return str(self.raw.get("name", "unnamed_profile"))


def load_profile(path: str | os.PathLike[str]) -> Profile:
    """Load a profile from a JSON file."""
    p = pathlib.Path(path)
    raw = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{p}: a profile is a JSON object")
    return Profile(raw=raw, path=p)


def run_profile(
    profile: Profile | str | os.PathLike[str],
    repo_root: Optional[str | os.PathLike[str]] = None,
    *,
    artifacts_root: Optional[str | os.PathLike[str]] = None,
    lab_bench_path: Optional[str | os.PathLike[str]] = None,
    limits: Optional[TestSpec] = None,
    stop: Optional[threading.Event] = None,
    bench_overrides: Optional[dict[str, Any]] = None,
    meta: Optional[dict[str, Any]] = None,
    telemetry: Optional[Callable[[str, dict[str, Any]], None]] = None,
) -> pathlib.Path:
    """Execute a test profile (or the file of one) and return the artifacts directory.

    ``artifacts_root`` wins over the profile's own, which wins over ``<repo_root>/artifacts``. With ``limits``, given
    here or named in the profile, the run gets a ``verdict.json``.
    """
    if not isinstance(profile, Profile):
        profile = load_profile(profile)
    raw = profile.raw
    root = artifacts_root or raw.get("artifacts_root") or pathlib.Path(repo_root or ".") / "artifacts"

    # Everything that can be wrong in the files is found before an instrument is touched.
    test = _build_test(raw)
    limits = limits or _load_limits(profile)
    if limits is not None:
        unknown = set(limits.step_limits) - {step.name for step in test.steps}
        if unknown:
            raise ValueError(f"The limits name steps the profile does not have: {', '.join(sorted(unknown))}")

    configs: dict[str, Any] = {}
    calibration: dict[str, Any] = {}
    if lab_bench_path is not None:
        from pyontrust.core.lab_bench import LabBench

        for name, cfg in LabBench.load(lab_bench_path).enabled_instruments().items():
            configs[name] = cfg.params | {"type": cfg.type}
            calibration[name] = cfg.calibration
    for extra in (raw.get("instruments") or {}, bench_overrides or {}):    # these override the bench
        configs.update(extra)
        for name in extra:
            calibration.pop(name, None)

    instruments = _build_instruments(configs)
    for name, cal in calibration.items():
        if hasattr(instruments[name], "capture") and cal.corrects():
            instruments[name] = CalibratedMeter(instruments[name], cal)
    recorders = _build_recorders(raw.get("recorders") or [])

    runner = PowerTestRunner(artifacts_root=root, stop=stop, telemetry=telemetry)
    artifacts = runner.run(test=test, instruments=instruments, recorders=recorders,
                           meta={**(raw.get("meta") or {}), **(meta or {})} or None, limits=limits)
    return artifacts.root_dir


class CalibratedMeter:
    """A power meter read through the calibration of the bench: ``(value - offset) * gain`` for the current."""

    def __init__(self, meter: Any, calibration: Any) -> None:
        self._meter, self._calibration = meter, calibration

    def __getattr__(self, name: str) -> Any:
        return getattr(self._meter, name)

    def capture(self, duration_s: float) -> Iterator[PowerSample]:
        cal = self._calibration
        for s in self._meter.capture(duration_s=duration_s):
            yield PowerSample(s.t_s, (s.current_a - cal.current_offset_a) * cal.gain_correction, s.voltage_v - cal.voltage_offset_v)


def _load_limits(profile: Profile) -> Optional[TestSpec]:
    """The profile's ``limits``: the limits themselves, or the name of their file, relative to the profile."""
    given = profile.raw.get("limits")
    if given is None:
        return None
    if isinstance(given, str):
        path = pathlib.Path(given)
        if profile.path is not None and not path.is_absolute():
            path = profile.path.parent / path
        given = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(given, dict):
        raise ValueError("limits: expected an object, or the name of a file")
    return TestSpec.from_dict(given)


def flat_params(cfg: dict[str, Any]) -> dict[str, Any]:
    """The parameters of an instrument or a recorder, written beside its type or below ``params``."""
    nested = cfg.get("params") or {}
    if not isinstance(nested, dict):
        raise ValueError(f"params: expected an object, not {nested!r}")
    return {**nested, **{k: v for k, v in cfg.items() if k not in ("type", "params")}}


def flag(cfg: dict[str, Any], name: str, default: bool) -> bool:
    """A yes or no. The text "false" is not one: taken for true it would switch an output on."""
    value = cfg.get(name, default)
    if not isinstance(value, bool):
        raise ValueError(f"{name}: expected true or false, not {value!r}")
    return value


def _build_instruments(cfg: dict[str, Any]) -> dict[str, Any]:
    """Build instrument instances from config dict using the plugin registry."""
    instruments: dict[str, Any] = {}

    for name, inst_cfg in cfg.items():
        if not isinstance(inst_cfg, dict) or not inst_cfg.get("type"):
            raise ValueError(f"Instrument {name!r} needs a 'type': it has no 'type', name the driver (ppk2, ad3_dwf, simulated, ...)")
        instruments[name] = create_instrument(str(inst_cfg["type"]), flat_params(inst_cfg))

    # Without any instrument the run is a simulation, and its results say so. A station set to real hardware only
    # (PYONTRUST_ALLOW_SIMULATION=0) gets no meter instead.
    if not cfg and simulation_guard.allowed():
        instruments["power_meter"] = SimulatedPowerMeter()

    return instruments


def _build_recorders(items: list[dict[str, Any]]) -> list[Any]:
    """Build recorder instances from config list using the plugin registry."""
    return [create_recorder(str(it.get("type", "process")), flat_params(it)) for it in items]


def _timed_steps(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """The ``steps`` of a profile. The older flat ``actions`` list becomes steps: each ``run`` with a duration is one, and
    the actions before it happen as it starts."""
    if raw.get("steps") or not raw.get("actions"):
        return raw.get("steps") or []
    steps: list[dict[str, Any]] = []
    before: list[dict[str, Any]] = []
    for item in raw["actions"]:
        if item.get("type") == "run" and "command" not in item:
            steps.append({"name": item.get("name", f"step_{len(steps) + 1}"), "duration_s": item["duration_s"], "actions": before})
            before = []
        else:
            before.append(item)
    if before and steps:
        steps.append({"name": "end", "duration_s": 0, "actions": before})
    return steps


def _build_test(raw: dict[str, Any]) -> PowerTest:
    name = str(raw.get("name", "profile_test"))
    desc = str(raw.get("description", ""))
    steps_cfg = _timed_steps(raw)

    steps: list[TestStep] = []
    for step_cfg in steps_cfg:
        step_name = str(step_cfg.get("name", "step"))
        if any(step.name == step_name for step in steps):
            raise ValueError(f"Two steps are called {step_name!r}: their results could not be told apart")
        duration_s = float(step_cfg.get("duration_s", 1.0))
        if not math.isfinite(duration_s) or duration_s < 0:
            raise ValueError(f"Step {step_name!r}: duration_s is {duration_s}")
        actions_cfg = step_cfg.get("actions") or []

        action = _compose_actions(step_name, actions_cfg)
        steps.append(TestStep(name=step_name, duration_s=duration_s, action=action))

    if not any(step.duration_s > 0 for step in steps):
        raise ValueError(f"Profile {name!r} has no step with a duration, so it would measure nothing")
    return PowerTest(name=name, description=desc, steps=steps)


def _compose_actions(step_name: str, actions_cfg: list[dict[str, Any]]) -> Callable[[TestContext], None]:
    actions = [_make_action(step_name, a) for a in actions_cfg]

    def _run(ctx: TestContext) -> None:
        for fn in actions:
            fn(ctx)

    return _run


def _make_action(step_name: str, cfg: dict[str, Any]) -> Callable[[TestContext], None]:
    a_type = cfg.get("type")
    if a_type == "mark":
        label = str(cfg.get("label", step_name))

        def _mark(ctx: TestContext) -> None:
            ctx.mark(label, step=step_name)

        return _mark

    if a_type == "set_power_mode":
        mode = str(cfg["mode"])

        def _set(ctx: TestContext) -> None:
            meter = ctx.instruments.get("power_meter")
            if meter is None or not hasattr(meter, "set_mode"):
                raise RuntimeError("power_meter does not support set_mode")
            meter.set_mode(mode)
            ctx.mark("power_mode", mode=mode, step=step_name)

        return _set

    if a_type == "flash":
        firmware = str(cfg["firmware"])
        erase, reset = flag(cfg, "erase", True), flag(cfg, "reset", True)
        target = str(cfg.get("instrument", "jlink"))

        def _flash(ctx: TestContext) -> None:
            jlink = ctx.instruments.get(target)
            if jlink is None or not hasattr(jlink, "flash"):
                raise RuntimeError(f"Instrument '{target}' does not support flash()")
            jlink.flash(firmware, erase=erase, reset=reset)
            ctx.mark("flash", firmware=firmware, step=step_name)

        return _flash

    if a_type == "reset_target":
        target = str(cfg.get("instrument", "jlink"))
        halt = flag(cfg, "halt", False)

        def _reset(ctx: TestContext) -> None:
            jlink = ctx.instruments.get(target)
            if jlink is None or not hasattr(jlink, "reset"):
                raise RuntimeError(f"Instrument '{target}' does not support reset()")
            jlink.reset(halt=halt)
            ctx.mark("reset_target", step=step_name)

        return _reset

    if a_type == "set_voltage":
        target = str(cfg.get("instrument", "psu"))
        voltage_v = float(cfg["voltage_v"])

        def _set_voltage(ctx: TestContext) -> None:
            psu = ctx.instruments.get(target)
            if psu is None or not hasattr(psu, "set_voltage"):
                raise RuntimeError(f"Instrument '{target}' does not support set_voltage()")
            psu.set_voltage(voltage_v)
            ctx.mark("set_voltage", voltage_v=voltage_v, step=step_name)

        return _set_voltage

    if a_type == "enable_output":
        target = str(cfg.get("instrument", "psu"))
        on = flag(cfg, "on", True)

        def _enable_output(ctx: TestContext) -> None:
            psu = ctx.instruments.get(target)
            if psu is None or not hasattr(psu, "enable_output"):
                raise RuntimeError(f"Instrument '{target}' does not support enable_output()")
            psu.enable_output(on)
            ctx.mark("enable_output", on=on, step=step_name)

        return _enable_output

    if a_type == "snapshot":
        target = str(cfg.get("instrument", "webcam"))
        filename = str(cfg.get("filename", f"snapshot_{step_name}.jpg"))

        def _snapshot(ctx: TestContext) -> None:
            cam = ctx.instruments.get(target)
            if cam is None or not hasattr(cam, "snapshot"):
                raise RuntimeError(f"Instrument '{target}' does not support snapshot()")
            out = ctx.artifacts.recorders_dir / filename
            if cam.snapshot(out) is False:
                raise RuntimeError(f"No snapshot was taken by '{target}'")
            ctx.mark("snapshot", path=str(out), step=step_name)

        return _snapshot

    if a_type == "rf_sweep":
        target = str(cfg.get("instrument", "hackrf"))

        def _sweep(ctx: TestContext) -> None:
            rf = ctx.instruments.get(target)
            if rf is None or not hasattr(rf, "sweep"):
                raise RuntimeError(f"Instrument '{target}' does not support sweep()")
            out = ctx.artifacts.recorders_dir / f"sweep_{step_name}.csv"
            done = rf.sweep(
                out,
                freq_start_mhz=int(cfg.get("freq_start_mhz", 700)),
                freq_stop_mhz=int(cfg.get("freq_stop_mhz", 6000)),
            )
            if done is False:
                raise RuntimeError(f"'{target}' made no sweep")
            ctx.mark("rf_sweep", path=str(out), step=step_name)

        return _sweep

    if a_type == "sleep":
        delay_s = float(cfg.get("seconds", 1.0))

        def _sleep(ctx: TestContext) -> None:
            time.sleep(delay_s)
            ctx.mark("sleep", seconds=delay_s, step=step_name)

        return _sleep

    if a_type == "run":
        command = list(cfg["command"])
        timeout_s = cfg.get("timeout_s")

        def _run_cmd(ctx: TestContext) -> None:
            out_dir = ctx.artifacts.recorders_dir / "actions"
            out_dir.mkdir(parents=True, exist_ok=True)
            log_path = out_dir / f"{step_name}_{int(time.time())}.log"
            with log_path.open("w", encoding="utf-8", newline="") as f:
                proc = subprocess.run(
                    command,
                    stdout=f,
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=timeout_s,
                )
            if proc.returncode != 0:
                raise RuntimeError(f"Action command failed rc={proc.returncode}. See {log_path}")
            ctx.mark("action_run", step=step_name, log=str(log_path))

        return _run_cmd

    if a_type == "inspect":
        target = str(cfg.get("instrument", "aoi_camera"))
        board_id_tpl = str(cfg.get("board_id", f"board_{step_name}"))

        def _inspect(ctx: TestContext) -> None:
            cam = ctx.instruments.get(target)
            if cam is None or not hasattr(cam, "grab_frame"):
                raise RuntimeError(f"Instrument '{target}' does not support grab_frame()")
            frame = cam.grab_frame()
            out_dir = ctx.artifacts.recorders_dir / "aoi"
            out_dir.mkdir(parents=True, exist_ok=True)
            # Try full AOI pipeline; fall back to saving raw frame
            try:
                from pyontrust.analysis.aoi.inspector import AOIInspector
                from pyontrust.analysis.aoi.processing import ImagePreprocessor
                inspector = AOIInspector(
                    grabber=cam,
                    preprocessor=ImagePreprocessor(denoise_strength=3),
                    aligner=None,
                    detector=None,
                    db_path=out_dir / "aoi_results.db",
                    image_archive=out_dir,
                )
                inspector._init_database()
                result = inspector.inspect_frame(frame, board_id_tpl)
                ctx.mark("aoi_inspect", board_id=board_id_tpl,
                         verdict=result.verdict.value,
                         defects=result.total_defect_count, step=step_name)
            except ImportError:
                # Minimal: just save the frame
                try:
                    import cv2
                    cv2.imwrite(str(out_dir / f"{board_id_tpl}.png"), frame)
                except ImportError:
                    import numpy as np
                    np.save(str(out_dir / f"{board_id_tpl}.npy"), frame)
                ctx.mark("aoi_snapshot", board_id=board_id_tpl, step=step_name)

        return _inspect

    if a_type == "thermal_capture":
        target = str(cfg.get("instrument", "seek_thermal"))
        zone_cfgs = cfg.get("zones", [])

        def _thermal_capture(ctx: TestContext) -> None:
            cam = ctx.instruments.get(target)
            if cam is None or not hasattr(cam, "grab_temperature_frame"):
                raise RuntimeError(
                    f"Instrument '{target}' does not support grab_temperature_frame()"
                )
            out_dir = ctx.artifacts.recorders_dir / "thermal"
            out_dir.mkdir(parents=True, exist_ok=True)

            temp_frame = cam.grab_temperature_frame()
            try:
                from pyontrust.analysis.thermal.analyzer import ThermalAnalyzer
                from pyontrust.analysis.thermal.models import ThermalZone

                zones = [
                    ThermalZone(
                        name=str(zc.get("name", f"zone_{i}")),
                        x=int(zc.get("x", 0)),
                        y=int(zc.get("y", 0)),
                        width=int(zc.get("width", 30)),
                        height=int(zc.get("height", 30)),
                        warn_temp_c=float(zc.get("warn_temp_c", 60.0)),
                        max_temp_c=float(zc.get("max_temp_c", 85.0)),
                    )
                    for i, zc in enumerate(zone_cfgs)
                ]

                analyzer = ThermalAnalyzer(zones=zones)
                snap = analyzer.analyse_frame(temp_frame, frame_index=0)

                # Save colourised image
                try:
                    import cv2
                    colour = analyzer.colorise_frame(temp_frame)
                    cv2.imwrite(
                        str(out_dir / f"thermal_{step_name}.png"), colour,
                    )
                except ImportError:
                    import numpy as np
                    np.save(str(out_dir / f"thermal_{step_name}.npy"), temp_frame)

                ctx.mark(
                    "thermal_capture",
                    step=step_name,
                    verdict=snap.verdict.value,
                    global_max_c=round(snap.global_max_c, 2),
                    global_mean_c=round(snap.global_mean_c, 2),
                )
            except ImportError:
                # Minimal: save raw frame
                import numpy as np
                np.save(str(out_dir / f"thermal_{step_name}.npy"), temp_frame)
                ctx.mark("thermal_raw", step=step_name)

        return _thermal_capture

    if a_type is None:
        return lambda ctx: None

    raise ValueError(f"Unknown action type: {a_type}")
