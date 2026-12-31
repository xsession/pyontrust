"""USB captures: pcap and pcapng files (Wireshark, tcpdump, USBPcap, hardware analysers), and Linux' usbmon live."""
from __future__ import annotations

import ctypes
import os
import select
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Any, Iterator

from . import packets as wire

LINUX, LINUX_MMAPPED, USBPCAP = 189, 220, 249
RAW = {288: "", 293: "low", 294: "full", 295: "high"}               # LINKTYPE_USB_2_0 and with a known speed: packets as on the wire
TYPES = ("isochronous", "interrupt", "control", "bulk")
MAX_ROWS = 200_000
MAX_FILE = 512 * 1024 * 1024


class CaptureError(RuntimeError):
    """What the person at the page should read."""


# -- files -------------------------------------------------------------------------------------------------------------------------------
def records(raw: bytes) -> Iterator[tuple[int, float, bytes]]:
    """(link type, time in s, bytes) of every packet in a pcap or pcapng file."""
    magic = raw[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\xa1\xb2\xc3\xd4", b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d"):
        order = "<" if magic[0] in (0xD4, 0x4D) else ">"
        unit = 1e-9 if b"\x3c" in magic else 1e-6
        if len(raw) < 24:
            raise CaptureError("the file ends inside its header")
        link, at = struct.unpack_from(order + "I", raw, 20)[0] & 0x0FFFFFFF, 24
        while at + 16 <= len(raw):
            s, frac, size, _ = struct.unpack_from(order + "IIII", raw, at)
            at += 16
            if at + size > len(raw):
                return
            yield link, s + frac * unit, raw[at:at + size]
            at += size
        return
    if magic != b"\x0a\x0d\x0d\x0a":
        raise CaptureError("this is no pcap or pcapng file")
    at, order, links = 0, "<", []
    while at + 12 <= len(raw):
        kind = raw[at:at + 4]
        if kind == b"\x0a\x0d\x0d\x0a":
            order = "<" if raw[at + 8:at + 12] == b"\x4d\x3c\x2b\x1a" else ">"
            links = []
        block, size = struct.unpack_from(order + "II", raw, at)
        if size < 12 or size % 4 or at + size > len(raw):
            return
        body = raw[at + 8:at + size - 4]
        if block == 1:
            unit, p = 1e-6, 8
            while p + 4 <= len(body):
                code, n = struct.unpack_from(order + "HH", body, p)
                if code == 0:
                    break
                if code == 9 and n:
                    v = body[p + 4]
                    unit = 2.0 ** -(v & 127) if v & 128 else 10.0 ** -v
                p += 4 + (n + 3 & ~3)
            links.append((struct.unpack_from(order + "H", body, 0)[0], unit))
        elif block == 6 and len(body) >= 20:
            which, high, low, n = struct.unpack_from(order + "IIII", body, 0)
            if which < len(links):
                yield links[which][0], (high << 32 | low) * links[which][1], body[20:20 + n]
        elif block == 3 and links:
            yield links[0][0], 0.0, body[4:]
        at += size


def _linux(raw: bytes, order: str, mapped: bool) -> dict[str, Any] | None:
    """One usbmon record: the header is that of the kernel's ``usbmon_packet``."""
    size = 64 if mapped else 48
    if len(raw) < 48:
        return None
    ident, what, kind, ep, dev, bus, has_setup, has_data, sec, usec, status, length, caught = struct.unpack_from(order + "QBBBBHbbqiiII", raw, 0)
    return {"id": ident, "what": chr(what), "type": TYPES[kind & 3], "in": bool(ep & 0x80), "ep": ep & 15, "dev": dev, "bus": bus, "setup": bytes(raw[40:48]) if has_setup == 0 and kind & 3 == 2 else None,
            "t": sec + usec * 1e-6, "status": status, "length": length, "data": bytes(raw[size:size + caught]) if has_data == 0 else b""}


def _windows(raw: bytes) -> dict[str, Any] | None:
    """One record of USBPcap."""
    if len(raw) < 27:
        return None
    size, ident, status, _, info, bus, dev, ep, kind, length = struct.unpack_from("<HQIHBHHBBI", raw, 0)
    done, data = bool(info & 1), raw[size:]
    stage = raw[27] if kind == 2 and size >= 28 and len(raw) > 27 else None
    setup = None
    if kind == 2 and not done and len(data) >= 8:
        setup, data = bytes(data[:8]), data[8:]
    nt = {0: 0, 0xC0000004: -32, 0xC0000005: -71, 0xC0000001: -84, 0xC0000002: -84, 0xC0010000: -104, 0xC0007000: -19}
    return {"id": ident, "what": "C" if done else "S", "type": TYPES[kind & 3], "in": bool(ep & 0x80) if kind != 2 or setup is None else bool(setup[0] & 0x80), "ep": ep & 15, "dev": dev, "bus": bus, "setup": setup,
            "t": 0.0, "status": nt.get(status, -5 if status else 0), "length": length, "data": bytes(data), "stage": stage}


