"""The scope inputs of a Digilent device without a gap, read by a process of its own.

The device keeps up to 32,768 samples: 33 ms at 1 MS/s. In a program that decodes and serves pages at the same time, Python lets the
reading wait longer than that, and samples are lost. ``listen`` therefore starts this file as a small program that only reads, and
passes on what it reads through a pipe. It ends when its input is closed, so also when the program that started it is gone.

Between the two: blocks of ``(samples, lost)`` as two unsigned 32 bit numbers, then the volts of each channel as 32 bit floats.
A first block without samples says that the listening has begun. Only the inputs are used.
"""
from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

HEAD = struct.Struct("<II")
BLOCK_S = 0.03                                                   # what is passed on at once


def listen(serial: str, channels: Sequence[int], rate_hz: float, range_v: dict[int, float], stop: Callable[[], bool]) -> Iterator[tuple[list[Any], int]]:
    """``([volts of each channel], samples lost before them)`` until *stop* says so; first empty arrays, once it listens."""
    import numpy as np

    from pyontrust.instruments.dwf_waveforms import DwfError

    job = json.dumps({"serial": serial, "channels": list(channels), "rate_hz": rate_hz, "range_v": {str(k): v for k, v in range_v.items()}})
    src = str(Path(__file__).resolve().parents[2])
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(q for q in (src, os.environ.get("PYTHONPATH")) if q)}
    child = subprocess.Popen([sys.executable, "-m", "pyontrust.instruments.dwf_stream", job], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert child.stdin and child.stdout and child.stderr
    try:
        while not stop():
            head = child.stdout.read(HEAD.size)
            if len(head) < HEAD.size:
                said = child.stderr.read().decode("utf-8", "replace").strip().splitlines()
                raise DwfError(said[-1] if said else "the reading of the device ended")
            n, lost = HEAD.unpack(head)
            raw = child.stdout.read(4 * n * len(channels))
            yield list(np.frombuffer(raw, np.float32).reshape(len(channels), n).astype(float)), lost
    finally:
        child.stdin.close()
        child.stdout.close()
        try:
            child.wait(3)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        child.stderr.close()


def main() -> int:
    import queue

    import numpy as np

    from pyontrust.instruments.dwf_waveforms import DwfError, WaveformDevice, enumerate_devices

    out, sys.stdout = sys.stdout.buffer, sys.stderr                             # nothing else may write between the blocks
    job = json.loads(sys.argv[1])
    over = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.buffer.read(), over.set()), daemon=True).start()
    blocks: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()

    def send() -> None:
        try:
            while (b := blocks.get()) is not None:
                out.write(b)
                out.flush()
        except (OSError, ValueError):                                                # nobody reads any more
            over.set()

    sender = threading.Thread(target=send, daemon=True)
    sender.start()
    device = None
    try:
        index = next((d.index for d in enumerate_devices() if d.serial == job["serial"]), None)
        if index is None:
            raise DwfError(f"the device {job['serial']} is not there any more")
        device = WaveformDevice(int(index))
        device.open(scope_memory=True)
        blocks.put(HEAD.pack(0, 0))
        kept: list[list[Any]] = []
        n = lost = 0
        for volts, gone in device.scope_stream(job["channels"], job["rate_hz"], {int(k): v for k, v in job["range_v"].items()}, over.is_set):
            kept.append(volts)
            n, lost = n + len(volts[0]), lost + gone
            if n >= job["rate_hz"] * BLOCK_S:
                blocks.put(HEAD.pack(n, lost) + b"".join(np.concatenate([v[c] for v in kept]).astype(np.float32).tobytes() for c in range(len(job["channels"]))))
                kept, n, lost = [], 0, 0
    except DwfError as exc:
        print(" ".join(str(exc).split()), file=sys.stderr)                      # the SDK's text has several lines
        return 1
    finally:
        if device is not None:
            device.close()
        blocks.put(None)
        sender.join(1)
    return 0


if __name__ == "__main__":
    code = main()
    sys.stderr.flush()
    os._exit(code)                                                   # a thread may still wait for the input
