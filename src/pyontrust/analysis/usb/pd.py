"""USB-C Power Delivery from the voltage of the CC line: marks at 300 kbit/s, symbols, messages, and what was agreed.

Passive: nothing is sent. The voltage of VBUS beside it shows whether the source did what it promised.
"""
from __future__ import annotations

import binascii
from dataclasses import dataclass, field
from typing import Any, Iterable

import numpy as np

BIT_RATE = 300e3                                               # 270 to 330 kbit/s are allowed
THRESHOLD, HYSTERESIS = 0.55, 0.15                             # V: the line swings from 0 to 1.125 V
CODES = {0b11110: 0, 0b01001: 1, 0b10100: 2, 0b10101: 3, 0b01010: 4, 0b01011: 5, 0b01110: 6, 0b01111: 7, 0b10010: 8, 0b10011: 9, 0b10110: 10, 0b10111: 11, 0b11010: 12, 0b11011: 13, 0b11100: 14, 0b11101: 15}
NIBBLES = {v: k for k, v in CODES.items()}
SYNC1, SYNC2, SYNC3, RST1, RST2, EOP = 0b11000, 0b10001, 0b00110, 0b00111, 0b11001, 0b01101
ORDERED = {"SOP": (SYNC1, SYNC1, SYNC1, SYNC2), "SOP'": (SYNC1, SYNC1, SYNC3, SYNC3), "SOP''": (SYNC1, SYNC3, SYNC1, SYNC3), "SOP' debug": (SYNC1, RST2, RST2, SYNC3), "SOP'' debug": (SYNC1, RST2, SYNC3, SYNC2),
           "Hard Reset": (RST1, RST1, RST1, RST2), "Cable Reset": (RST1, SYNC1, RST1, SYNC3)}
CONTROL = {1: "GoodCRC", 2: "GotoMin", 3: "Accept", 4: "Reject", 5: "Ping", 6: "PS_RDY", 7: "Get_Source_Cap", 8: "Get_Sink_Cap", 9: "DR_Swap", 10: "PR_Swap", 11: "VCONN_Swap", 12: "Wait", 13: "Soft_Reset", 14: "Data_Reset",
           15: "Data_Reset_Complete", 16: "Not_Supported", 17: "Get_Source_Cap_Extended", 18: "Get_Status", 19: "FR_Swap", 20: "Get_PPS_Status", 21: "Get_Country_Codes", 22: "Get_Sink_Cap_Extended", 23: "Get_Source_Info", 24: "Get_Revision"}
DATA = {1: "Source_Capabilities", 2: "Request", 3: "BIST", 4: "Sink_Capabilities", 5: "Battery_Status", 6: "Alert", 7: "Get_Country_Info", 8: "Enter_USB", 9: "EPR_Request", 10: "EPR_Mode", 11: "Source_Info", 12: "Revision", 15: "Vendor_Defined"}
EXTENDED = {1: "Source_Capabilities_Extended", 2: "Status", 3: "Get_Battery_Cap", 4: "Get_Battery_Status", 5: "Battery_Capabilities", 6: "Get_Manufacturer_Info", 7: "Manufacturer_Info", 8: "Security_Request", 9: "Security_Response",
            10: "Firmware_Update_Request", 11: "Firmware_Update_Response", 12: "PPS_Status", 13: "Country_Info", 14: "Country_Codes", 15: "Sink_Capabilities_Extended", 16: "Extended_Control", 17: "EPR_Source_Capabilities",
            18: "EPR_Sink_Capabilities", 30: "Vendor_Defined_Extended"}
MEANS = {"GoodCRC": "received", "Accept": "yes, I will", "Reject": "no", "Wait": "not now", "PS_RDY": "the supply has reached what was agreed", "Get_Source_Cap": "what can you supply?", "Get_Sink_Cap": "what do you need?",
         "DR_Swap": "let us change host and device", "PR_Swap": "let us change who supplies", "VCONN_Swap": "let us change who feeds the cable", "Soft_Reset": "start the talk again", "Not_Supported": "I do not know this message", "Ping": "still here"}