class Pairs:
    """Puts what was asked and how it ended together: one row for both."""

    def __init__(self) -> None:
        self.open: dict[tuple[int, int], dict[str, Any]] = {}

    def feed(self, q: dict[str, Any] | None) -> dict[str, Any] | None:
        if q is None:
            return None
        key = (q["bus"], q["id"])
        if q["what"] == "S":
            self.open[key] = q
            return None
        s = self.open.pop(key, None)
        a = s or q
        setup = a["setup"]
        inward = bool(setup[0] & 0x80) if setup else q["in"]
        data = q["data"] if inward else (s["data"] if s else b"")
        return {"t": a["t"], "end": q["t"], "bus": q["bus"], "dev": q["dev"], "ep": q["ep"], "in": inward, "type": q["type"], "setup": setup, "data": data,
                "length": q["length"] if inward or not s else max(len(data), s["length"] if not setup else len(data)), "status": q["status"] if q["what"] != "E" else (q["status"] or -5), "error": "" if s else "", "naks": 0, "packets": 1}

    def rest(self) -> list[dict[str, Any]]:
        """What was still waiting at the end: normal for an endpoint that a driver listens to."""
        return [{"t": q["t"], "end": q["t"], "bus": q["bus"], "dev": q["dev"], "ep": q["ep"], "in": q["in"], "type": q["type"], "setup": q["setup"], "data": b"", "length": 0, "status": -115, "error": "still waiting at the end of the capture", "naks": 0, "packets": 1} for q in self.open.values()]


def read(raw: bytes) -> dict[str, Any]:
    """The rows of a capture file, for ``transfers.analyse``."""
    if len(raw) > MAX_FILE:
        raise CaptureError("the file is larger than 512 MB: save a part of it in Wireshark")
    pairs, rows, packets, first, other, speed = Pairs(), [], [], None, 0, ""
    for link, t, body in records(raw):
        first = t if first is None else first
        if link in RAW:
            packets.append(wire.packet(body, t - first, t - first))
            speed = RAW[link] or speed
            continue
        q = _linux(body, "<", link == LINUX_MMAPPED) if link in (LINUX, LINUX_MMAPPED) else _windows(body) if link == USBPCAP else None
        if q is None:
            other += 1
            continue
        q["t"] = t - first
        got = pairs.feed(q)
        if got:
            rows.append(got)
        if len(rows) >= MAX_ROWS or len(packets) >= 4 * MAX_ROWS:
            break
    if packets:
        rows = wire.urbs(wire.transactions(packets))
    elif not rows and not pairs.open:
        raise CaptureError("the file has no USB traffic" + (f", but {other} packets of another kind" if other else ""))
    rows += pairs.rest()
    return {"rows": sorted(rows, key=lambda r: r["t"]), "source": "wire" if packets else "computer", "speed": speed}


def write(rows: list[dict[str, Any]]) -> bytes:
    """Rows as a pcap file that Wireshark opens (link type USB_LINUX_MMAPPED)."""
    out = [struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 262144, LINUX_MMAPPED)]
    for n, r in enumerate(rows, 1):
        if r["dev"] is None:
            continue
        kind = TYPES.index(r["type"]) if r["type"] in TYPES else 3
        for what, t in (("S", r["t"]), ("C", r["end"])):
            carries = r["in"] == (what == "C")
            data, setup = r["data"] if carries else b"", r["setup"] if what == "S" else None
            sec, usec = divmod(int(round(t * 1e6)), 1_000_000)
            head = struct.pack("<QBBBBHbbqiiII", n, ord(what), kind, r["ep"] | (0x80 if r["in"] else 0), r["dev"], r["bus"], 0 if setup else ord("-"), 0 if data else ord("<" if r["in"] else ">"), sec, usec,
                               r["status"] if what == "C" else -115, r["length"] if carries or what == "S" else 0, len(data)) + (setup or bytes(8)) + bytes(16)
            out.append(struct.pack("<IIII", sec, usec, len(head) + len(data), len(head) + len(data)) + head + data)
    return b"".join(out)


# -- this computer -----------------------------------------------------------------------------------------------------------------------
SYS = Path("/sys/bus/usb/devices")


