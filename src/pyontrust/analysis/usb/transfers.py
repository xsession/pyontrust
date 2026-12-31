"""What the transfers of a capture mean: requests in words, descriptors, what each device is, and what went wrong."""
from __future__ import annotations

from typing import Any, Iterable

from . import descriptors as desc

ERRORS = {-2: "cancelled by the driver", -104: "cancelled by the driver", -108: "the device is gone or is being shut down", -19: "the device is gone",
          -32: "STALL: the device refuses this request, or the endpoint has stopped", -71: "protocol error: no answer, bad CRC or bit stuffing (cable, signal, or the device crashed)",
          -84: "bad CRC or no answer (cable or signal)", -110: "timed out: the device did not answer in time", -75: "babble: the device sent more than was asked for",
          -121: "shorter than the driver accepts", -62: "timed out", -63: "the computer was too slow to take the data", -70: "the computer was too slow to give the data", -18: "part of the isochronous packets failed"}
QUIET = {-2, -104, -108, -115}                                          # ordinary: a driver takes back what it waits for
SHOWN = 48                                                              # bytes of data in the list


def analyse(rows: Iterable[dict[str, Any]], names: dict[tuple[int, int], str] | None = None) -> dict[str, Any]:
    """``rows`` as ``capture.py`` and ``packets.py`` make them; adds ``text``, ``parts`` and ``level`` to each."""
    devices: dict[tuple[int, int], dict[str, Any]] = {}
    out: list[dict[str, Any]] = []

    def device(r: dict[str, Any]) -> dict[str, Any]:
        key = (r["bus"], r["dev"])
        if key not in devices:
            devices[key] = {"bus": key[0], "dev": key[1], "id": None, "class": None, "name": (names or {}).get(key, ""), "speed": None, "endpoints": {}, "interfaces": {}, "strings": {}, "bytes_in": 0, "bytes_out": 0, "transfers": 0, "errors": 0, "naks": 0}
        return devices[key]

    for n, r in enumerate(rows):
        r = {**r, "n": n, "text": "", "parts": [], "level": ""}
        out.append(r)
        if r["dev"] is None:
            r.update(text=r["error"] or "bus event", level="bad" if r["error"] else "note")
            continue
        d = device(r)
        d["transfers"] += 1
        d["bytes_in" if r["in"] else "bytes_out"] += r["length"]
        d["naks"] += r.get("naks") or 0
        end = d["endpoints"].get((r["ep"] or 0) | (0x80 if r["in"] else 0))
        if r["type"] is None:
            r["type"] = end["type"] if end else "data"
        cls = d["interfaces"].get(end["interface"]) if end else None
        if r["type"] == "isochronous" and r["error"] == "no answer":        # it never has one
            r["error"] = ""
        if r["setup"]:
            _control(r, d)
        else:
            r["text"] = _plain(r, cls)
        if r["status"] and not r["error"]:
            r["error"] = ERRORS.get(r["status"], f"error {r['status']}")
        if r["error"]:
            r["level"] = "note" if r.get("part") or r["status"] in QUIET or r["status"] == -32 and _optional(r) or r["status"] == -121 else "bad"
            d["errors"] += r["level"] == "bad"
    listed = []
    for d in devices.values():
        d["endpoints"] = [{"address": f"{a & 15} {'IN' if a & 0x80 else 'OUT'}", **e, "class": desc.class_name(d["interfaces"][e["interface"]]) if e["interface"] in d["interfaces"] else ""} for a, e in sorted(d["endpoints"].items(), key=lambda q: (q[0] & 15, q[0]))]
        d["interfaces"] = [{"number": k, "class": desc.class_name(v)} for k, v in sorted(d["interfaces"].items())]
        d["name"] = d["name"] or " ".join(d["strings"][k] for k in (d.pop("maker", 0), d.pop("product", 0)) if k in d["strings"])
        d.pop("maker", None), d.pop("product", None), d.pop("strings")
        listed.append(d)
    return {"rows": out, "devices": sorted(listed, key=lambda q: (q["bus"], q["dev"])), "findings": findings(out)}


def _optional(r: dict[str, Any]) -> bool:
    """A STALL is how a device says that it has no such descriptor."""
    s = r.get("request") or {}
    return s.get("group") == "standard" and s.get("descriptor") in (3, 6, 7, 15, 0x22) or s.get("group") == "class" and s.get("request") in (0x0A, 0xFE)