VDM = {1: "Discover Identity", 2: "Discover SVIDs", 3: "Discover Modes", 4: "Enter Mode", 5: "Exit Mode", 6: "Attention", 16: "DisplayPort Status", 17: "DisplayPort Configure"}
SVIDS = {0xFF00: "Power Delivery", 0xFF01: "DisplayPort", 0x8087: "Thunderbolt", 0x05AC: "Apple", 0x04E8: "Samsung"}


@dataclass
class Message:
    t: float
    end: float
    sop: str
    header: int | None = None
    body: bytes = b""                                            # the data objects, or the extended header and its data
    rate: float = 0.0                                            # bit/s
    errors: list[str] = field(default_factory=list)

    @property
    def number(self) -> int:
        return (self.header or 0) >> 9 & 7

    @property
    def objects(self) -> list[int]:
        return [int.from_bytes(self.body[i:i + 4], "little") for i in range(0, len(self.body) - 3, 4)]

    @property
    def extended(self) -> bool:
        return bool((self.header or 0) >> 15 & 1)

    @property
    def name(self) -> str:
        if self.header is None:
            return self.sop if "Reset" in self.sop else "?"
        kind, count = self.header & 31, self.header >> 12 & 7
        return (EXTENDED if self.extended else DATA if count else CONTROL).get(kind, f"reserved ({kind})")


# -- from the voltage to messages --------------------------------------------------------------------------------------------------------
FINE, REACH = 4, 8                                                # points made of each sample, and the samples to each side that they come from
_SINC = np.sinc(np.arange(-REACH * FINE, REACH * FINE + 1) / FINE) * np.hanning(2 * REACH * FINE + 3)[1:-1]


def finer(volts: np.ndarray) -> np.ndarray:
    """The line between the samples: it changes at most 660,000 times a second, so 1 MS/s hold all of it, but too few points to time it.
    The first and the last ``REACH`` samples only help, and are not in the answer."""
    between = np.zeros(len(volts) * FINE)
    between[::FINE] = volts
    return np.convolve(between, _SINC, "valid")