def devices() -> list[dict[str, Any]]:
    """What is plugged into this computer (Linux), by bus and address."""
    out = []
    for d in sorted(SYS.glob("*")) if SYS.is_dir() else []:
        def read_(name: str, d: Path = d) -> str:
            try:
                return (d / name).read_text(errors="replace").strip()
            except OSError:
                return ""
        if not read_("devnum"):
            continue
        out.append({"bus": int(read_("busnum")), "dev": int(read_("devnum")), "id": f"{read_('idVendor')}:{read_('idProduct')}".upper(), "name": " ".join(x for x in (read_("manufacturer"), read_("product")) if x) or "(no name)",
                    "speed": read_("speed"), "power": read_("bMaxPower"), "port": d.name, "hub": read_("bDeviceClass") == "09"})
    return sorted(out, key=lambda q: (q["bus"], q["dev"]))


def live_state() -> dict[str, Any]:
    """Whether usbmon can be read here, and what is missing."""
    if not sys.platform.startswith("linux"):
        return {"ready": False, "can_fix": False, "why": "Live capture is for Linux. On Windows record with USBPcap (it comes with Wireshark) and open the file here."}
    nodes = sorted(Path("/dev").glob("usbmon*"))
    if not nodes:
        return {"ready": False, "can_fix": True, "why": "The kernel's USB monitor (usbmon) is not loaded."}
    if not any(os.access(n, os.R_OK) for n in nodes):
        return {"ready": False, "can_fix": True, "why": "This user may not read the USB monitor."}
    return {"ready": True, "can_fix": False, "why": ""}


def unlock_command(user: int) -> list[str]:
    """Loads usbmon and lets one user read it, until the next restart. A fixed text: nothing from outside goes in."""
    return ["pkexec", "/bin/sh", "-c", f"modprobe usbmon && for n in 1 2 3 4 5 6 7 8 9 10; do [ -e /dev/usbmon0 ] && break; sleep 0.2; done; chown {int(user)} /dev/usbmon* && chmod 0400 /dev/usbmon*"]


class _Get(ctypes.Structure):
    _fields_ = [("hdr", ctypes.c_void_p), ("data", ctypes.c_void_p), ("alloc", ctypes.c_size_t)]


GETX = 0x40000000 | ctypes.sizeof(_Get) << 16 | 0x92 << 8 | 10             # _IOW(0x92, 10, struct mon_bin_get)
RING = 0x92 << 8 | 4                                                       # _IO(0x92, 4)


class Live:
    """Listens to one bus (0: all) until it is stopped, or until enough was seen."""

    def __init__(self, bus: int = 0, dev: int = 0, limit: int = 20_000) -> None:
        self.bus, self.dev, self.limit = bus, dev, limit
        self.rows: list[dict[str, Any]] = []
        self.error = ""
        self.full = False
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        try:
            fd = os.open(f"/dev/usbmon{int(self.bus)}", os.O_RDONLY | os.O_NONBLOCK)
        except OSError as error:
            raise CaptureError(f"cannot listen to bus {self.bus}: {error.strerror}") from error
        self._thread = threading.Thread(target=self._run, args=(fd,), name="usbmon", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(2)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.rows)

    def _run(self, fd: int) -> None:
        import fcntl

        head, data = ctypes.create_string_buffer(64), ctypes.create_string_buffer(65536)
        get, pairs, first = _Get(ctypes.addressof(head), ctypes.addressof(data), len(data)), Pairs(), None
        try:
            try:
                fcntl.ioctl(fd, RING, 1 << 20)
            except OSError:
                pass                                                       # the usual size serves, too
            poll = select.poll()
            poll.register(fd, select.POLLIN)
            while not self._stop.is_set():
                if not poll.poll(200):
                    continue
                try:
                    fcntl.ioctl(fd, GETX, get)
                except BlockingIOError:
                    continue
                q = _linux(head.raw, "=", True)
                assert q is not None
                caught = struct.unpack_from("=I", head.raw, 36)[0]
                q["data"] = data.raw[:caught] if head.raw[15] == 0 else b""
                first = q["t"] if first is None else first
                q["t"] -= first
                if self.dev and q["dev"] not in (self.dev, 0):
                    continue
                got = pairs.feed(q)
                if got:
                    with self._lock:
                        self.rows.append(got)
                        if len(self.rows) >= self.limit:
                            self.full = True
                            return
        except OSError as error:
            self.error = f"the USB monitor stopped: {error.strerror}"
        finally:
            os.close(fd)
            self.ended = time.time()
