"""USB and Power Delivery decoders against values from the standards, made-up signals and files. No hardware."""
from __future__ import annotations

import random
import struct

import numpy as np
import pytest
from pyontrust.analysis.usb import capture, examples, packets as p, pd, transfers


def bad(rows):
    return [r["error"] for r in transfers.analyse(rows)["rows"] if r["level"] == "bad"]


# ── packets on the wire ────────────────────────────────────────────────
def test_checksums_of_known_packets():
    assert p.token("SETUP", 0, 0).hex() == "2d0010"
    assert p.sof(0x001).hex() == "a501e8"
    assert p.data("DATA0", b"").hex() == "c30000"
    assert p.data("DATA0", bytes.fromhex("8006000100001200")).hex() == "c38006000100001200e0f4"      # GET_DESCRIPTOR device, as in every enumeration


@pytest.mark.parametrize("rate", [50e6, 62.5e6, 100e6, 125e6])
def test_every_packet_of_the_wire_is_read(rate):
    dp, dm, _ = examples.wire(rate)
    got = p.decode_wire(dp, dm, rate)
    assert got["speed"] == "full"
    want = [q for q in examples.wire_parts() if isinstance(q, bytes)]
    assert len(got["packets"]) == len(want)
    assert [q.errors for q in got["packets"] if q.errors] == [["CRC16 is wrong"]], "the one damaged packet, and no other"


def test_low_speed_has_the_wires_the_other_way_round():
    parts = [2e-5, p.token("IN", 3, 1), 3e-6, p.data("DATA0", bytes([0, 0, 4, 0, 0, 0, 0, 0])), 3e-6, p.shake("ACK"), 2e-5]
    dp, dm = p.encode_wire(parts, 12.5e6, "low")
    got = p.decode_wire(dp, dm, 12.5e6)
    assert got["speed"] == "low" and [q.pid for q in got["packets"]] == ["IN", "DATA0", "ACK"]
    assert p.piece(got)[0]["data"] == bytes([0, 0, 4, 0, 0, 0, 0, 0])


def test_a_short_look_reports_no_mistake_that_its_edges_made():
    """The wire is read in pieces that begin and end anywhere."""
    dp, dm, rate = examples.wire(100e6)
    seen = set()
    for i in range(0, len(dp) - 16384, 997):
        seen |= set(bad(p.piece(p.decode_wire(dp[i:i + 16384], dm[i:i + 16384], rate, "full"))))
    assert seen == {"CRC16 is wrong"}


def test_a_device_that_does_not_answer_is_told():
    parts = [1e-5, p.token("IN", 7, 1), 8e-5, p.token("IN", 7, 1), 3e-7, p.shake("NAK"), 8e-5]
    got = p.decode_wire(*p.encode_wire(parts, 100e6), 100e6, "full")
    assert bad(p.piece(got)) == ["the device does not answer"]


# ── transfers and files ────────────────────────────────────────────────
def test_an_enumeration_in_words():
    got = transfers.analyse(examples.computer())
    device = next(d for d in got["devices"] if d["dev"] == 7)
    assert device["id"] == "1209:0001" and device["name"] == "Demo serial"
    assert [e["address"] for e in device["endpoints"]] == ["1 IN", "2 OUT", "3 IN"]
    texts = " | ".join(r["text"] for r in got["rows"])
    for words in ("SET_ADDRESS 7", "2 interfaces, 100 mA", "115200 baud, 8N1", "Hello from the wire"):
        assert words in texts
    refused = next(r for r in got["rows"] if "STALL" in r["error"])
    assert refused["level"] == "note", "a full speed device may refuse the device qualifier"


def test_a_saved_file_is_read_again():
    rows = examples.computer()
    again = capture.read(capture.write(rows))["rows"]
    assert [(r["setup"], r["data"], r["dev"], r["ep"], r["in"]) for r in again] == [(r["setup"], r["data"], r["dev"], r["ep"], r["in"]) for r in rows]


def pcap(link, records, order="<"):
    out = struct.pack(order + "IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, link)
    return out + b"".join(struct.pack(order + "IIII", 1, n * 10, len(r), len(r)) + r for n, r in enumerate(records))


def pcapng(link, records):
    block = lambda kind, body: struct.pack("<II", kind, len(body) + 12) + body + struct.pack("<I", len(body) + 12)          # noqa: E731
    out = block(0x0A0D0D0A, struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1)) + block(1, struct.pack("<HHI", link, 0, 0) + struct.pack("<HHB3xHH", 9, 1, 9, 0, 0))
    for n, r in enumerate(records):
        out += block(6, struct.pack("<IIIII", 0, 0, n * 10_000, len(r), len(r)) + r + bytes(-len(r) % 4))
    return out