class Listener:
    """Takes samples piece by piece and gives the messages that are complete."""

    def __init__(self, rate_hz: float, threshold: float = THRESHOLD) -> None:
        if rate_hz < 0.99e6:
            raise ValueError(f"the CC line needs at least 1 MS/s, this is {rate_hz / 1e6:g} MS/s")
        self.coarse = rate_hz < 1.9e6
        self.held: np.ndarray | None = None                        # the last samples, which the next ones need
        self.rate, self.level = rate_hz * (FINE if self.coarse else 1), threshold
        self.high = False
        self.seen = 0                                              # samples so far
        self.edges = np.empty(0)
        self.last = 0.0

    def feed(self, volts: np.ndarray, done: bool = False) -> list[Message]:
        v = np.asarray(volts, float)
        if self.coarse and (len(v) or done and self.held is not None):
            if self.held is None:
                self.held = np.full(REACH, v[0])
            v = np.concatenate([self.held, v, np.full(REACH, v[-1] if len(v) else self.held[-1])[:REACH * done]])
            self.held = v[-2 * REACH:]
            v = finer(v) if len(v) > 2 * REACH else v[:0]
        if len(v):
            mark = np.where(v > self.level + HYSTERESIS, 1, np.where(v < self.level - HYSTERESIS, 0, -1))
            if self.seen == 0:
                self.high = bool(v[0] > self.level)
            known = np.flatnonzero(mark >= 0)
            states = mark[known]
            before = np.concatenate([[int(self.high)], states[:-1]])
            at = known[states != before]
            if len(at):                                                # where the line crosses the middle, between two samples
                a = np.maximum(at - 1, 0)
                rise = v[at] - v[a]
                part = np.where(np.abs(rise) > 1e-9, (self.level - v[a]) / np.where(np.abs(rise) > 1e-9, rise, 1), 1.0)
                self.edges = np.concatenate([self.edges, self.seen + a + np.clip(part, -2, 1)])
            if len(states):
                self.high = bool(states[-1])
            self.seen += len(v)
        if not len(self.edges):
            return []
        quiet = 5 * self.rate / BIT_RATE                               # longer than that without a change: the message is over
        gaps = np.flatnonzero(np.diff(self.edges) > quiet)
        cuts = [0, *(gaps + 1).tolist()]
        if done or self.seen - self.edges[-1] > quiet:
            cuts.append(len(self.edges))
        out = [m for a, b in zip(cuts, cuts[1:]) if (m := self._burst(self.edges[a:b])) is not None]
        self.edges = self.edges[cuts[-1]:]
        return out

    def _burst(self, e: np.ndarray) -> Message | None:
        if len(e) < 40:                                                # plugging in, or noise
            return None
        steps = np.diff(e)
        unit = self.rate / BIT_RATE
        near = steps[(steps > 0.35 * unit) & (steps < 1.3 * unit)]
        if len(near) < 0.8 * len(steps):
            return None
        short, long = near[near < 0.75 * unit], near[near >= 0.75 * unit]
        if len(short) < 8 or len(long) < 8:
            return None
        # rises and falls are not equally fast, so a mark's length is wrong by turns; over two halves it is right
        bit = float((short.mean() * 2 + long.mean()) / 2)
        bits: list[int] = []
        i, n = 0, len(steps)
        bad = 0
        while i < n:
            if steps[i] > 0.75 * bit:
                bits.append(0)
                i += 1
            elif i + 1 < n and steps[i + 1] <= 0.8 * bit:
                bits.append(1)
                i += 2
            elif i + 1 >= n:
                break
            else:
                bad += 1                                                # one half alone: out of step, or in the preamble
                i += 1
        m = _frame(bits)
        if m is None:
            return None
        m.t, m.end, m.rate = float(e[0]) / self.rate, float(e[-1]) / self.rate, self.rate / bit
        if bad > 1:
            m.errors.append(f"{bad} marks have a wrong length")
        if not 270e3 <= m.rate <= 330e3:
            m.errors.append(f"{m.rate / 1e3:.0f} kbit/s is outside 270 to 330")
        return m


def _frame(bits: list[int]) -> Message | None:
    """Finds the start behind the preamble; three of its four symbols are enough, as the standard says."""
    codes = [sum(b << k for k, b in enumerate(bits[i:i + 5])) for i in range(len(bits) - 4)]              # the symbol that would begin at each bit
    for at in range(0, min(len(codes) - 15, 120)):
        four = tuple(codes[at + 5 * k] for k in range(4))
        name = next((n for n, w in ORDERED.items() if four == w), None) or (next((n for n, w in ORDERED.items() if sum(a == b for a, b in zip(four, w)) == 3), None) if at > 40 else None)
        if name:
            break
    else:
        return Message(0, 0, "?", errors=["no start was found"]) if len(bits) > 80 else None
    m = Message(0, 0, name)
    if "Reset" in name:
        return m
    symbols = codes[at + 20::5]
    if EOP not in symbols:
        m.errors.append("the end mark is missing")
    else:
        symbols = symbols[:symbols.index(EOP)]
    if any(s not in CODES for s in symbols):
        m.errors.append("symbols that do not exist")
        symbols = symbols[:next(i for i, s in enumerate(symbols) if s not in CODES)]
    raw = bytes(CODES[a] | CODES[b] << 4 for a, b in zip(symbols[::2], symbols[1::2]))
    if len(raw) < 6:
        m.errors.append("too short")
        return m
    if binascii.crc32(raw[:-4]) != int.from_bytes(raw[-4:], "little"):
        m.errors.append("CRC is wrong")
    m.header, m.body = int.from_bytes(raw[:2], "little"), raw[2:-4]
    if not m.extended and len(m.body) != 4 * (m.header >> 12 & 7):
        m.errors.append(f"{len(m.body)} bytes instead of {4 * (m.header >> 12 & 7)}")
    return m


