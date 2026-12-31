"""USB descriptors, standard and class requests in words."""
from __future__ import annotations

from typing import Any

CLASSES = {0x00: "defined by its interfaces", 0x01: "audio", 0x02: "communications (CDC)", 0x03: "HID", 0x05: "physical", 0x06: "still image", 0x07: "printer", 0x08: "mass storage",
           0x09: "hub", 0x0A: "CDC data", 0x0B: "smart card", 0x0D: "content security", 0x0E: "video", 0x0F: "health", 0x10: "audio/video", 0x11: "billboard", 0x12: "USB-C bridge",
           0xDC: "diagnostic", 0xE0: "wireless", 0xEF: "miscellaneous", 0xFE: "application specific", 0xFF: "vendor specific"}
TRANSFERS = ("control", "isochronous", "bulk", "interrupt")
TYPES = {1: "device", 2: "configuration", 3: "string", 4: "interface", 5: "endpoint", 6: "device qualifier", 7: "other speed configuration", 8: "interface power", 9: "OTG", 11: "interface association",
         15: "BOS", 16: "device capability", 0x21: "HID", 0x22: "HID report", 0x24: "class interface", 0x25: "class endpoint", 0x29: "hub", 0x2A: "SuperSpeed hub", 0x30: "SuperSpeed endpoint companion"}
REQUESTS = {0: "GET_STATUS", 1: "CLEAR_FEATURE", 3: "SET_FEATURE", 5: "SET_ADDRESS", 6: "GET_DESCRIPTOR", 7: "SET_DESCRIPTOR", 8: "GET_CONFIGURATION", 9: "SET_CONFIGURATION", 10: "GET_INTERFACE",
            11: "SET_INTERFACE", 12: "SYNCH_FRAME", 48: "SET_SEL", 49: "SET_ISOCH_DELAY"}
CLASS_REQUESTS = {0x03: {1: "GET_REPORT", 2: "GET_IDLE", 3: "GET_PROTOCOL", 9: "SET_REPORT", 10: "SET_IDLE", 11: "SET_PROTOCOL"},
                  0x02: {0x00: "SEND_ENCAPSULATED_COMMAND", 0x01: "GET_ENCAPSULATED_RESPONSE", 0x20: "SET_LINE_CODING", 0x21: "GET_LINE_CODING", 0x22: "SET_CONTROL_LINE_STATE", 0x23: "SEND_BREAK"},
                  0x08: {0xFE: "GET_MAX_LUN", 0xFF: "BULK_ONLY_RESET"},
                  0x09: {0: "GET_STATUS", 1: "CLEAR_FEATURE", 3: "SET_FEATURE", 6: "GET_DESCRIPTOR", 7: "SET_DESCRIPTOR"},
                  0xFE: {0: "DFU_DETACH", 1: "DFU_DNLOAD", 2: "DFU_UPLOAD", 3: "DFU_GETSTATUS", 4: "DFU_CLRSTATUS", 5: "DFU_GETSTATE", 6: "DFU_ABORT"}}
HUB_FEATURES = {0: "connection", 1: "enable", 2: "suspend", 3: "over-current", 4: "reset", 8: "power", 9: "low speed", 16: "connection change", 17: "enable change", 18: "suspend change",
                19: "over-current change", 20: "reset change", 22: "indicator"}
SCSI = {0x00: "TEST UNIT READY", 0x03: "REQUEST SENSE", 0x12: "INQUIRY", 0x15: "MODE SELECT(6)", 0x1A: "MODE SENSE(6)", 0x1B: "START STOP UNIT", 0x1E: "PREVENT ALLOW REMOVAL", 0x23: "READ FORMAT CAPACITIES",
        0x25: "READ CAPACITY(10)", 0x28: "READ(10)", 0x2A: "WRITE(10)", 0x2F: "VERIFY(10)", 0x35: "SYNCHRONIZE CACHE", 0x5A: "MODE SENSE(10)", 0x88: "READ(16)", 0x8A: "WRITE(16)", 0x9E: "READ CAPACITY(16)", 0xA0: "REPORT LUNS"}


