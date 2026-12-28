"""What a test run says must be what happened: power measured while the action runs, limits that can fail, no verdict for
what was not measured, everything switched off at the end, and simulated values marked as such."""
from __future__ import annotations

import json
import math
import pathlib
import sys
import threading
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]

from pyontrust.core import runner as runner_module  # noqa: E402
from pyontrust.core.lab_bench import LabBench  # noqa: E402
from pyontrust.core.limits import Limit, TestSpec, Verdict, evaluate  # noqa: E402
from pyontrust.core.models import PowerSample, PowerTest, PowerTrace, TestStep, join_summaries  # noqa: E402
from pyontrust.core.profiles import _build_test, load_profile, run_profile  # noqa: E402
from pyontrust.core.runner import PowerTestRunner, RunStopped  # noqa: E402
from pyontrust.instruments import create_instrument  # noqa: E402
from pyontrust.services.artifact_service import ArtifactService  # noqa: E402
from pyontrust.services.bench_service import BenchService  # noqa: E402
from pyontrust.services.test_service import TestService  # noqa: E402


class Meter:
    """1 A while ``busy`` is set, 0 A otherwise; its time starts at its own zero."""

    def __init__(self, rate=200.0, fail_open=False, fail_close=False):
        self.busy, self.rate, self.fail_open, self.fail_close, self.closed = threading.Event(), rate, fail_open, fail_close, False

    def open(self):
        self.t0 = time.perf_counter()
        if self.fail_open:
            raise OSError("no device")

    def close(self):
        self.closed = True
        if self.fail_close:
            raise OSError("cable pulled")

    def capture(self, duration_s):
        end = time.perf_counter() + duration_s
        while time.perf_counter() < end:
            yield PowerSample(time.perf_counter() - self.t0, float(self.busy.is_set()), 3.0)
            time.sleep(1 / self.rate)


def meta(folder):
    return json.loads((folder / "meta.json").read_text())


def one(tmp_path, meter, steps, **kw):
    return PowerTestRunner(tmp_path, stop=kw.pop("stop", None)).run(PowerTest("t", "", steps), {"power_meter": meter}, **kw).root_dir


def test_power_is_measured_while_the_action_runs(tmp_path):
    meter = Meter()

    def pulse(ctx):
        meter.busy.set()
        time.sleep(0.1)
        meter.busy.clear()

    out = meta(one(tmp_path, meter, [TestStep("pulse", 0.3, pulse), TestStep("rest", 0.1, lambda c: None)]))
    assert out["step_summaries"]["pulse"]["max_current_a"] == 1
    assert out["step_summaries"]["pulse"]["charge_c"] == pytest.approx(0.1, abs=0.04)
    assert out["step_summaries"]["rest"]["charge_c"] == 0
    assert out["summary"]["duration_s"] == pytest.approx(0.4, abs=0.05)


def test_steps_are_joined_without_the_pause_between_them():
    a = PowerTrace([PowerSample(0, 1, 2), PowerSample(1, 1, 2)]).summary()
    b = PowerTrace([PowerSample(101, 3, 4), PowerSample(104, 3, 4)]).summary()
    both = join_summaries([a, b])
    assert (both.duration_s, both.charge_c, both.avg_current_a, both.avg_voltage_v) == (4, 10, 2.5, 3.5)


@pytest.mark.parametrize("bad", [{}, {"steps": {"a": {}}}, {"overall": {"energy_j": {}}}, {"overall": {"energy_j": {"maks": 1}}},
                                 {"overall": {"energy_j": 1}}, {"overall": {"energy_j": {"max": float("nan")}}},
                                 {"overall": [{"metric": "energy_j", "op": "==", "value": 1}]}])
def test_limits_that_cannot_fail_are_refused(bad):
    with pytest.raises(ValueError):
        TestSpec.from_dict(bad)


def test_what_was_not_measured_has_not_passed():
    assert Limit(max=1).check(math.nan) is Verdict.ERROR
    spec = TestSpec.from_dict({"steps": {"a": {"avg_curent_a": {"max": 1}}}})
    assert evaluate(spec, {}, {"a": {"avg_current_a": 0.1}}).overall is Verdict.ERROR
    assert evaluate(spec, {}, {}).overall is Verdict.ERROR


def test_verdict_is_written(tmp_path):
    for limit, expected in ((2, "PASS"), (-1, "FAIL")):
        folder = one(tmp_path, Meter(), [TestStep("a", 0.05, lambda c: None)], limits=TestSpec.from_dict({"steps": {"a": {"max_current_a": {"max": limit}}}}))
        assert meta(folder)["verdict"] == json.loads((folder / "verdict.json").read_text())["verdict"] == expected
        assert f"Verdict: {expected}" in (folder / "report.md").read_text()