def cc_state(volts: float) -> str:
    """What the resting CC voltage says (with the 5.1 kΩ of a device at the other end)."""
    if volts < 0.2:
        return "nothing connected, or the other CC wire"
    if volts < 0.66:
        return "5 V, usual USB current"
    if volts < 1.23:
        return "5 V, 1.5 A"
    if volts < 2.6:
        return "5 V, 3 A"
    return "open: a source without a device"


# -- what they say -----------------------------------------------------------------------------------------------------------------------
def _v(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".") + " V"


def _a(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".") + " A"


def supply(o: int, sink: bool = False) -> dict[str, Any]:
    """One power data object: what a source offers, or what a sink needs."""
    kind = o >> 30
    if kind == 0:
        v, i = (o >> 10 & 1023) * 0.05, (o & 1023) * 0.01
        flags = [t for bit, t in ((29, "can change roles"), (28, "needs more than 5 V" if sink else "saves power in suspend"), (27, "own supply"), (26, "USB data"), (25, "can change host and device"), (23, "" if sink else "more than 100 W")) if o >> bit & 1 and t]
        return {"kind": "fixed", "v": v, "a": i, "w": v * i, "text": f"{_v(v)}, {_a(i)}", "flags": flags}
    if kind == 1:
        high, low, w = (o >> 20 & 1023) * 0.05, (o >> 10 & 1023) * 0.05, (o & 1023) * 0.25
        return {"kind": "battery", "v": high, "low": low, "w": w, "text": f"{_v(low)} to {_v(high)}, {w:g} W", "flags": ["battery"]}
    if kind == 2:
        high, low, i = (o >> 20 & 1023) * 0.05, (o >> 10 & 1023) * 0.05, (o & 1023) * 0.01
        return {"kind": "variable", "v": high, "low": low, "a": i, "w": high * i, "text": f"{_v(low)} to {_v(high)}, {_a(i)}", "flags": ["not regulated"]}
    sub = o >> 28 & 3
    if sub == 0:
        high, low, i = (o >> 17 & 255) * 0.1, (o >> 8 & 255) * 0.1, (o & 127) * 0.05
        return {"kind": "pps", "v": high, "low": low, "a": i, "w": high * i, "text": f"{_v(low)} to {_v(high)}, {_a(i)}", "flags": ["programmable (PPS)", *(["limited by its power"] if o >> 27 & 1 else [])]}
    if sub == 1:
        high, low, w = (o >> 17 & 511) * 0.1, (o >> 8 & 255) * 0.1, float(o & 255)
        return {"kind": "avs", "v": high, "low": low, "w": w, "text": f"{_v(low)} to {_v(high)}, {w:g} W", "flags": ["adjustable (EPR AVS)"]}
    if sub == 2:
        i15, i20 = (o >> 10 & 1023) * 0.01, (o & 1023) * 0.01
        return {"kind": "spr avs", "v": 20.0 if i20 else 15.0, "low": 9.0, "a": max(i15, i20), "w": max(15 * i15, 20 * i20), "text": f"9 V to {'20' if i20 else '15'} V, {_a(i15)}" + (f" ({_a(i20)} above 15 V)" if i20 else ""), "flags": ["adjustable (AVS)"]}
    return {"kind": "?", "v": 0.0, "w": 0.0, "text": f"{o:08X}h", "flags": []}


