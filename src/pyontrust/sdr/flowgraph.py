"""Flowgraph: blocks connected into a graph and run, as ``gr.top_block`` does, but in big chunks.

GNU Radio hands a few thousand samples at a time from thread to thread. Here one scheduler walks the graph in
dependency order and gives each block one large array (a quarter of a million samples by default), so nearly all the
time is spent inside NumPy and SciPy and almost none in Python.

    fg = Flowgraph()
    fg.connect(source, channel_filter, demodulator, sink)
    fg.run()
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from fractions import Fraction
from typing import Any, Iterable

import numpy as np

DEFAULT_CHUNK = 262144


class Block:
    """One step of a flowgraph. A source has no inputs, a sink no outputs.

    ``work`` gets one array per input and returns the array for its output (a tuple of arrays if it has several
    outputs, ``None`` if it has none). A source gets the number of samples wanted instead and returns ``None`` when
    it has no more.
    """

    inputs = 1
    outputs = 1
    #: output samples per input sample, for blocks where that is fixed
    rate: Fraction = Fraction(1)

    def __init__(self) -> None:
        self.finished = False                                  # set by a block that wants the flowgraph to end

    @property
    def name(self) -> str:
        return type(self).__name__

    def start(self) -> None:
        """Called once before the first samples."""

    def stop(self) -> None:
        """Called once after the last samples, also after an error."""

    def work(self, *inputs: Any) -> Any:
        raise NotImplementedError


class Source(Block):
    inputs = 0

    def work(self, count: int) -> np.ndarray | None:           # type: ignore[override]
        raise NotImplementedError


class Sink(Block):
    outputs = 0


def _endpoint(item: Any) -> tuple[Block, int]:
    if isinstance(item, tuple):
        block, port = item
        return block, int(port)
    return item, 0


class Flowgraph:
    """A set of connected blocks."""

    def __init__(self, chunk: int = DEFAULT_CHUNK) -> None:
        self.chunk = int(chunk)
        self._blocks: list[Block] = []
        self._edges: dict[tuple[Block, int], list[tuple[Block, int]]] = defaultdict(list)
        self._feeds: dict[tuple[Block, int], tuple[Block, int]] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.error: BaseException | None = None
        self.samples = 0                                       # samples the sources have produced
        self.elapsed_s = 0.0

    # ── building ────────────────────────────────────────────────────

    def connect(self, *chain: Any) -> "Flowgraph":
        """Connect blocks one after the other; ``(block, port)`` names a port other than the first."""
        if len(chain) < 2:
            raise ValueError("connect needs at least two blocks")
        for upstream, downstream in zip(chain, chain[1:]):
            src, src_port = _endpoint(upstream)
            dst, dst_port = _endpoint(downstream)
            if src_port >= src.outputs:
                raise ValueError(f"{src.name} has no output {src_port}")
            if dst_port >= dst.inputs:
                raise ValueError(f"{dst.name} has no input {dst_port}")
            if (dst, dst_port) in self._feeds:
                raise ValueError(f"input {dst_port} of {dst.name} is already connected")
            for block in (src, dst):
                if block not in self._blocks:
                    self._blocks.append(block)
            self._edges[(src, src_port)].append((dst, dst_port))
            self._feeds[(dst, dst_port)] = (src, src_port)
        return self

    def _order(self) -> list[Block]:
        for block in self._blocks:
            for port in range(block.inputs):
                if (block, port) not in self._feeds:
                    raise ValueError(f"input {port} of {block.name} is not connected")
        waiting = {block: len({self._feeds[(block, p)][0] for p in range(block.inputs)}) for block in self._blocks}
        ready = deque(block for block in self._blocks if not waiting[block])
        order: list[Block] = []
        while ready:
            block = ready.popleft()
            order.append(block)
            downstream = {dst for port in range(block.outputs) for dst, _ in self._edges.get((block, port), ())}
            for dst in downstream:
                waiting[dst] -= 1
                if not waiting[dst]:
                    ready.append(dst)
        if len(order) != len(self._blocks):
            raise ValueError("the flowgraph has a loop")
        if not any(block.inputs == 0 for block in order):
            raise ValueError("the flowgraph has no source")
        return order

    # ── running ─────────────────────────────────────────────────────

    def run(self, max_samples: int | None = None, timeout_s: float | None = None) -> "Flowgraph":
        """Run until a source ends, a block finishes, *max_samples* came from the sources, or :meth:`stop`."""
        order = self._order()
        self._stop.clear()
        self.error = None
        self.samples = 0
        pending: dict[tuple[Block, int], list[np.ndarray]] = defaultdict(list)
        began = time.perf_counter()
        started: list[Block] = []
        try:
            for block in order:
                block.finished = False
                block.start()
                started.append(block)
            running = True
            while running and not self._stop.is_set():
                want = self.chunk if max_samples is None else min(self.chunk, max_samples - self.samples)
                if want <= 0 or (timeout_s is not None and time.perf_counter() - began >= timeout_s):
                    break
                produced = 0
                for block in order:
                    if block.inputs == 0:
                        result = block.work(want)
                        if result is None:
                            running = False
                            continue
                        produced = max(produced, len(result))
                    else:
                        arrays = self._take(block, pending)
                        if arrays is None:
                            continue
                        result = block.work(*arrays)
                    self._give(block, result, pending)
                    if block.finished:
                        running = False
                self.samples += produced
        except BaseException as exc:
            self.error = exc
            raise
        finally:
            for block in reversed(started):
                try:
                    block.stop()
                except Exception:                              # the first error is the one worth reporting
                    if self.error is None:
                        raise
            self.elapsed_s = time.perf_counter() - began
        return self

    def _take(self, block: Block, pending: dict) -> list[np.ndarray] | None:
        """What is waiting at the inputs of *block*; with several inputs, the same number of samples from each."""
        queues = [pending[(block, port)] for port in range(block.inputs)]
        if any(not q for q in queues):
            return None
        joined = [q[0] if len(q) == 1 else np.concatenate(q) for q in queues]
        for q in queues:
            q.clear()
        if block.inputs == 1:
            return joined
        shortest = min(len(a) for a in joined)
        for port, array in enumerate(joined):
            if len(array) > shortest:
                pending[(block, port)].append(array[shortest:])
        return [a[:shortest] for a in joined] if shortest else None

    def _give(self, block: Block, result: Any, pending: dict) -> None:
        if block.outputs == 0 or result is None:
            return
        results: Iterable[Any] = result if isinstance(result, tuple) else (result,)
        for port, array in enumerate(results):
            if array is None or not len(array):
                continue
            for dst in self._edges.get((block, port), ()):
                pending[dst].append(array)

    def start(self, max_samples: int | None = None) -> "Flowgraph":
        """Run in a thread of its own; :meth:`stop` and :meth:`wait` end it."""
        if self._thread and self._thread.is_alive():
            raise RuntimeError("the flowgraph is running already")

        def body() -> None:
            try:
                self.run(max_samples)
            except BaseException:                              # kept in self.error, raised by wait()
                pass

        self._thread = threading.Thread(target=body, name="sdr-flowgraph", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def wait(self, timeout_s: float | None = None) -> bool:
        """Wait for a started flowgraph; raises what stopped it, if anything did. False if it still runs."""
        if self._thread:
            self._thread.join(timeout_s)
            if self._thread.is_alive():
                return False
        if self.error is not None:
            raise self.error
        return True

    @property
    def throughput(self) -> float:
        """Source samples per second of the last run."""
        return self.samples / self.elapsed_s if self.elapsed_s else 0.0