@pytest.mark.parametrize("form", [pcap, pcapng])
@pytest.mark.parametrize("link", [288, 294])
def test_the_file_of_a_hardware_analyser(form, link):
    got = capture.read(form(link, [q for q in examples.wire_parts() if isinstance(q, bytes)]))
    assert got["source"] == "wire" and bad(got["rows"]) == ["CRC16 is wrong"]
    assert any("Demo serial" in r["text"] for r in transfers.analyse(got["rows"])["rows"])


def test_pcapng_times_have_their_unit():
    got = list(capture.records(pcapng(294, [b"\xd2"] * 3)))
    assert [round(t * 1e9) for _, t, _ in got] == [0, 10_000, 20_000]


def test_a_file_of_usbpcap():
    def record(done, data=b"", stage=0, status=0, ident=5, kind=2, ep=0x80):
        return struct.pack("<HQIHBHHBBI", 28 if kind == 2 else 27, ident, status, 11, int(done), 2, 4, ep, kind, len(data)) + (bytes([stage]) if kind == 2 else b"") + data

    got = capture.read(pcap(249, [record(False, bytes.fromhex("8006000100001200")), record(True, examples.DEVICE, 1), record(True, b"", 0, 0xC0000004, 9, 3, 0x81)]))["rows"]
    first, second = transfers.analyse(got)["rows"]
    assert first["text"].startswith("GET_DESCRIPTOR device") and "1209:0001" in first["text"] and (first["bus"], first["dev"]) == (2, 4)
    assert second["status"] == -32 and second["level"] == "bad"


def test_damaged_files_are_refused_or_read_as_far_as_they_go():
    whole = [capture.write(examples.computer()), pcapng(294, [q for q in examples.wire_parts() if isinstance(q, bytes)]), pcap(249, [bytes(27), bytes([28]) + bytes(26), bytes([28]) + bytes(20) + b"\2" + bytes(5)])]
    dice = random.Random(4)
    for raw in whole:
        for _ in range(150):
            q = bytearray(raw[:dice.randrange(1, len(raw))])
            for _ in range(dice.randrange(4)):
                q[dice.randrange(len(q))] = dice.randrange(256)
            try:
                transfers.to_json(transfers.analyse(capture.read(bytes(q))["rows"]))
            except capture.CaptureError:
                pass


# ── Power Delivery ─────────────────────────────────────────────────────
@pytest.mark.parametrize("bit_rate", [272e3, 300e3, 328e3])
@pytest.mark.parametrize("noise", [0.0, 0.05])
def test_messages_at_the_rate_of_the_analog_discovery(bit_rate, noise):
    """1 MS/s, each sample the mean of its time, wherever the samples fall."""
    want = [0x1234ABCD, 0xFFFFFFFF, 0, 0x55AA00FF]
    fine, _ = pd.wave([(1e-3, 5.0), pd.bits(pd.header(1, 4, 3, True), want), (1e-3, 5.0)], 20e6, bit_rate=bit_rate, noise=0, rest=1.7)
    for phase in range(0, 20, 4):
        x = fine[phase:]
        x = x[:len(x) // 20 * 20].reshape(-1, 20).mean(1) + np.random.default_rng(phase).normal(0, noise, len(x) // 20)
        ear, got = pd.Listener(1e6), []
        for i in range(0, len(x), 311):
            got += ear.feed(x[i:i + 311])
        got += ear.feed(x[:0], True)
        assert len(got) == 1 and not got[0].errors and got[0].objects == want
        assert got[0].rate == pytest.approx(bit_rate, rel=0.01) and got[0].t == pytest.approx(1e-3, abs=5e-6)


def test_a_damaged_message_is_told():
    s = pd.bits(pd.header(1, 1, 0, True), [0x0801912C])
    s[120] ^= 1
    line, _ = pd.wave([(1e-3, 5.0), s, (1e-3, 5.0)], 2e6)
    got = pd.Listener(2e6).feed(line, True)
    assert len(got) == 1 and got[0].errors


def test_the_contract_and_the_voltage():
    cc, vbus, rate = examples.charger()
    messages = pd.Listener(rate).feed(cc, True)
    good = pd.analyse(messages, (vbus, rate))
    assert (good["contract"]["v"], good["contract"]["a"]) == (20.0, 3.25) and not good["findings"]
    assert [o["text"] for o in good["offers"]][:4] == ["5 V, 3 A", "9 V, 3 A", "15 V, 3 A", "20 V, 3.25 A"]
    low = pd.analyse(messages, (np.full(len(vbus), 5.0), rate))
    assert any(f["level"] == "bad" for f in low["findings"]), "20 V are agreed, and VBUS stays at 5 V"


def test_supplies_from_the_standard():
    assert pd.supply(0x0001912C)["text"] == "5 V, 3 A"
    assert pd.supply(0x000641F4)["text"] == "20 V, 5 A"