def request(o: int, offers: list[int]) -> dict[str, Any]:
    """A request read with the offer that it points at."""
    place = o >> 28
    out: dict[str, Any] = {"place": place, "mismatch": bool(o >> 26 & 1), "offer": None, "v": None, "a": None, "problems": []}
    if not 1 <= place <= len(offers) or not offers[place - 1]:
        out["text"] = f"offer {place}"
        if offers:
            out["problems"].append(f"asks for offer {place}, which does not exist")
        return out
    s = supply(offers[place - 1])
    out["offer"] = s
    if s["kind"] in ("pps", "avs", "spr avs"):
        out["v"], out["a"] = (o >> 9 & 4095) * (0.02 if s["kind"] == "pps" else 0.025), (o & 127) * 0.05
        if not s["low"] - 0.01 <= out["v"] <= s["v"] + 0.01:
            out["problems"].append(f"asks for {_v(out['v'])}, offered are {_v(s['low'])} to {_v(s['v'])}")
    elif s["kind"] == "battery":
        out["v"], out["w"] = s["v"], (o >> 10 & 1023) * 0.25
        out["text"] = f"offer {place}: {out['w']:g} W"
        return out
    else:
        out["v"], out["a"], out["max"] = s["v"], (o >> 10 & 1023) * 0.01, (o & 1023) * 0.01
    if s.get("a") and out["a"] > s["a"] + 0.001:
        out["problems"].append(f"asks for {_a(out['a'])}, offered are {_a(s['a'])}")
    out["text"] = f"offer {place}: {_v(out['v'])}, {_a(out['a'])}"
    return out


def vendor(objects: list[int]) -> tuple[str, list[str]]:
    h = objects[0]
    svid, who = h >> 16, SVIDS.get(h >> 16, f"{h >> 16:04X}h")
    if not h >> 15 & 1:
        return f"{who}, own message", [f"{o:08X}h" for o in objects[1:]]
    kind, cmd = ("asks", "answers", "refuses", "busy")[h >> 6 & 3], h & 31
    parts: list[str] = []
    if cmd == 1 and h >> 6 & 3 == 1 and len(objects) > 1:
        product = objects[1] >> 27 & 7
        parts.append(f"Vendor {objects[1] & 0xFFFF:04X}h" + (f", product {objects[3] >> 16:04X}h" if len(objects) > 3 else ""))
        if product in (3, 4) and len(objects) > 4:
            c = objects[4]
            parts.append(f"{'Active' if product == 4 else 'Passive'} cable, {({1: '3 A', 2: '5 A'}).get(c >> 5 & 3, 'usual current')}, up to {(20, 30, 40, 50)[c >> 9 & 3]} V, "
                         + ("USB 2.0 only", "5 Gbit/s a lane", "10 Gbit/s a lane", "20 Gbit/s a lane", "40 Gbit/s a lane", "?", "?", "?")[c & 7])
        elif product:
            parts.append({1: "Hub", 2: "Peripheral", 5: "Alternate mode adapter", 6: "Powered by VCONN"}.get(product, "Product"))
    elif cmd == 2 and h >> 6 & 3 == 1:
        parts += [SVIDS.get(s, f"{s:04X}h") for o in objects[1:] for s in (o >> 16, o & 0xFFFF) if s]
    else:
        parts += [f"{o:08X}h" for o in objects[1:]]
    return f"{who}: {kind}, {VDM.get(cmd, f'command {cmd}')}" + (f" {h >> 8 & 7}" if cmd in (4, 5, 6, 16, 17) else ""), parts