def test_a_run_that_breaks_off_is_no_pass_and_keeps_its_data(tmp_path):
    def broken(ctx):
        time.sleep(0.05)
        raise RuntimeError("no target")

    with pytest.raises(RuntimeError, match="no target"):
        one(tmp_path, Meter(), [TestStep("a", 5, broken)], limits=TestSpec.from_dict({"steps": {"a": {"max_current_a": {"max": 2}}}}))
    out = meta(next(tmp_path.iterdir()))
    assert out["verdict"] == "ERROR" and out["summary"]["samples"] > 0


def test_everything_is_closed_whatever_fails(tmp_path):
    first, half, last = Meter(), Meter(fail_open=True, fail_close=True), Meter()
    with pytest.raises(OSError, match="no device"):
        PowerTestRunner(tmp_path).run(PowerTest("t", "", [TestStep("a", 0.01, lambda c: None)]), {"power_meter": first, "psu": half, "x": last})
    assert first.closed and half.closed and not last.closed
    assert "still be on" in meta(next(tmp_path.iterdir()))["close_errors"]["psu"]


def test_an_action_that_hangs_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_module, "ACTION_GRACE_S", 0.1)
    release = threading.Event()
    with pytest.raises(TimeoutError):
        one(tmp_path, Meter(), [TestStep("a", 0.05, lambda c: release.wait(5))])
    release.set()


def test_stop_ends_the_run_and_two_runs_in_a_second_have_two_folders(tmp_path):
    stop = threading.Event()
    threading.Timer(0.1, stop.set).start()
    began = time.monotonic()
    with pytest.raises(RunStopped):
        one(tmp_path, Meter(), [TestStep("a", 20, lambda c: None)], stop=stop)
    assert time.monotonic() - began < 3
    for _ in range(3):
        one(tmp_path, Meter(), [TestStep("a", 0.01, lambda c: None)])
    assert len(list(tmp_path.iterdir())) == 4


# -- the files -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", sorted((ROOT / "data" / "profiles").glob("*.json")), ids=lambda p: p.name)
def test_shipped_profiles_measure_something(path):
    assert any(step.duration_s > 0 for step in _build_test(load_profile(path).raw).steps)


@pytest.mark.parametrize("path", sorted((ROOT / "data" / "benches").glob("*.json")), ids=lambda p: p.name)
def test_shipped_benches_load_and_survive_saving(path, tmp_path):
    bench = LabBench.load(path)
    assert "power_meter" in bench.instruments and "params" not in bench.instruments["power_meter"].params
    bench.save(tmp_path / "b.json")
    again = LabBench.load(tmp_path / "b.json")
    assert again.to_dict() == bench.to_dict()


@pytest.mark.parametrize("path", sorted((ROOT / "data" / "limits").glob("*.json")), ids=lambda p: p.name)
def test_shipped_limits_check_something(path):
    spec = TestSpec.from_dict(json.loads(path.read_text()))
    assert spec.step_limits["idle_10s"].limits["avg_current_a"].max == 5e-6


def profile(tmp_path, **more):
    path = tmp_path / "p.json"
    path.write_text(json.dumps({"name": "p", "instruments": {"power_meter": {"type": "simulated", "params": {"sample_rate_hz": 100}}},
                                "actions": [{"type": "mark", "label": "go"}, {"type": "run", "name": "idle", "duration_s": 0.1}], **more}))
    return path


def test_a_profile_runs_and_says_that_it_was_simulated(tmp_path):
    out = run_profile(profile(tmp_path, limits={"steps": {"idle": {"max_current_a": {"max": 100}}}}), artifacts_root=tmp_path / "a")
    assert meta(out)["simulated"] == ["power_meter"] and meta(out)["verdict"] == "PASS"
    assert "Simulated, not measured" in (out / "report.md").read_text()


@pytest.mark.parametrize("more, text", [({"actions": [{"type": "mark"}]}, "measure nothing"), ({"instruments": {"power_meter": {}}}, "type"),
                                        ({"limits": {"steps": {"idel": {"energy_j": {"max": 1}}}}}, "idel"),
                                        ({"steps": [{"name": "a", "actions": [{"type": "enable_output", "on": "false"}]}]}, "true or false"),
                                        ({"steps": [{"name": "a"}, {"name": "a"}]}, "Two steps")])