def _control(r: dict[str, Any], d: dict[str, Any]) -> None:
    raw = r["setup"]
    interface = int.from_bytes(raw[4:6], "little") & 0xFF
    s = desc.setup(raw, d["interfaces"].get(interface, d["class"] or 0) if raw[0] & 31 == 1 else d["class"] or 0)
    r["request"], r["text"] = s, s["text"]
    data = r["data"]
    if r["status"] and r["status"] != -121 or not data:
        if s["group"] == "standard" and s["request"] == 5 and not r["status"]:
            r["text"] = f"SET_ADDRESS {s['value']}: from now on the device answers as {s['value']}"
        return
    if s["group"] == "standard" and s["request"] in (6, 7):
        cls = 0
        for q in desc.split(data) if s["descriptor"] != 0x22 else []:
            if q[1] == 4 and len(q) >= 6:
                cls = q[5]
            r["parts"].append(desc.named(q, cls))
        _learn(data, s, d)
        said = {1: lambda: f"{int.from_bytes(data[8:10], 'little'):04X}:{int.from_bytes(data[10:12], 'little'):04X}, {desc.class_name(data[4])}" if len(data) >= 12 else "",
                2: lambda: f"{data[4]} interface{'s' if data[4] != 1 else ''}, {data[8] * 2} mA" if len(data) >= 9 else "",
                3: lambda: f"“{data[2:].decode('utf-16-le', 'replace')}”" if s["value"] & 0xFF else "languages"}.get(s["descriptor"], lambda: "")()
        r["text"] += f": {said}" if said else ""
    elif s["group"] == "class" and "LINE_CODING" in s["text"]:
        r["text"] += f": {desc.line_coding(data)}"
    elif s["request"] == 0 and s["group"] == "standard" and len(data) >= 2:
        r["text"] += f": {'halted' if data[0] & 1 else 'not halted'}" if s["to"] == "endpoint" else f": {'own supply' if data[0] & 1 else 'from the bus'}" if s["to"] == "device" else ""


def _learn(data: bytes, s: dict[str, Any], d: dict[str, Any]) -> None:
    if s["descriptor"] == 1 and len(data) >= 12:
        d["id"], d["class"] = f"{int.from_bytes(data[8:10], 'little'):04X}:{int.from_bytes(data[10:12], 'little'):04X}", data[4]
        if len(data) >= 16:
            d["maker"], d["product"] = data[14], data[15]
    elif s["descriptor"] == 3 and s["value"] & 0xFF and len(data) > 2:
        d["strings"][s["value"] & 0xFF] = data[2:].decode("utf-16-le", "replace").strip("\0 ")
    elif s["descriptor"] == 2:
        now = 0
        for q in desc.split(data):
            if q[1] == 4 and len(q) >= 9:
                now = q[2]
                d["interfaces"][now] = q[5]
            elif q[1] == 5 and len(q) >= 7:
                d["endpoints"].setdefault(q[2], {"interface": now, "type": desc.TRANSFERS[q[3] & 3], "packet": int.from_bytes(q[4:6], "little") & 0x7FF})


def _plain(r: dict[str, Any], cls: int | None) -> str:
    data = r["data"]
    if cls == 8 or data[:4] in (b"USBC", b"USBS"):
        said = desc.storage(data)
        if said:
            return said
    if not r["length"]:
        if not r.get("packets", 1):
            return f"asked {r['naks']} times, the device had nothing to send" if r["in"] else f"offered {r['naks']} times, the device took nothing"
        return "nothing" if r["status"] else "empty packet"
    shown = data[:16]
    text = "".join(chr(b) if 32 <= b < 127 else "·" for b in data[:SHOWN])
    printable = sum(32 <= b < 127 or b in (9, 10, 13) for b in data) >= 0.85 * len(data) if data else False
    if not data:
        return f"{r['length']} bytes, which the capture does not hold"
    return f"“{text}”" if printable and len(data) > 1 else shown.hex(" ").upper() + (" …" if r["length"] > len(shown) else "")


def findings(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The mistakes, the same ones together, with what they usually mean."""
    by: dict[tuple[Any, ...], dict[str, Any]] = {}
    for r in rows:
        if not r["error"] or r["level"] != "bad":
            continue
        where = "" if r["dev"] is None else f"device {r['bus']}.{r['dev']}, endpoint {r['ep']} {'IN' if r['in'] else 'OUT'}"
        q = by.setdefault((where, r["error"]), {"where": where, "text": r["error"], "count": 0, "first": r["n"], "t": r["t"]})
        q["count"] += 1
    first: dict[tuple[int, int], int] = {}
    for r in rows:                                                                    # a device that is asked for its name again and again does not start
        s = r.get("request") or {}
        if s.get("group") == "standard" and s.get("request") == 5 and not r["status"]:
            first[r["bus"], 0] = first.get((r["bus"], 0), 0) + 1
    for (bus, _), n in first.items():
        if n >= 4:
            by["again", bus] = {"where": f"bus {bus}", "text": f"SET_ADDRESS {n} times: a device starts again and again. Look at its supply voltage and at resets of its firmware", "count": n, "first": next(r["n"] for r in rows if (r.get("request") or {}).get("request") == 5), "t": 0.0}
    return sorted(by.values(), key=lambda q: -q["count"])


def to_json(result: dict[str, Any], limit: int = 5000, start: int = 0) -> dict[str, Any]:
    rows = []
    for r in result["rows"][start:start + limit]:
        q = {k: v for k, v in r.items() if k not in ("setup", "request", "asked")}
        q["data"] = r["data"][:512].hex()
        q["setup"] = r["setup"].hex(" ").upper() if r["setup"] else ""
        rows.append(q)
    return {"rows": rows, "total": len(result["rows"]), "devices": result["devices"], "findings": result["findings"]}