def _u16(b: bytes, at: int) -> int:
    return int.from_bytes(b[at:at + 2], "little")


def _bcd(v: int) -> str:
    return f"{v >> 8:x}.{v >> 4 & 15:x}{v & 15:x}".removesuffix("0")


def class_name(code: int) -> str:
    return CLASSES.get(code, f"class {code:02X}h")


def split(data: bytes) -> list[bytes]:
    """The descriptors that follow each other in *data*; the last may be cut off."""
    out, at = [], 0
    while at + 2 <= len(data) and data[at] >= 2:
        out.append(data[at:at + data[at]])
        at += data[at]
    return out


def describe(d: bytes, cls: int = 0) -> list[tuple[str, str]]:
    """One descriptor as (name, value) rows; what a cut-off one lacks is left out."""
    kind, n = d[1] if len(d) > 1 else 0, len(d)
    rows: list[tuple[str, str]] = []

    def add(need: int, name: str, value: Any) -> None:
        if n >= need:
            rows.append((name, str(value() if callable(value) else value)))

    if kind == 1:
        add(4, "USB version", lambda: _bcd(_u16(d, 2)))
        add(5, "Class", lambda: class_name(d[4]))
        add(8, "Packet size of endpoint 0", lambda: 2 ** d[7] if d[7] == 9 and _u16(d, 2) >= 0x300 else d[7])
        add(12, "Vendor : product", lambda: f"{_u16(d, 8):04X}:{_u16(d, 10):04X}")
        add(14, "Device version", lambda: _bcd(_u16(d, 12)))
        add(18, "Configurations", lambda: d[17])
    elif kind in (2, 7):
        add(4, "Total length", lambda: f"{_u16(d, 2)} bytes")
        add(5, "Interfaces", lambda: d[4])
        add(6, "Number", lambda: d[5])
        add(8, "Power", lambda: ("own supply" if d[7] & 0x40 else "from the bus") + (", may wake the host" if d[7] & 0x20 else ""))
        add(9, "Current", lambda: f"{d[8] * 2} mA")
    elif kind == 4:
        add(9, "Interface", lambda: f"{d[2]}" + (f", alternative {d[3]}" if d[3] else ""))
        add(9, "Endpoints", lambda: d[4])
        add(9, "Class", lambda: f"{class_name(d[5])}" + (f" ({d[6]:02X}h, {d[7]:02X}h)" if d[6] or d[7] else ""))
    elif kind == 5:
        add(7, "Endpoint", lambda: f"{d[2] & 15} {'IN' if d[2] & 0x80 else 'OUT'}, {TRANSFERS[d[3] & 3]}")
        add(7, "Largest packet", lambda: f"{_u16(d, 4) & 0x7FF} bytes" + (f", {1 + (_u16(d, 4) >> 11 & 3)} per microframe" if _u16(d, 4) >> 11 & 3 else ""))
        add(7, "Interval", lambda: d[6])
    elif kind == 3:
        add(2, "Text", lambda: d[2:].decode("utf-16-le", "replace"))
    elif kind == 6:
        add(4, "USB version", lambda: _bcd(_u16(d, 2)))
        add(8, "Packet size of endpoint 0", lambda: d[7])
    elif kind == 11:
        add(8, "Interfaces", lambda: f"{d[2]} to {d[2] + d[3] - 1}")
        add(8, "Function", lambda: class_name(d[4]))
    elif kind == 15:
        add(5, "Capabilities", lambda: d[4])
    elif kind == 0x21 and cls in (0, 3):
        add(4, "HID version", lambda: _bcd(_u16(d, 2)))
        add(9, "Report descriptor", lambda: f"{_u16(d, 7)} bytes")
    elif kind == 0x29:
        add(3, "Ports", lambda: d[2])
    if not rows:
        rows.append(("Bytes", d.hex(" ").upper()))
    return rows


