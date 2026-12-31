"""Made-up captures for trying the pages: a device that starts, on the wire and in a computer's record, and a charger that is asked for 20 V."""
from __future__ import annotations

from typing import Any

import numpy as np

from . import packets as p

DEVICE = bytes.fromhex("120100020200004009120100000101020001")
CONFIG = bytes.fromhex("09024b00020100c032080b000202020100090400000102020100052400100104240202052406000105240100010705830308000a09040100020a0000000705020240000007058102400000")


def _text(s: str) -> bytes:
    raw = s.encode("utf-16-le")
    return bytes([len(raw) + 2, 3]) + raw


def _control(dev: int, setup: str, data: bytes = b"", stall: bool = False, size: int = 64) -> list[bytes | float]:
    raw = bytes.fromhex(setup)
    out: list[bytes | float] = [p.token("SETUP", dev, 0), 3e-7, p.data("DATA0", raw), 3e-7, p.shake("ACK"), 8e-6]
    inward, toggle = bool(raw[0] & 0x80), 1
    if stall:
        return [*out, p.token("IN", dev, 0), 3e-7, p.shake("STALL"), 2e-5]
    for at in range(0, len(data), size):
        if inward and at == 0:
            out += [p.token("IN", dev, 0), 3e-7, p.shake("NAK"), 6e-6]
        out += [p.token("IN" if inward else "OUT", dev, 0), 3e-7, p.data(f"DATA{toggle}", data[at:at + size]), 3e-7, p.shake("ACK"), 6e-6]
        toggle ^= 1
    back = "OUT" if inward else "IN"
    return [*out, p.token(back, dev, 0), 3e-7, p.data("DATA1", b""), 3e-7, p.shake("ACK"), 2e-5]


def wire_parts() -> list[bytes | float]:
    """A serial adapter starts, is set to 115200 baud and says hello; one packet of it is damaged."""
    hello = p.data("DATA0", b"Hello from the wire\r\n")
    broken = bytearray(p.data("DATA1", b"This one is damaged"))
    broken[6] ^= 0x10
    return [-1e-5, 2e-5, p.sof(100), 1e-5, *_control(0, "8006000100004000", DEVICE), *_control(0, "0005070000000000"), p.sof(101), 1e-5, *_control(7, "8006000100001200", DEVICE), *_control(7, "800600020000ff00", CONFIG),
            *_control(7, "800602030904ff00", _text("Demo serial")), *_control(7, "8006000600000a00", stall=True), *_control(7, "0009010000000000"), p.sof(102), 1e-5,
            *_control(7, "2120000000000700", bytes.fromhex("00c20100000008")), *_control(7, "2122030000000000"),
            p.token("IN", 7, 1), 3e-7, p.shake("NAK"), 5e-6, p.token("IN", 7, 1), 3e-7, hello, 3e-7, p.shake("ACK"), 1e-5,
            p.token("IN", 7, 1), 3e-7, bytes(broken), 2e-5, p.token("IN", 7, 1), 3e-7, p.data("DATA1", b"This one is damaged"), 3e-7, p.shake("ACK"), 1e-5,
            p.token("OUT", 7, 2), 3e-7, p.data("DATA0", b"AT\r\n"), 3e-7, p.shake("ACK"), 2e-5]


def wire(rate_hz: float = 100e6) -> tuple[np.ndarray, np.ndarray, float]:
    dp, dm = p.encode_wire(wire_parts(), rate_hz, "full", jitter=0.08)
    return dp, dm, rate_hz


def computer() -> list[dict[str, Any]]:
    """The same as a computer records it."""
    dp, dm, rate = wire()
    return p.urbs(p.transactions(p.decode_wire(dp, dm, rate, "full")["packets"]), bus=1)


def charger(rate_hz: float = 2e6) -> tuple[np.ndarray, np.ndarray, float]:
    """A 65 W charger and a laptop: the cable says what it carries, 20 V are agreed, then the voltage changes."""
    from . import pd

    fixed = lambda v, a, flags=0: flags << 25 | int(v / 0.05) << 10 | int(round(a / 0.01))                    # noqa: E731
    offers = [fixed(5, 3, 0b00100 | 1), fixed(9, 3), fixed(15, 3), fixed(20, 3.25), 3 << 30 | 210 << 17 | 33 << 8 | 60]
    out: list[Any] = [(0.01, 5.0)]

    def says(kind: int, objects: list[int] | None = None, number: int = 0, source: bool = False, sop: str = "SOP", wait: float = 0.002, volts: float | None = None) -> None:
        objects = objects or []
        out.extend([pd.bits(pd.header(kind, len(objects), number, source), objects, sop), (6e-5, now[0]), pd.bits(pd.header(1, 0, number, not source), [], sop)])
        now[0] = volts or now[0]
        out.append((wait, now[0]))

    now = [5.0]
    says(15, [0xFF00_A001], 0, False, "SOP'")
    says(15, [0xFF00_A041, 3 << 27 | 0x1209, 0, 0x0001_0000, 0b10 << 5 | 1], 0, True, "SOP'", 0.01)
    says(1, offers, 0, True)
    says(2, [4 << 28 | 325 << 10 | 325], 0, False)
    says(3, None, 1, True, wait=0.12, volts=20.0)
    says(6, None, 2, True, wait=0.03)
    cc, vbus = pd.wave(out, rate_hz)
    return cc, vbus, rate_hz