def test_mistakes_in_a_profile_are_found_before_it_starts(tmp_path, more, text):
    with pytest.raises(ValueError, match=text):
        run_profile(profile(tmp_path, **more), artifacts_root=tmp_path / "a")
    assert not (tmp_path / "a").exists()


def test_supply_needs_its_voltage():
    for cfg in ({"port": "x", "voltage": 1.8}, {"port": "x", "voltage_v": 1.8, "output_on": "false"}):
        with pytest.raises(ValueError):
            create_instrument("sk120", cfg)
    with pytest.raises(ValueError):
        create_instrument("ppk2", {"mode": "source"})


def test_bench_calibration_is_applied(tmp_path):
    csv = tmp_path / "t.csv"
    csv.write_text("t_s,current_a,voltage_v\n0,1.5,3\n0.1,1.5,3\n")
    bench = tmp_path / "bench.json"
    bench.write_text(json.dumps({"instruments": [{"type": "csv_replay", "params": {"csv_path": str(csv)}, "calibration": {"offset_a": 0.5, "gain": 2}}]}))
    raw = json.loads(profile(tmp_path).read_text())
    del raw["instruments"]
    (tmp_path / "p.json").write_text(json.dumps(raw))
    assert meta(run_profile(tmp_path / "p.json", artifacts_root=tmp_path / "a", lab_bench_path=bench))["summary"]["max_current_a"] == 2


def test_ppk2_rate_and_volts():
    from lab_bench.power_test_framework.instruments.ppk2 import Ppk2PowerMeter

    class Fake:
        volts = None

        def start_measuring(self): ...
        def stop_measuring(self): ...

        def get_data(self):
            time.sleep(0.001)
            return b"x"

        def get_samples(self, data):
            return [1000.0, 3000.0] * 50

        def set_source_voltage(self, mv):
            self.volts = mv

    meter = Ppk2PowerMeter(sample_rate_hz=1000)
    meter._ppk2, meter._t0 = Fake(), time.perf_counter()
    samples = list(meter.capture(0.05))
    assert all(s.current_a == pytest.approx(0.002) for s in samples)
    assert samples[1].t_s - samples[0].t_s == pytest.approx(0.001)
    meter.set_voltage(1.8)
    assert meter._ppk2.volts == 1800
    with pytest.raises(ValueError):
        meter.set_voltage(1800)


# -- the services ------------------------------------------------------------------------------------------------------------

def wait(service):
    until = time.monotonic() + 20
    while service.status()["state"] in ("running", "stopping") and time.monotonic() < until:
        time.sleep(0.02)
    return service.history()[0]


def test_service_runs_stops_and_refuses(tmp_path):
    service = TestService(tmp_path / "a")
    assert service.start_profile(5)["state"] == "refused"
    assert service.start_profile("none.json")["state"] == "not_found"
    path = profile(tmp_path, actions=[{"type": "run", "name": "idle", "duration_s": 0.3}])
    assert service.start_profile(str(path))["state"] == "running"
    assert "already" in service.start_profile(str(path))["error"]
    done = wait(service)
    assert done["state"] == "finished" and pathlib.Path(done["artifacts_dir"], "summary.json").is_file()
    service.start_profile(str(profile(tmp_path, actions=[{"type": "run", "name": "idle", "duration_s": 30}])))
    time.sleep(0.1)
    assert service.request_stop()["state"] == "stopping"
    assert "error" in service.start_profile(str(path))
    assert wait(service)["state"] == "stopped"


