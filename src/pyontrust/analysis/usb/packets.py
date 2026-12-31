"""Low and full speed USB from the wire: samples of D+ and D- to bits, bits to packets, packets to transactions.

High speed (480 Mbit/s) cannot be sampled by a bench logic analyser; its packets come from a capture file of an analyser made for it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

import numpy as np

SPEEDS = {"low": 1.5e6, "full": 12e6}
PIDS = {0x1: "OUT", 0x9: "IN", 0x5: "SOF", 0xD: "SETUP", 0x3: "DATA0", 0xB: "DATA1", 0x7: "DATA2", 0xF: "MDATA", 0x2: "ACK", 0xA: "NAK", 0xE: "STALL", 0x6: "NYET", 0xC: "PRE", 0x8: "SPLIT", 0x4: "PING", 0x0: "EXT"}
TOKENS, DATAS, SHAKES = ("OUT", "IN", "SETUP", "PING"), ("DATA0", "DATA1", "DATA2", "MDATA"), ("ACK", "NAK", "STALL", "NYET")


def crc5(value: int, bits: int = 11) -> int:
    """Of the 11 bits of a token, as it stands in the packet (first bit sent is the lowest)."""
    c = 0x1F
    for i in range(bits):
        c = c >> 1 ^ (0x14 if (c ^ value >> i) & 1 else 0)
    return c ^ 0x1F


def crc16(data: bytes) -> int:
    """Of the bytes of a data packet, as it stands in the packet (low byte first)."""
    c = 0xFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = c >> 1 ^ (0xA001 if c & 1 else 0)
    return c ^ 0xFFFF


@dataclass
class Packet:
    t: float                                                    # s from the start of the capture
    end: float
    pid: str
    data: bytes = b""                                           # of a data packet, without its CRC
    addr: int | None = None
    ep: int | None = None
    frame: int | None = None
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "data": self.data.hex()}


def packet(raw: bytes, t: float, end: float, errors: Iterable[str] = ()) -> Packet:
    """A packet from its bytes, the identifier first: checked and taken apart."""
    wrong = list(errors)
    if not raw:
        return Packet(t, end, "?", errors=wrong or ["empty packet"])
    pid = PIDS[raw[0] & 15]
    if raw[0] & 15 != ~raw[0] >> 4 & 15:
        wrong.append(f"identifier {raw[0]:02X}h does not match its own check")
        return Packet(t, end, "?", raw[1:], errors=wrong)
    p = Packet(t, end, pid, errors=wrong)
    if pid in (*TOKENS, "SOF"):
        if len(raw) != 3:
            wrong.append(f"{len(raw)} bytes long instead of 3")
            return p
        v = raw[1] | raw[2] << 8
        if crc5(v & 0x7FF) != v >> 11:
            wrong.append("CRC5 is wrong")
        if pid == "SOF":
            p.frame = v & 0x7FF
        else:
            p.addr, p.ep = v & 0x7F, v >> 7 & 15
    elif pid in DATAS:
        p.data = raw[1:-2]
        if len(raw) < 3:
            wrong.append("shorter than its CRC")
        elif crc16(p.data) != raw[-2] | raw[-1] << 8:
            wrong.append("CRC16 is wrong")
    elif len(raw) > 1 and pid not in ("SPLIT", "EXT"):
        wrong.append("longer than one byte")
    return p


# -- the wire ----------------------------------------------------------------------------------------------------------------------------
def _runs(dp: np.ndarray, dm: np.ndarray, least: float) -> tuple[np.ndarray, np.ndarray]:
    """Stretches of one line state (D+ is bit 0, D- is bit 1), as starts and states. Both wires never change at the same
    instant, so a very short in-between state belongs to the change."""
    state = (dp.astype(np.int8) & 1) | (dm.astype(np.int8) & 1) << 1
    at = np.concatenate([[0], np.flatnonzero(np.diff(state)) + 1])
    what = state[at]
    size = np.diff(np.concatenate([at, [len(state)]]))
    keep = ~(((what == 0) | (what == 3)) & (size < least))
    if len(keep):
        keep[0] = True
    at, what = at[keep], what[keep]
    new = np.concatenate([[True], what[1:] != what[:-1]])
    return at[new], what[new]


def find_speed(dp: np.ndarray, dm: np.ndarray) -> str:
    """By the idle line: D+ is high between the packets of a full speed device, D- of a low speed one."""
    return "low" if np.count_nonzero((dm > 0) & (dp == 0)) > np.count_nonzero((dp > 0) & (dm == 0)) else "full"


def decode_wire(dp: np.ndarray, dm: np.ndarray, rate_hz: float, speed: str = "auto", t0: float = 0.0) -> dict[str, Any]:
    """Packets and bus events from samples (0 or 1) of the two wires."""
    dp, dm = np.asarray(dp), np.asarray(dm)
    if dp.shape != dm.shape or dp.ndim != 1:
        raise ValueError("D+ and D- need as many samples as each other")
    if len(dp) < 16:
        raise ValueError("too few samples")
    if speed == "auto":
        speed = find_speed(dp, dm)
    if speed not in SPEEDS:
        raise ValueError("the speed is 'low', 'full' or 'auto'")
    bit = rate_hz / SPEEDS[speed]
    if bit < 4:
        raise ValueError(f"{speed} speed needs at least {4 * SPEEDS[speed] / 1e6:g} MS/s, this is {rate_hz / 1e6:g} MS/s")
    at, state = _runs(dp, dm, bit * 0.45)
    ends = np.append(at[1:], len(dp))
    j, k = (1, 2) if speed == "full" else (2, 1)
    packets: list[Packet] = []
    events: list[dict[str, Any]] = []
    bits: list[int] = []
    began = -1
    ones = 0
    wrong: list[str] = []

    def close(last: int) -> None:
        nonlocal bits, began, ones, wrong
        if began >= 0:
            # the sync pattern ends with the first 1; up to seven zeros before it, some may be lost in a hub
            first = bits.index(1) if 1 in bits else -1
            if 3 <= first <= 8:
                body = bits[first + 1:]
                if len(body) % 8 == 1 and not body[-1]:
                    body.pop()                                         # a hub may add one bit before the end (dribble)
                if len(body) % 8:
                    wrong.append(f"{len(body) % 8} bits are left over")
                raw = bytes(sum(b << i for i, b in enumerate(body[n:n + 8])) for n in range(0, len(body) - 7, 8))
                packets.append(packet(raw, t0 + began / rate_hz, t0 + last / rate_hz, wrong))
            elif len(bits) > 8:
                packets.append(Packet(t0 + began / rate_hz, t0 + last / rate_hz, "?", errors=["starts without the sync pattern"]))
        bits, began, ones, wrong = [], -1, 0, []

    cut = True                                                      # the capture may begin inside a packet
    for start, end, s in zip(at.tolist(), ends.tolist(), state.tolist()):
        n = int(round((end - start) / bit))
        if s in (0, 3):
            if s == 0:
                if (end - start) / rate_hz >= 2.5e-6:
                    close(start)
                    events.append({"t": t0 + start / rate_hz, "kind": "reset", "text": f"Bus reset or unplugged, {(end - start) / rate_hz * 1e3:.3g} ms" + (" and longer" if end == len(dp) else "")})
                else:
                    close(end)
            else:
                wrong.append("both wires are high")
            cut = False
            continue
        if began < 0:
            if s == k and not cut:
                began = start
            elif s == j and n > 8:
                cut = False
            if began < 0:
                continue
        if s == j and n > 9:                                          # idle: the end of the packet was not seen
            wrong.append("ends without its end mark")
            close(start)
            continue
        for i in range(max(n, 1)):
            one = i > 0
            if ones == 6:
                ones = 0
                if one:
                    wrong.append("bit stuffing is wrong")
                else:
                    continue                                           # the stuffed zero
            bits.append(int(one))
            ones = ones + 1 if one else 0
    return {"speed": speed, "packets": packets, "events": events, "samples_per_bit": bit, "duration": len(dp) / rate_hz}


# -- transactions ------------------------------------------------------------------------------------------------------------------------
def transactions(packets: Iterable[Packet]) -> list[dict[str, Any]]:
    """Token, data and handshake that belong together. SOFs are left out."""
    out: list[dict[str, Any]] = []
    now: dict[str, Any] | None = None

    def close() -> None:
        nonlocal now
        if now:
            if now["shake"] is None and now["errors"] == [] and (now["data"] is not None or now["token"] != "IN"):
                now["errors"].append("no answer")                      # right for isochronous endpoints: see transfers.py
            elif now["token"] == "IN" and now["data"] is None and now["shake"] is None:
                now["errors"].append("the device does not answer")
            out.append(now)
        now = None

    for p in packets:
        if p.pid == "SOF":
            if now:
                close()
            continue
        if p.pid in TOKENS:
            close()
            now = {"t": p.t, "end": p.end, "addr": p.addr, "ep": p.ep, "token": p.pid, "toggle": None, "data": None, "shake": None, "errors": list(p.errors)}
        elif now is None:
            if p.pid not in ("PRE", "SPLIT"):
                out.append({"t": p.t, "end": p.end, "addr": None, "ep": None, "token": p.pid, "toggle": None, "data": p.data or None, "shake": None, "errors": [*p.errors, "no token before it"]})
        elif p.pid in DATAS:
            now.update(end=p.end, toggle=p.pid, data=p.data)
            now["errors"] += p.errors
        elif p.pid in SHAKES:
            now.update(end=p.end, shake=p.pid)
            now["errors"] += p.errors
            close()
        else:
            now["end"] = p.end
            now["errors"] += p.errors or [f"{p.pid} in between"]
    close()
    return out


def piece(got: dict[str, Any], t0: float = 0.0) -> list[dict[str, Any]]:
    """The transfers of a short look at the bus (``decode_wire`` from *t0* on): what its edges cut off is not seen, and is no mistake."""
    packets = got["packets"]
    n = next((i for i, p in enumerate(packets) if p.pid in TOKENS or p.pid == "SOF"), len(packets))
    rows = transactions(packets[n:])
    longest = (700 if got["speed"] == "full" else 150) / SPEEDS[got["speed"]]                      # the longest data packet, and the wait for it
    if rows and rows[-1]["shake"] is None and t0 + got["duration"] - rows[-1]["end"] < longest:
        rows.pop()
    return urbs(rows, part=True)


def urbs(rows: list[dict[str, Any]], bus: int = 0, part: bool = False) -> list[dict[str, Any]]:
    """Transactions as transfers, in the form the capture of a computer has (``transfers.py`` reads both). *part*: a short look, so a
    control transfer may have begun before it or go on after it."""
    out: list[dict[str, Any]] = []
    control: dict[tuple[int, int], dict[str, Any]] = {}
    waits: dict[tuple[int, int, str], int] = {}
    last: dict[tuple[int, int, str], str] = {}

    def row(r: dict[str, Any], **more: Any) -> dict[str, Any]:
        return {"t": r["t"], "end": r["end"], "bus": bus, "dev": r["addr"], "ep": r["ep"], "in": r["token"] == "IN", "type": None, "setup": None, "data": r["data"] or b"", "length": len(r["data"] or b""),
                "status": 0, "error": "; ".join(dict.fromkeys(r["errors"])), "naks": 0, "packets": 1, **more}

    for r in rows:
        if r["addr"] is None:
            out.append(row(r, dev=None, ep=None))
            continue
        key, way = (r["addr"], r["ep"]), (r["addr"], r["ep"], r["token"])
        if r["shake"] == "NAK":
            waits[way] = waits.get(way, 0) + 1
            continue
        naks = waits.pop(way, 0)
        repeated = r["toggle"] is not None and r["token"] != "SETUP" and last.get(way) == r["toggle"] and r["shake"] == "ACK"
        if r["shake"] == "ACK" and r["toggle"]:
            last[way] = r["toggle"]
        stall = r["shake"] == "STALL"
        if r["token"] == "SETUP":
            if key in control:
                control[key]["error"] = control[key]["error"] or "ends before its status stage"
                out.append(control.pop(key))
            last[r["addr"], r["ep"], "IN"] = last[r["addr"], r["ep"], "OUT"] = "DATA0"          # its data starts with DATA1
            s = r["data"] or b""
            now = row(r, type="control", setup=s if len(s) == 8 else None, data=b"", length=0, naks=naks)
            if len(s) == 8:
                now["in"] = bool(s[0] & 0x80)
                now["asked"] = int.from_bytes(s[6:8], "little")
                control[key] = now
            else:
                now["error"] = now["error"] or "the setup packet has no 8 bytes"
                out.append(now)
            continue
        if key in control:
            c = control[key]
            c["end"], c["naks"], c["packets"] = r["end"], c["naks"] + naks, c["packets"] + 1
            c["error"] = c["error"] or "; ".join(dict.fromkeys(r["errors"]))
            data_stage = (r["token"] == "IN") == c["in"] and c["asked"] > 0
            if stall:
                c["status"], c["error"] = -32, "STALL: the device refuses this request"
                out.append(control.pop(key))
            elif data_stage and not r["errors"]:
                if not repeated:
                    c["data"] += r["data"] or b""
                    c["length"] = len(c["data"])
            elif not data_stage and r["shake"] == "ACK":
                out.append(control.pop(key))
            continue
        now = row(r, naks=naks)
        if stall:
            now["status"], now["error"] = -32, "STALL: the endpoint has stopped"
            if part and r["ep"] == 0:
                now.update(error="STALL: the device refuses a request that began before this piece", part=True)
        elif repeated:
            now["error"] = now["error"] or f"{r['toggle']} twice in a row: sent again, or the toggles have lost step"
        out.append(now)
    for c in control.values():
        if part and not c["error"]:
            c["part"] = True
        c["error"] = c["error"] or ("goes on after this piece" if part else "the capture ends before its status stage")
        out.append(c)
    for (addr, ep, token), n in waits.items():
        out.append({"t": rows[-1]["t"], "end": rows[-1]["end"], "bus": bus, "dev": addr, "ep": ep, "in": token == "IN", "type": None, "setup": None, "data": b"", "length": 0, "status": 0, "error": "", "naks": n, "packets": 0})
    return sorted(out, key=lambda q: q["t"])


# -- the other way: to make up a wire ----------------------------------------------------------------------------------------------------
def token(pid: str, addr: int, ep: int) -> bytes:
    v = addr | ep << 7
    v |= crc5(v) << 11
    return bytes([_pid(pid), v & 255, v >> 8])


def sof(frame: int) -> bytes:
    v = frame | crc5(frame) << 11
    return bytes([_pid("SOF"), v & 255, v >> 8])


def data(pid: str, payload: bytes) -> bytes:
    return bytes([_pid(pid)]) + payload + crc16(payload).to_bytes(2, "little")


def shake(pid: str) -> bytes:
    return bytes([_pid(pid)])


def _pid(name: str) -> int:
    v = next(k for k, n in PIDS.items() if n == name)
    return v | (~v & 15) << 4


def encode_wire(parts: Iterable[bytes | float], rate_hz: float, speed: str = "full", jitter: float = 0.0, seed: int = 1) -> tuple[np.ndarray, np.ndarray]:
    """Samples of D+ and D-: packets (bytes) and pauses (seconds; a negative one is a reset). *jitter* moves the edges, in bits."""
    f, rng = SPEEDS[speed], np.random.default_rng(seed)
    line: list[tuple[str, float]] = [("J", 20 / f)]
    for part in parts:
        if not isinstance(part, bytes):
            line.append(("0" if part < 0 else "J", abs(part)))
            continue
        bits = [0] * 7 + [1] + [b >> i & 1 for b in part for i in range(8)]
        out, ones = [], 0
        for b in bits:
            out.append(b)
            ones = ones + 1 if b else 0
            if ones == 6:
                out.append(0)
                ones = 0
        now = "J"
        for b in out:
            now = now if b else "K" if now == "J" else "J"
            line.append((now, 1 / f))
        line += [("0", 2 / f), ("J", 3 / f)]
    t = np.cumsum([w for _, w in line])
    t[:-1] += rng.uniform(-jitter, jitter, len(t) - 1) / f
    ends = np.round(t * rate_hz).astype(int)
    dp, dm = np.zeros(ends[-1], np.uint8), np.zeros(ends[-1], np.uint8)
    high = {"J": dp, "K": dm} if speed == "full" else {"J": dm, "K": dp}
    start = 0
    for (s, _), end in zip(line, ends.tolist()):
        if s != "0":
            high[s][start:end] = 1
        start = max(start, end)
    return dp, dm
