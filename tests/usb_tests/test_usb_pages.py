"""The USB and Power Delivery pages with a stand-in for the Analog Discovery."""
from __future__ import annotations

import time
from contextlib import contextmanager

import numpy as np
import pytest
from flask import Flask
from pyontrust.analysis.usb import capture, examples
from pyontrust.gateway.blueprints import usb, usbpd, waveforms
from pyontrust.instruments import dwf_stream, dwf_waveforms


@pytest.fixture()
def client():
    app = Flask(__name__)
    app.register_blueprint(usb.bp, url_prefix="/usb")
    app.register_blueprint(usbpd.bp, url_prefix="/usbpd")
    usb._session.__init__()
    usbpd._session.__init__()
    yield app.test_client()
    usb._session.job and usb._session.job.stop()
    usbpd._session.stop()


def until(get, done):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        d = get()
        if done(d):
            return d
        time.sleep(0.02)
    raise AssertionError(d)


class Bench:
    """D+ on DIO 2, D- on DIO 5; CC on channel 1, VBUS on channel 2."""

    def __init__(self, dead: bool = False) -> None:
        dp, dm, _ = examples.wire(100e6)
        self.raw, self.at, self.dead, self.asked = dp.astype(np.uint16) << 2 | dm.astype(np.uint16) << 5, 0, dead, []

    def logic_capture(self, rate_hz, fall=0, rise=0, timeout_s=1.0):
        self.asked.append((rate_hz, fall, rise))
        if self.dead:
            return np.zeros(16384, np.uint16), rate_hz, True
        got = self.raw[self.at:self.at + 16384]
        self.at = (self.at + 16384) % (len(self.raw) - 16384)
        return got, rate_hz, True

    def listen(self, serial, channels, rate_hz, range_v, stop):
        yield [np.empty(0) for _ in channels], 0
        cc, vbus, _ = examples.charger(rate_hz)
        both = {0: cc, 1: vbus}
        for i in range(0, len(cc), 4000):
            yield [both[c][i:i + 4000] for c in channels], 0
        while not stop():
            time.sleep(0.01)


def give(monkeypatch, bench):
    @contextmanager
    def hold(index, who):
        yield bench

    monkeypatch.setattr(waveforms, "hold", hold)
    monkeypatch.setattr(waveforms, "lend", hold)
    monkeypatch.setattr(dwf_stream, "listen", bench.listen)


def test_the_pages_open_with_nothing_captured(client):
    assert client.get("/usb/").status_code == client.get("/usbpd/").status_code == 200
    assert client.get("/usb/api/rows").get_json()["total"] == 0
    assert client.get("/usbpd/api/result").get_json()["result"] is None
    assert usb.activity() is None and usbpd.activity() is None


def test_an_example_is_shown_saved_and_opened(client):
    first = client.post("/usb/api/example", json={}).get_json()
    d = client.get("/usb/api/rows").get_json()
    assert d["total"] == len(d["rows"]) == 13 and d["findings"][0]["text"] == "CRC16 is wrong"
    assert client.get("/usb/api/rows?start=12").get_json()["rows"][0]["n"] == 12
    saved = client.get("/usb/api/save.pcap").data
    opened = client.post("/usb/api/open?name=mine.pcap", data=saved).get_json()
    assert opened["name"] == "mine.pcap" and opened["turn"] == first["turn"] + 1
    assert client.get("/usb/api/rows").get_json()["total"] == 13


@pytest.mark.parametrize("path, body", [("wire/start", {"dp": 1, "dm": 1}), ("wire/start", {"dp": 16}), ("wire/start", {"speed": "high"}), ("wire/start", {"seconds": "x"}), ("live/start", {"bus": -1})])
def test_a_wrong_setting_is_refused(client, path, body):
    r = client.post(f"/usb/api/{path}", json=body)
    assert r.status_code == 400 and r.get_json()["error"]


def test_a_file_that_is_none(client):
    r = client.post("/usb/api/open", data=b"nothing of the kind")
    assert r.status_code == 400 and "pcap" in r.get_json()["error"]


def test_the_wire_is_read_with_the_chosen_inputs(client, monkeypatch):
    bench = Bench()
    give(monkeypatch, bench)
    assert client.post("/usb/api/wire/start", json={"dp": 2, "dm": 5, "seconds": 30}).get_json()["running"]
    assert usb.activity()
    d = until(lambda: client.get("/usb/api/rows").get_json(), lambda q: q["total"] > 20)
    assert d["speed"] == "full" and bench.asked[-1] == (100e6, 1 << 2, 0), "full speed: a packet begins where D+ falls"
    wrong = {f["text"] for f in d["findings"] if not f["text"].startswith("SET_ADDRESS")}          # the stand-in begins its wire again and again
    assert wrong <= {"CRC16 is wrong"}
    assert client.post("/usb/api/stop", json={}).get_json()["running"] is False