def test_bench_service_with_the_shipped_bench(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    monkeypatch.delenv("PYONTRUST_BENCH", raising=False)
    service = BenchService()
    assert service.load()["loaded"]
    # the shipped bench names real instruments; they are only made here, not opened
    assert service.instantiate_all() == {"power_meter": "ok", "seek_thermal": "ok", "android_sensors": "ok"}
    assert not any(status["simulated"] for status in service.instrument_status())
    bench = tmp_path / "bench.json"
    bench.write_text(json.dumps({"name": "b", "instruments": [{"type": "simulated"}]}))
    service = BenchService(bench_path=str(bench))
    assert service.load()["loaded"] and service.instantiate_all() == {"power_meter": "ok"}
    status = service.instrument_status()[0]
    assert status["status"] == "connected" and status["simulated"]
    assert service.get_instrument("simulated") is service.get_instrument("power_meter")
    assert service.may_use("data/benches/new.json")
    assert not service.may_use("/etc/passwd") and not service.may_use("data/../pyproject.toml") and not service.may_use("/elsewhere/x.json")


def test_artifacts_of_one_run_do_not_reach_another(tmp_path):
    for name in ("run1", "run10"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "meta.json").write_text(json.dumps({"test": {"name": name}, "simulated": ["power_meter"]}))
    service = ArtifactService(tmp_path)
    assert service.read_file("run1", "meta.json") and service.read_file("run1", "../run10/meta.json") is None
    (tmp_path / "run2").mkdir()
    assert service.get("run2") and len(service.list_entries()) == 3


# -- FlowLab, simulation -----------------------------------------------------------------------------------------------------

def flow(*blocks, wires=()):
    from pyontrust.gateway.flowlab_engine import FlowLabEngine

    return FlowLabEngine().execute({
        "blocks": [{"id": i, "type": t, "params": p} for i, t, p in blocks],
        "wires": [{"from": {"block": a, "port": b}, "to": {"block": c, "port": d}} for a, b, c, d in wires]})


VALUE = ("v", "constant", {"value": "5", "dtype": "float"})


def limit(name, top):
    return name, "threshold", {"min": 0, "max": top, "min_val": 0, "max_val": top}


def test_flowlab_fails_when_one_check_or_one_block_fails():
    both = (("v", "value", "a", "value"), ("v", "value", "b", "value"))
    assert flow(VALUE, limit("a", 10), wires=both[:1])["verdict"] == "PASS"
    for order in ((10, 1), (1, 10)):
        assert flow(VALUE, limit("a", order[0]), limit("b", order[1]), wires=both)["verdict"] == "FAIL"
    assert flow(VALUE, limit("a", 10), ("x", "no_such_block", {}), wires=both[:1])["verdict"] == "ERROR"
    loop = (("x", "output", "y", "input"), ("y", "output", "x", "input"))
    assert flow(VALUE, limit("a", 10), ("x", "repeat", {}), ("y", "repeat", {}), wires=(both[0], *loop))["verdict"] == "ERROR"
    assert flow(("g", "gpio_toggle", {}))["verdict"] is None


def test_flowlab_says_what_was_invented():
    out = flow(("s", "sleep_test", {}), VALUE)
    assert out["simulated"] == ["s"] and any("Simulated, not measured" in line for line in out["console"])


def test_flowlab_assert_stops_the_run():
    out = flow(("c", "constant", {"value": "false", "dtype": "bool"}), ("a", "assert_check", {"fail_action": "stop"}), ("l", "log_message", {}),
               wires=(("c", "value", "a", "condition"), ("a", "pass", "l", "input")))
    assert "l" not in out["block_results"] and out["verdict"] == "FAIL"


def test_simulation_without_an_emulator_is_an_error(tmp_path):
    from pyontrust.simulation.runner import LocatorBaseSimulator, SimulationConfig

    out = LocatorBaseSimulator(SimulationConfig(firmware_path=str(tmp_path / "none.elf"), duration_s=0.001, output_dir=str(tmp_path))).run()
    assert "No firmware" in out.errors[0]
    out = LocatorBaseSimulator(SimulationConfig(mock=True, duration_s=0.001, output_dir=str(tmp_path))).run()
    assert not out.errors


def test_scenario_error_is_not_a_success():
    from datetime import datetime

    from pyontrust.simulation.scenario_runner import ScenarioResult, TestCaseResult, TestResult

    out = ScenarioResult("s", datetime.now(), tests=[TestCaseResult(name="a", description="", result=TestResult.ERROR)])
    assert out.failed == 1


class Dwf:
    """Notes the calls to the driver of the Analog Discovery."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name, [getattr(a, "value", None) for a in args[1:]])) or 1


def test_analog_discovery_is_set_as_its_manual_says():
    from types import SimpleNamespace

    from pyontrust.hil.digital_io import DigitalIO
    from pyontrust.hil.protocols import SPIController, UARTController

    ad3 = SimpleNamespace(dwf=Dwf(), hdwf=1)
    io = DigitalIO.__new__(DigitalIO)
    io.ad3 = ad3
    io.read(4)
    assert [name for name, _ in ad3.dwf.calls] == ["FDwfDigitalIOStatus", "FDwfDigitalIOInputStatus"]
    SPIController(ad3).configure()
    UARTController(ad3).configure(parity=1)
    sent = dict(ad3.dwf.calls)
    assert sent["FDwfDigitalSpiOrderSet"] == [1] and sent["FDwfDigitalUartParitySet"] == [2]