def analyse(messages: Iterable[Message], vbus: tuple[np.ndarray, float] | None = None) -> dict[str, Any]:
    """The talk in words, the contract, and what is wrong. ``vbus``: samples in V and their rate."""
    all_, out = list(messages), []
    offers: list[int] = []
    contract: dict[str, Any] | None = None
    asked: dict[str, Any] | None = None
    accepted = 0.0
    found: list[dict[str, Any]] = []
    needs: list[dict[str, Any]] = []
    cable = ""
    say = lambda t, text, level="bad": found.append({"t": t, "text": text, "level": level})                       # noqa: E731

    def volt(t: float, width: float = 1e-3) -> float | None:
        if vbus is None:
            return None
        part = vbus[0][max(0, int(t * vbus[1])):int((t + width) * vbus[1]) + 1]
        return float(np.median(part)) if len(part) else None

    for i, m in enumerate(all_):
        h, name = m.header or 0, m.name
        source = bool(h >> 8 & 1)
        who = "" if m.header is None else ("cable" if source else "port") if m.sop != "SOP" else "source" if source else "sink"
        r: dict[str, Any] = {"n": i, "t": m.t, "end": m.end, "sop": m.sop, "who": who, "name": name, "id": m.number if m.header is not None else None, "text": MEANS.get(name, ""), "parts": [], "errors": list(m.errors), "rate": m.rate,
                             "revision": ("1.0", "2.0", "3.x", "?")[h >> 6 & 3] if m.header is not None else "", "vbus": volt(m.t), "raw": (h.to_bytes(2, "little") + m.body).hex(" ").upper() if m.header is not None else "", "ack": name == "GoodCRC"}
        out.append(r)
        if m.errors:
            say(m.t, f"{name if name != '?' else 'A message'}: {', '.join(m.errors)}")
        if m.header is None:
            if "Hard" in m.sop:
                r["text"] = "everything back to 5 V, start anew"
                say(m.t, "Hard Reset: one side gave up, VBUS goes off and comes back at 5 V")
                offers, contract, asked = [], None, None
            continue
        if any("CRC" in e or "symbols" in e or "short" in e for e in m.errors):
            continue
        if not r["ack"]:                                                                        # everybody answers with GoodCRC within 1.1 ms
            after = next((q for q in all_[i + 1:i + 3] if q.header is not None and q.sop == m.sop), None)
            if (after is None or after.name != "GoodCRC" or after.number != m.number or after.t - m.end > 1.5e-3) and (i + 1 < len(all_) or vbus is not None and len(vbus[0]) / vbus[1] - m.end > 2e-3):
                r["errors"].append("no GoodCRC")
                again = after is not None and after.name == name and after.number == m.number
                say(m.t, f"{name} from the {who} is not confirmed" + (": it is sent again" if again else ""), "note" if again else "bad")
        if name in ("Source_Capabilities", "Sink_Capabilities") and not m.extended:
            listed = [supply(o, name.startswith("Sink")) for o in m.objects]
            r["parts"] = [f"{k}. {s['text']}" + (f" ({', '.join(s['flags'])})" if s["flags"] else "") for k, s in enumerate(listed, 1)]
            r["text"] = f"up to {max((s['w'] for s in listed), default=0):.0f} W" if name.startswith("Source") else "what it needs"
            if name.startswith("Source"):
                if offers and offers != m.objects:
                    say(m.t, "The source changed its offer", "note")
                offers = m.objects
                if any((s.get("a") or 0) > 3 for s in listed) and not cable:
                    r["parts"].append("More than 3 A is offered only through a cable that says it can carry it")
            else:
                needs = listed
        elif name in ("Request", "EPR_Request") and m.objects:
            asked = request(m.objects[0], offers)
            r["text"], r["parts"] = asked["text"], [*asked["problems"], *(["It would need more than is offered"] if asked["mismatch"] else [])]
            for p in asked["problems"]:
                say(m.t, f"The sink {p}")
            if asked["mismatch"]:
                say(m.t, "Capability mismatch: the sink takes this offer but needs more", "note")
            before = next((q for q in reversed(all_[:i]) if q.name in ("Source_Capabilities",)), None)
            if before is not None and 0.030 < m.t - before.end < 1:
                say(m.t, f"The request comes {(m.t - before.end) * 1e3:.0f} ms after the offer; the source waits 24 to 30 ms")
        elif name == "Accept" and asked:
            accepted = m.end
        elif name in ("Reject", "Wait") and asked:
            say(m.t, f"The source answers the request with {name}")
            asked = None
        elif name == "PS_RDY" and asked and source:
            contract = {**{k: asked[k] for k in ("place", "v", "a", "text", "mismatch")}, "w": asked.get("w") or (asked["v"] or 0) * (asked["a"] or 0), "t": m.t, "measured": volt(m.end + 5e-4, 5e-3), "took_ms": (m.t - accepted) * 1e3 if accepted else None}
            if contract["took_ms"] and contract["took_ms"] > 550:
                say(m.t, f"The source took {contract['took_ms']:.0f} ms to change the voltage; 550 ms are allowed")
            if contract["measured"] is not None and contract["v"] and abs(contract["measured"] - contract["v"]) > 0.05 * contract["v"] + 0.1:
                say(m.t, f"{_v(contract['v'])} are agreed, but VBUS is at {_v(contract['measured'])}")
            asked = None
        elif name == "Vendor_Defined" and m.objects:
            r["text"], r["parts"] = vendor(m.objects)
            if m.sop == "SOP'" and any("cable" in q for q in r["parts"]):
                cable = next(q for q in r["parts"] if "cable" in q)
        elif name == "Soft_Reset":
            say(m.t, f"Soft Reset by the {who}: the two lost step", "note")
        elif name == "Not_Supported":
            say(m.t, f"The {who} does not know the message before", "note")
        elif m.extended and len(m.body) >= 2:
            r["text"] = f"{int.from_bytes(m.body[:2], 'little') & 511} bytes"
    if offers and not contract and not any("Reset" in m.sop for m in all_) and not any(m.name == "Request" for m in all_):
        say(all_[-1].t, "The source offers, but no sink asks: a device without Power Delivery, or one that is off")
    if contract and (contract["a"] or 0) > 3 and not cable:
        say(contract["t"], "More than 3 A was agreed, but no cable marked for 5 A was seen in this capture", "note")
    return {"messages": out, "offers": [supply(o) for o in offers], "needs": needs, "contract": contract, "cable": cable, "findings": found}