def test_wires_that_are_not_connected_are_told(client, monkeypatch):
    give(monkeypatch, Bench(dead=True))
    client.post("/usb/api/wire/start", json={})
    d = until(lambda: client.get("/usb/api/rows").get_json(), lambda q: not q["running"])
    assert "both wires are low" in d["error"]


def test_the_monitor_is_unlocked_by_the_system_not_by_us(client, monkeypatch):
    asked = []
    monkeypatch.setattr(capture, "live_state", lambda: {"ready": False, "can_fix": True, "why": "off"})
    monkeypatch.setattr(usb.shutil, "which", lambda name: "/usr/bin/pkexec")

    class Done:
        returncode, stderr = 126, ""

    monkeypatch.setattr(usb.subprocess, "run", lambda command, **_: asked.append(command) or Done)
    r = client.post("/usb/api/live/unlock", json={})
    assert r.status_code == 409 and "not allowed" in r.get_json()["error"]
    assert asked[0][0] == "pkexec"


def test_power_delivery_is_heard(client, monkeypatch):
    give(monkeypatch, Bench())
    assert client.post("/usbpd/api/start", json={"seconds": 60}).get_json()["running"]
    d = until(lambda: client.get("/usbpd/api/result").get_json(), lambda q: q["result"] and len(q["result"]["messages"]) == 12)
    r = d["result"]
    assert r["contract"]["v"] == 20.0 and r["contract"]["measured"] == pytest.approx(20, abs=0.1) and not r["findings"]
    assert client.post("/usbpd/api/stop", json={}).get_json()["running"] is False
    w = client.get("/usbpd/api/wave?n=11").get_json()
    assert 1.0 < w["high"] < 1.25 and w["low"] < 0.15
    assert client.get("/usbpd/api/wave?n=12").status_code == 404


def test_a_probe_and_no_vbus(client, monkeypatch):
    give(monkeypatch, Bench())
    client.post("/usbpd/api/start", json={"seconds": 60, "vbus": False})
    d = until(lambda: client.get("/usbpd/api/result").get_json(), lambda q: q["result"] and len(q["result"]["messages"]) == 12)
    assert d["result"]["now"]["vbus"] is None and not d["result"]["vbus"]["t"] and d["result"]["contract"]["measured"] is None


def test_a_csv_is_opened(client):
    cc, vbus, rate = examples.charger()
    text = "Time (s);CC (V);VBUS (V)\n" + "\n".join(f"{i / rate:.7f};{a:.3f};{b:.3f}" for i, (a, b) in enumerate(zip(cc[:120_000], vbus)))
    assert client.post("/usbpd/api/open?name=scope.csv", data=text.replace(".", ",").encode()).get_json()["name"] == "scope.csv"
    assert client.get("/usbpd/api/result").get_json()["result"]["offers"][3]["text"] == "20 V, 3.25 A"
    slow = "\n".join(f"{i / 1e5},1,5" for i in range(200))
    for wrong in ("", "a,b", "1,2\n" * 200, slow):
        assert client.post("/usbpd/api/open", data=wrong.encode()).status_code == 400, wrong[:20]


def test_one_device_serves_one_listener(monkeypatch):
    """While a tool listens, the scope says who has the device instead of waiting for the lock."""
    sess = waveforms._Session(object())
    monkeypatch.setattr(waveforms, "_get_session", lambda index: sess)
    monkeypatch.setattr(waveforms, "_resolve_index", lambda index: 0)
    with waveforms.hold(0, "the Power Delivery page listens"):
        with pytest.raises(RuntimeError, match="Power Delivery"):
            waveforms._free(sess)
        assert sess.holder
    assert not sess.holder and sess.lock.acquire(blocking=False)


def test_a_lent_device_is_closed_here_and_told_as_in_use(monkeypatch):
    """The scope inputs are read by another process, so this one must not have the device open meanwhile."""
    class Device:
        index, serial, closed = 0, "210415", False

        def close(self):
            self.closed = True

    device = Device()
    monkeypatch.setattr(dwf_waveforms, "enumerate_devices", lambda: [device])
    sess = waveforms._Session(device)
    monkeypatch.setattr(waveforms, "_REGISTRY", {0: sess})
    sess.generating.add(0)
    with pytest.raises(RuntimeError, match="generator"), waveforms.lend(-1, "x"):
        pass
    assert not device.closed, "a signal that is put out is not cut off"
    sess.generating.clear()
    with waveforms.lend(-1, "the Power Delivery page listens") as serial:
        assert serial == "210415" and device.closed
        with pytest.raises(dwf_waveforms.DwfError, match="Power Delivery"):
            waveforms._get_session(0)
        with pytest.raises(RuntimeError, match="in use"), waveforms.lend(0, "y"):
            pass
    assert waveforms._REGISTRY == {}


def test_the_reading_process_tells_why_it_ends():
    with pytest.raises(dwf_waveforms.DwfError) as told:
        next(dwf_stream.listen("no such serial", [0], 1e6, {0: 5.0}, lambda: False))
    assert str(told.value)
