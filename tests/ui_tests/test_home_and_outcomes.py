"""Home, the order of the tools, and what a run is recorded as: a broken limit has to arrive in the records as a fail."""
from __future__ import annotations

import ctypes
import json
import pathlib
import time

import pytest

pytest.importorskip("flask")

from pyontrust.gateway import tools as registry  # noqa: E402

WEB = pathlib.Path(__file__).resolve().parents[2] / "src" / "pyontrust" / "gateway" / "web"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from pyontrust.gateway.app import create_app

    (tmp_path / "data" / "profiles").mkdir(parents=True)
    for name, top in (("good", 10), ("bad", 1e-12), ("open", None)):
        profile = {"name": name, "description": f"{name} one", "steps": [{"name": "idle", "duration_s": 0.05}],
                   "instruments": {"power_meter": {"type": "simulated", "params": {}}}}
        if top is not None:
            profile["limits"] = {"steps": {"idle": {"limits": [{"metric": "avg_current_a", "op": "<=", "value": top}]}}}
        (tmp_path / "data" / "profiles" / f"{name}.json").write_text(json.dumps(profile), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    app = create_app(artifacts_root=str(tmp_path / "artifacts"), extra_config={"TESTING": True})
    with app.test_client() as c:
        yield c


def _run(client, profile):
    started = client.post("/hil/api/start", json={"profile": f"data/profiles/{profile}.json"})
    assert started.status_code == 200, started.get_json()
    for _ in range(200):
        run = client.get("/station/api/runs?tool=hil&limit=1").get_json()["runs"][0]
        if run["outcome"] != "running":
            return run
        time.sleep(0.05)
    raise AssertionError("the run was never closed")


# ── what a run is recorded as ──────────────────────────────────────────

@pytest.mark.parametrize("profile, outcome", [("good", "pass"), ("bad", "fail"), ("open", "done")])
def test_a_hil_run_is_recorded_with_its_verdict(client, profile, outcome):
    run = _run(client, profile)
    assert run["outcome"] == outcome
    assert run["kind"] == "profile (simulated)" and run["summary"]["simulated"], "it does not count in the yield of real devices"
    assert run["artifacts"] == [f"/artifacts/?q={run['summary']['artifact']}"]
    if outcome == "fail":
        assert run["summary"]["failed"] == ["idle: avg_current_a"]


def test_a_run_that_ends_before_it_is_registered_is_closed(client, monkeypatch):
    """The run goes on a thread of its own: a short one can be over before the registry knows it."""
    from pyontrust.gateway.blueprints import hil

    register = hil._track_run

    def late(service, *args):
        service._current_thread.join(10)
        register(service, *args)

    monkeypatch.setattr(hil, "_track_run", late)
    assert _run(client, "bad")["outcome"] == "fail"


def test_a_stopped_and_a_broken_run_are_told_apart(tmp_path):
    from pyontrust.gateway.blueprints.hil import _close_run
    from pyontrust.services.runs import RunRegistry

    reg = RunRegistry(tmp_path / "runs.sqlite")
    stopped, broken = reg.start("hil", "profile"), reg.start("hil", "profile")
    _close_run(reg, stopped, "stopped", {"error": "stopped", "artifacts_dir": None})
    _close_run(reg, broken, "error", {"error": "no meter", "artifacts_dir": None})
    assert reg.get(stopped)["outcome"] == "aborted"
    assert reg.get(broken)["outcome"] == "error" and reg.get(broken)["summary"]["error"] == "no meter"


# ── readiness ──────────────────────────────────────────────────────────

def test_a_station_is_ready_only_after_a_self_test(client, monkeypatch):
    from pyontrust.gateway import selftests

    def state():
        return client.get("/station/api/overview").get_json()["readiness"]

    assert state()["state"] == "unchecked"
    check = {"name": "Free disk space", "status": "fail", "detail": "0.5 GB free"}
    monkeypatch.setattr(selftests, "providers", lambda: {"station": lambda: [check]})
    client.get("/station/api/selftest")
    assert state()["state"] == "not_ready" and not state()["ready"]
    assert state()["reasons"] == ["station: Free disk space — 0.5 GB free"]
    check["status"] = "warn"
    client.get("/station/api/selftest")
    assert state()["state"] == "ready" and state()["warnings"] and state()["checked_at"]


def test_no_can_adapter_is_not_a_pass(monkeypatch):
    pytest.importorskip("can")
    from pyontrust.gateway import selftests
    from pyontrust.services.can_service import CanDiagService

    monkeypatch.setattr(CanDiagService, "detect_default", classmethod(lambda cls: ("none", "")))
    assert selftests.can()[1] == {"name": "CAN interface", "status": "warn", "detail": "no CAN adapter connected"}


# ── Home ───────────────────────────────────────────────────────────────

def test_home_is_first_and_touches_no_instrument(client, monkeypatch):
    from pyontrust.gateway import selftests
    from pyontrust.services.bench_service import BenchService

    def touched(*_args, **_kwargs):
        raise AssertionError("Home looked at the hardware")

    monkeypatch.setattr(selftests, "run_all", touched)
    monkeypatch.setattr(BenchService, "instrument_status", touched)
    assert registry.DEFAULT_TOOL == "home" and registry.TOOLS[0].id == "home"
    assert client.get("/home/").status_code == 200
    assert client.get("/home/api/overview").get_json()["readiness"]["state"] == "unchecked"
    script = (WEB / "home" / "home.js").read_text(encoding="utf-8")
    assert "selftest" not in script[script.index("  load();\n  setInterval"):], "the self-test runs on its button only"


def test_home_says_what_a_test_opens_and_what_came_out(client):
    client.post("/station/api/session", json={"operator": "ana", "dut": "PCB-7"})
    _run(client, "bad")
    d = client.get("/home/api/overview").get_json()
    assert d["session"] == {"operator": "ana", "dut": "PCB-7"}
    good, unlimited = (next(p for p in d["profiles"] if p["name"] == n) for n in ("good", "open"))
    assert good["instruments"] == ["simulated"] and good["limits"] and not unlimited["limits"]
    run = d["runs"][0]
    assert (run["title"], run["outcome"], run["dut"], run["simulated"]) == ("bad", "fail", "PCB-7", True)
    assert run["note"] == "outside its limit: idle: avg current" and run["url"].startswith("/artifacts/?q=")


def test_every_tool_but_home_is_a_task(client):
    listed = [t["id"] for g in client.get("/home/api/overview").get_json()["tasks"] for t in g["tools"]]
    assert listed == [t.id for t in registry.TOOLS if t.id != "home"]


def test_the_shell_starts_where_the_registry_says(client):
    assert f'data-default-tool="{registry.DEFAULT_TOOL}"' in client.get("/").get_data(as_text=True)
    for name in ("shell.js", "ui-guide.js"):
        assert "|| 'diag'" not in (WEB / "shell" / name).read_text(encoding="utf-8"), name


# ── the generator of an Analog Discovery ───────────────────────────────

class _Sdk:
    """libdwf as it is: no FDwfEnumAnalogOutChannels, and the supplies counted among the analog outputs."""

    def __init__(self, outputs):
        self.outputs = outputs

    def __getattr__(self, name):
        def put(at, value):
            ctypes.cast(at, ctypes.POINTER(ctypes.c_int))[0] = value
            return 1

        calls = {"FDwfEnum": lambda _f, n: put(n, 1), "FDwfEnumConfig": lambda _i, n: put(n, 6),
                 "FDwfEnumConfigInfo": lambda _c, what, v: put(v, self.outputs if what == 2 else 99),
                 "FDwfEnumAnalogInChannels": lambda _i, n: put(n, 2), "FDwfEnumDeviceIsOpened": lambda _i, n: put(n, 0),
                 "FDwfEnumSN": lambda _i, text: setattr(text, "value", b"SN:210415") or 1,
                 "FDwfEnumDeviceName": lambda _i, text: setattr(text, "value", b"Analog Discovery 3") or 1}
        if name not in calls:
            raise AttributeError(name)
        return calls[name]


@pytest.mark.parametrize("outputs, generators", [(4, 2), (2, 2), (1, 1), (0, 0)])
def test_the_generator_outputs_are_found(monkeypatch, outputs, generators):
    from pyontrust.instruments import dwf_waveforms as dwf

    monkeypatch.setattr(dwf, "load_dwf_library", lambda: _Sdk(outputs))
    monkeypatch.setattr(dwf, "_set_prototypes", lambda _sdk: None)
    device, = dwf.enumerate_devices()
    assert device.analog_out_channels == generators and device.serial == "210415"


def test_the_generator_refuses_a_supply_and_too_much_voltage(client, monkeypatch):
    from pyontrust.gateway.blueprints import waveforms as wf
    from pyontrust.instruments import dwf_waveforms as dwf

    calls = []

    class Device:
        def gen_set(self, **settings): calls.append(settings)
        def gen_start(self, channels): calls.append(("start", channels))
        def gen_stop(self, channels): calls.append(("stop", channels))
        def close(self): calls.append("close")

    monkeypatch.setattr(dwf, "enumerate_devices", lambda: [dwf.DwfDeviceInfo(0, "Analog Discovery 3", "1", "", 2, 2, False)])
    monkeypatch.setattr(wf, "_REGISTRY", {0: wf._Session(Device())})

    def post(what, **body):
        return client.post(f"/waveforms/api/gen/{what}", json={"device_index": 0, **body}).status_code

    assert post("configure", channel=2) == 409 and post("start", channels=[0, 3]) == 409, "2 and 3 are the supplies"
    assert post("configure", amplitude_v=4, offset_v=3) == 400 and post("configure", freq_hz=0) == 400
    assert client.post("/waveforms/api/gen/configure", data='{"device_index": 0, "amplitude_v": NaN}',
                       content_type="application/json").status_code == 400
    assert calls == []

    assert post("configure", amplitude_v=2, offset_v=1) == 200 and post("start", channels=[0]) == 200
    assert "Generator output on" in client.get("/api/activity").get_json()["activity"]["waveforms"]["label"]
    wf._REGISTRY[0].last_used -= 10 * wf.IDLE_CLOSE_S
    wf._get_session(0)
    assert "close" not in calls, "an output that is on is not switched off behind the user's back"
    assert post("stop", channels=[0]) == 200
    assert "waveforms" not in client.get("/api/activity").get_json()["activity"]