# -- the other way: to make up a line ----------------------------------------------------------------------------------------------------
def header(kind: int, count: int = 0, number: int = 0, source: bool = False, host: bool = False, revision: int = 2) -> int:
    return kind | host << 5 | revision << 6 | source << 8 | number << 9 | count << 12


def bits(head: int | None, objects: Iterable[int] = (), sop: str = "SOP") -> list[int]:
    symbols = list(ORDERED[sop])
    if head is not None:
        raw = head.to_bytes(2, "little") + b"".join(o.to_bytes(4, "little") for o in objects)
        raw += binascii.crc32(raw).to_bytes(4, "little")
        symbols += [NIBBLES[n] for b in raw for n in (b & 15, b >> 4)] + [EOP]
    return [0, 1] * 32 + [s >> i & 1 for s in symbols for i in range(5)]


def wave(parts: Iterable[list[int] | tuple[float, float]], rate_hz: float, rest: float = 0.92, bit_rate: float = BIT_RATE, noise: float = 0.02, seed: int = 1) -> tuple[np.ndarray, np.ndarray]:
    """CC and VBUS: messages (lists of bits) and pauses (seconds, VBUS at the end of it)."""
    rng = np.random.default_rng(seed)
    cc: list[np.ndarray] = []
    vbus: list[np.ndarray] = []
    level, left = 5.0, 0.0
    half = rate_hz / bit_rate / 2
    for part in parts:
        if isinstance(part, tuple):
            n = int(part[0] * rate_hz)
            cc.append(np.full(n, rest))
            ramp = min(n, int(0.02 * rate_hz))
            vbus.append(np.concatenate([np.linspace(level, part[1], ramp), np.full(n - ramp, part[1])]))
            level = part[1]
            continue
        now, marks = 0, []
        for b in part:
            now ^= 1
            marks.append(now)
            if b:
                now ^= 1
            marks.append(now)
        marks += [0] if now else []
        size = int(np.ceil(len(marks) * half))
        at = np.minimum(((np.arange(size) + left) / half).astype(int), len(marks) - 1)
        cc.append(np.array(marks)[at] * 1.12)
        vbus.append(np.full(size, level))
    line, bus = np.concatenate(cc), np.concatenate(vbus)
    soft = np.exp(-np.arange(max(8, int(2.5e-6 * rate_hz))) / (0.35e-6 * rate_hz))                                       # edges of about 0.8 µs
    line = np.convolve(line, soft / soft.sum())[:len(line)]
    return line + rng.normal(0, noise, len(line)), bus + rng.normal(0, 0.02, len(bus))