def named(d: bytes, cls: int = 0) -> dict[str, Any]:
    kind = d[1] if len(d) > 1 else 0
    return {"type": TYPES.get(kind, f"type {kind:02X}h"), "rows": describe(d, cls), "cut": len(d) < (d[0] if d else 2)}


def setup(raw: bytes, cls: int = 0) -> dict[str, Any]:
    """The eight bytes that start a control transfer. *cls* is the class of the interface it goes to, if known."""
    kind, request, value, index, length = raw[0], raw[1], _u16(raw, 2), _u16(raw, 4), _u16(raw, 6)
    group, to = kind >> 5 & 3, ("device", "interface", "endpoint", "other")[min(kind & 31, 3)]
    out: dict[str, Any] = {"in": bool(kind & 0x80), "request": request, "value": value, "index": index, "length": length, "group": ("standard", "class", "vendor", "reserved")[group], "to": to, "descriptor": None}
    place = f" {to} {index & 0xFF:02X}h" if to == "endpoint" else f" {to} {index & 0xFF}" if to == "interface" else f" port {index & 0xFF}" if to == "other" else ""
    if group == 0:
        name = REQUESTS.get(request, f"request {request:02X}h")
        if request in (6, 7):
            what = TYPES.get(value >> 8, f"type {value >> 8:02X}h")
            out["descriptor"] = value >> 8
            text = f"{name} {what}" + (f" {value & 0xFF}" if value & 0xFF or value >> 8 == 3 else "") + (f", up to {length} bytes" if request == 6 else "")
        elif request == 5:
            text = f"{name} {value}"
        elif request == 9:
            text = f"{name} {value}"
        elif request in (1, 3):
            text = f"{name} " + ("halt" if to == "endpoint" and value == 0 else "remote wake-up" if value == 1 else f"{value}") + place
        elif request == 11:
            text = f"{name} interface {index}, alternative {value}"
        else:
            text = name + place
    elif group == 1:
        name = CLASS_REQUESTS.get(cls, {}).get(request) or (CLASS_REQUESTS[9].get(request) if to == "other" else None) or f"class request {request:02X}h"
        text = name + place
        if cls == 9 or to == "other":
            if request in (1, 3):
                text = f"{name} {HUB_FEATURES.get(value, value)}{place}"
        elif cls == 3 and request in (1, 9):
            text = f"{name} {('', 'input', 'output', 'feature')[value >> 8] if value >> 8 < 4 else value >> 8} {value & 0xFF}{place}"
        elif cls == 2 and request == 0x22:
            text = f"{name} DTR {'on' if value & 1 else 'off'}, RTS {'on' if value & 2 else 'off'}"
    else:
        text = f"vendor request {request:02X}h, value {value:04X}h, index {index:04X}h, {length} bytes"
    out["text"] = text
    return out


def line_coding(d: bytes) -> str:
    if len(d) < 7:
        return ""
    return f"{int.from_bytes(d[:4], 'little')} baud, {d[6]}{'NOEMS'[d[5]] if d[5] < 5 else '?'}{('1', '1.5', '2')[d[4]] if d[4] < 3 else '?'}"


def storage(d: bytes) -> str:
    """The wrappers of mass storage: what is asked, and how it went."""
    if len(d) == 31 and d[:4] == b"USBC":
        c = d[15:]
        text = SCSI.get(c[0], f"SCSI {c[0]:02X}h")
        if c[0] in (0x28, 0x2A):
            text += f" block {int.from_bytes(c[2:6], 'big')}, {int.from_bytes(c[7:9], 'big')} blocks"
        return f"{text}, {int.from_bytes(d[8:12], 'little')} bytes {'in' if d[12] & 0x80 else 'out'}"
    if len(d) == 13 and d[:4] == b"USBS":
        left = int.from_bytes(d[8:12], "little")
        return ("done", "failed", "phase error")[min(d[12], 2)] + (f", {left} bytes less than asked" if left else "")
    return ""
