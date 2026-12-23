"""HackRF One: receive, sweep and transmit through the ``hackrf_*`` command line tools.

The tools come with the ``hackrf`` package of every distribution (and with the Windows release of Great Scott
Gadgets), so nothing has to be compiled against libhackrf. Samples are read from the standard output of
``hackrf_transfer`` by a thread into a bounded buffer: a consumer that is too slow loses the oldest samples, and
:attr:`HackRFOne.dropped_samples` says how many, instead of the USB transfer stalling.

Levels are in dBFS (0 dBFS = full scale of the 8-bit converter); the HackRF is not a calibrated receiver.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from pyontrust.hal.sdr import DeviceInfo, RxConfig

logger = logging.getLogger("pyontrust.sdr.hackrf")

FREQ_MIN_HZ, FREQ_MAX_HZ = 1_000_000, 6_000_000_000
RATE_MIN_HZ, RATE_MAX_HZ = 2_000_000, 20_000_000
LNA_STEPS_DB = tuple(range(0, 41, 8))
VGA_MAX_DB, TX_VGA_MAX_DB = 62, 47
BASEBAND_FILTERS_HZ = (1_750_000, 2_500_000, 3_500_000, 5_000_000, 5_500_000, 6_000_000, 7_000_000, 8_000_000, 9_000_000,
                       10_000_000, 12_000_000, 14_000_000, 15_000_000, 20_000_000, 24_000_000, 28_000_000)
_READ_BYTES = 262144                                           # one USB transfer of the HackRF


class HackRFError(RuntimeError):
    """The HackRF, or one of its tools, did not do what was asked."""


def find_tool(name: str) -> str | None:
    """Where ``hackrf_info`` and the like are: ``$HACKRF_BIN``, the PATH, the usual Windows folders."""
    folders = [os.environ.get("HACKRF_BIN", "")]
    if sys.platform == "win32":
        folders += [r"C:\Program Files\hackrf\bin", r"C:\hackrf", r"C:\Program Files\PothosSDR\bin"]
    for folder in filter(None, folders):
        candidate = os.path.join(folder, name + (".exe" if sys.platform == "win32" else ""))
        if os.path.isfile(candidate):
            return candidate
    return shutil.which(name)


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class HackRFConfig:
    """Receiver (and transmitter) settings."""

    freq_hz: float = 100_000_000.0
    sample_rate_hz: float = 2_000_000.0
    lna_gain_db: int = 16
    vga_gain_db: int = 20
    amp_enable: bool = False
    antenna_power: bool = False
    baseband_filter_hz: float | None = None
    serial: str | None = None

    def checked(self) -> "HackRFConfig":
        """The same settings, with the gains put on the steps the hardware has; raises on what it cannot do."""
        if not FREQ_MIN_HZ <= self.freq_hz <= FREQ_MAX_HZ:
            raise ValueError(f"frequency {self.freq_hz / 1e6:g} MHz is outside 1 MHz … 6000 MHz")
        if not RATE_MIN_HZ <= self.sample_rate_hz <= RATE_MAX_HZ:
            raise ValueError(f"sample rate {self.sample_rate_hz / 1e6:g} MS/s is outside 2 … 20 MS/s")
        if not 0 <= self.lna_gain_db <= 40 or not 0 <= self.vga_gain_db <= VGA_MAX_DB:
            raise ValueError("LNA gain is 0 … 40 dB, VGA gain 0 … 62 dB")
        serial = (self.serial or "").strip()
        if serial and not re.fullmatch(r"[0-9a-fA-F]{1,32}", serial):
            raise ValueError("a HackRF serial number is hexadecimal")
        return replace(self, freq_hz=float(int(self.freq_hz)), sample_rate_hz=float(int(self.sample_rate_hz)),
                       lna_gain_db=int(self.lna_gain_db) // 8 * 8, vga_gain_db=int(self.vga_gain_db) // 2 * 2,
                       serial=serial or None)

    def arguments(self) -> list[str]:
        args = ["-f", str(int(self.freq_hz)), "-s", str(int(self.sample_rate_hz)), "-a", "1" if self.amp_enable else "0"]
        if self.antenna_power:
            args += ["-p", "1"]
        if self.baseband_filter_hz:
            args += ["-b", str(int(self.baseband_filter_hz))]
        if self.serial:
            args += ["-d", self.serial]
        return args

    def rx_arguments(self) -> list[str]:
        return self.arguments() + ["-l", str(self.lna_gain_db), "-g", str(self.vga_gain_db)]


def bytes_to_iq(raw: bytes | bytearray | memoryview | np.ndarray) -> np.ndarray:
    """Interleaved signed 8-bit I and Q, as the HackRF sends them, to ``complex64`` within ±1."""
    data = np.frombuffer(raw, dtype=np.int8) if not isinstance(raw, np.ndarray) else raw.view(np.int8)
    data = data[:len(data) & ~1]
    scaled = data.astype(np.float32)
    scaled *= np.float32(1.0 / 128.0)
    return scaled.view(np.complex64)


def iq_to_bytes(samples: Any) -> bytes:
    """``complex64`` within ±1 to the interleaved signed 8-bit the HackRF transmits; louder samples are clipped."""
    iq = np.ascontiguousarray(samples, dtype=np.complex64).view(np.float32)
    return np.clip(np.rint(iq * 128.0), -128, 127).astype(np.int8).tobytes()


def list_devices() -> list[DeviceInfo]:
    """The HackRFs that are plugged in. Raises :class:`HackRFError` if ``hackrf_info`` is not installed."""
    tool = find_tool("hackrf_info")
    if not tool:
        raise HackRFError("hackrf_info is not installed (package 'hackrf'; or set HACKRF_BIN to its folder)")
    try:
        done = subprocess.run([tool], capture_output=True, text=True, timeout=10, creationflags=_no_window())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HackRFError(f"hackrf_info did not run: {exc}") from exc
    devices: list[DeviceInfo] = []
    fields: dict[str, str] = {}

    def close() -> None:
        if "serial" in fields:
            board = fields.get("board", "HackRF")
            firmware = fields.get("firmware")
            devices.append(DeviceInfo(device_id=fields["serial"], label=f"{board} …{fields['serial'][-8:]}", driver="hackrf",
                                      serial=fields["serial"], hardware=f"{board}, firmware {firmware}" if firmware else board))
        fields.clear()

    for line in done.stdout.splitlines():
        key, _, value = line.partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "index":
            close()
        elif key == "serial number":
            fields["serial"] = value
        elif key == "board id number":
            found = re.search(r"\((.+)\)", value)
            fields["board"] = found.group(1) if found else value
        elif key == "firmware version":
            fields["firmware"] = value.split(" ")[0]
    close()
    return devices


class HackRFOne:
    """One HackRF One as a receiver; implements :class:`pyontrust.hal.sdr.SdrHal`."""

    simulated = False

    def __init__(self, config: HackRFConfig | None = None, buffer_s: float = 0.5) -> None:
        self.config = (config or HackRFConfig()).checked()
        self._buffer_s = buffer_s
        self._process: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._chunks: deque[bytes] = deque()
        self._buffered = 0
        self._cond = threading.Condition()
        self._stderr: deque[str] = deque(maxlen=20)
        self.dropped_samples = 0
        self.received_samples = 0

    # ── SdrHal ──────────────────────────────────────────────────────

    def discover(self) -> list[DeviceInfo]:
        return list_devices()

    def open(self, device_id: str = "") -> None:
        if device_id and device_id != "auto":
            self.config = replace(self.config, serial=device_id).checked()
        if not find_tool("hackrf_transfer"):
            raise HackRFError("hackrf_transfer is not installed (package 'hackrf'; or set HACKRF_BIN to its folder)")

    def close(self) -> None:
        self.stop_stream()

    def set_rx_config(self, cfg: RxConfig) -> None:
        """Takes the frequency, the rate and the filter; a gain goes to the VGA (the LNA keeps its step)."""
        changed = replace(self.config, freq_hz=cfg.center_freq_hz, sample_rate_hz=cfg.sample_rate_hz,
                          baseband_filter_hz=cfg.bandwidth_hz,
                          vga_gain_db=self.config.vga_gain_db if cfg.gain_db is None else int(cfg.gain_db))
        self.configure(changed)

    def configure(self, config: HackRFConfig) -> None:
        """New settings; a running stream is started again with them (``hackrf_transfer`` cannot retune)."""
        config = config.checked()
        was_running = self.streaming
        if was_running:
            self.stop_stream()
        self.config = config
        if was_running:
            self.start_stream()

    @property
    def streaming(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start_stream(self, num_samples: int | None = None) -> None:
        if self.streaming:
            return
        tool = find_tool("hackrf_transfer")
        if not tool:
            raise HackRFError("hackrf_transfer is not installed (package 'hackrf'; or set HACKRF_BIN to its folder)")
        command = [tool, "-r", "-"] + self.config.rx_arguments()
        if num_samples:
            command += ["-n", str(int(num_samples))]
        logger.info("HackRF receive: %s", " ".join(command))
        with self._cond:
            self._chunks.clear()
            self._buffered = 0
        self._stderr.clear()
        self.dropped_samples = self.received_samples = 0
        try:
            self._process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                                             creationflags=_no_window())
        except OSError as exc:
            raise HackRFError(f"hackrf_transfer did not start: {exc}") from exc
        limit = max(_READ_BYTES * 4, int(self.config.sample_rate_hz * 2 * self._buffer_s)) if not num_samples else None
        self._reader = threading.Thread(target=self._read, args=(self._process, limit), name="hackrf-rx", daemon=True)
        self._reader.start()
        threading.Thread(target=self._read_messages, args=(self._process,), name="hackrf-log", daemon=True).start()

    def _read(self, process: subprocess.Popen, limit: int | None) -> None:
        stream = process.stdout
        assert stream is not None
        odd = b""
        while True:
            data = stream.read(_READ_BYTES)
            if not data:
                break
            if odd or len(data) & 1:                           # keep I and Q together whatever the pipe hands over
                data = odd + data
                odd = data[len(data) & ~1:]
                data = data[:len(data) & ~1]
                if not data:
                    continue
            with self._cond:
                self._chunks.append(data)
                self._buffered += len(data)
                self.received_samples += len(data) // 2
                while limit and self._buffered > limit and len(self._chunks) > 1:
                    old = self._chunks.popleft()
                    self._buffered -= len(old)
                    self.dropped_samples += len(old) // 2
                self._cond.notify_all()
        with self._cond:
            self._cond.notify_all()

    def _read_messages(self, process: subprocess.Popen) -> None:
        assert process.stderr is not None
        for line in process.stderr:
            text = line.decode("utf-8", "replace").strip()
            if text:
                self._stderr.append(text)

    def _failure(self) -> str:
        said = [line for line in self._stderr if "error" in line.lower() or "fail" in line.lower() or "not found" in line.lower()]
        text = "; ".join(said or list(self._stderr)[-2:])
        if "not found" in text.lower() or "hackrf_open" in text:
            return f"no HackRF answered ({text}). Is it plugged in, and not in use by another program?"
        return text or "hackrf_transfer ended without a message"

    def read_iq(self, num_samples: int, timeout_s: float = 5.0) -> np.ndarray:
        """The next *num_samples* samples of the stream. Raises :class:`HackRFError` if they do not come in time."""
        if self._process is None:
            raise HackRFError("the HackRF is not streaming")
        wanted = int(num_samples) * 2
        deadline = time.monotonic() + timeout_s
        out = bytearray()
        with self._cond:
            while len(out) < wanted:                           # taken as it comes: the buffer may be smaller than the read
                if not self._chunks:
                    if self._process.poll() is not None and (self._reader is None or not self._reader.is_alive()):
                        raise HackRFError(self._failure() if self.received_samples == 0
                                          else f"the stream ended after {self.received_samples} samples")
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise HackRFError(f"only {len(out) // 2} of {num_samples} samples came in {timeout_s:g} s")
                    self._cond.wait(min(left, 0.25))
                    continue
                chunk = self._chunks.popleft()
                self._buffered -= len(chunk)
                need = wanted - len(out)
                if len(chunk) > need:
                    self._chunks.appendleft(chunk[need:])
                    self._buffered += len(chunk) - need
                    chunk = chunk[:need]
                out += chunk
        return bytes_to_iq(out)

    def read_latest(self, num_samples: int, timeout_s: float = 5.0) -> np.ndarray:
        """The newest *num_samples* samples; what came before them is thrown away (for a live display)."""
        wanted = int(num_samples) * 2
        with self._cond:
            while self._chunks and self._buffered - len(self._chunks[0]) >= wanted:
                self._buffered -= len(self._chunks.popleft())
        return self.read_iq(num_samples, timeout_s)

    def stop_stream(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        if self._reader:
            self._reader.join(timeout=2)
            self._reader = None
        for stream in (process.stdout, process.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass

    # ── one-shot operations ─────────────────────────────────────────

    def capture(self, num_samples: int, timeout_s: float | None = None) -> np.ndarray:
        """Receive exactly *num_samples* samples and stop. The stream must not be running."""
        if self.streaming:
            raise HackRFError("the HackRF is streaming; stop the stream before a capture")
        num_samples = int(num_samples)
        if num_samples < 1:
            raise ValueError("a capture needs at least one sample")
        wait = timeout_s if timeout_s is not None else 5.0 + 2.0 * num_samples / self.config.sample_rate_hz
        self.start_stream(num_samples)
        try:
            return self.read_iq(num_samples, wait)
        finally:
            self.stop_stream()

    def sweep(self, start_mhz: int, stop_mhz: int, bin_width_hz: int = 1_000_000, sweeps: int = 1,
              timeout_s: float = 60.0) -> dict[str, np.ndarray]:
        """Power over a wide band with ``hackrf_sweep``: ``{"freq_hz": …, "level_db": …}``, averaged over *sweeps*."""
        if self.streaming:
            raise HackRFError("the HackRF is streaming; stop the stream before a sweep")
        tool = find_tool("hackrf_sweep")
        if not tool:
            raise HackRFError("hackrf_sweep is not installed (package 'hackrf'; or set HACKRF_BIN to its folder)")
        start_mhz, stop_mhz = int(start_mhz), int(stop_mhz)
        if not 0 <= start_mhz < stop_mhz <= 7250:
            raise ValueError("a sweep goes from a lower to a higher frequency, within 0 … 7250 MHz")
        if not 2445 <= bin_width_hz <= 5_000_000:
            raise ValueError("the bin width of a sweep is 2445 Hz … 5 MHz")
        cfg = self.config
        command = [tool, "-f", f"{start_mhz}:{stop_mhz}", "-w", str(int(bin_width_hz)), "-N", str(max(1, int(sweeps))),
                   "-l", str(cfg.lna_gain_db), "-g", str(cfg.vga_gain_db), "-a", "1" if cfg.amp_enable else "0"]
        if cfg.serial:
            command += ["-d", cfg.serial]
        logger.info("HackRF sweep: %s", " ".join(command))
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=timeout_s, creationflags=_no_window())
        except subprocess.TimeoutExpired as exc:
            raise HackRFError(f"the sweep did not finish in {timeout_s:g} s") from exc
        except OSError as exc:
            raise HackRFError(f"hackrf_sweep did not start: {exc}") from exc
        result = parse_sweep(done.stdout)
        if not len(result["freq_hz"]):
            said = [line for line in done.stderr.splitlines() if line.strip()]
            raise HackRFError("the sweep gave no data" + (f": {said[-1]}" if said else ""))
        keep = (result["freq_hz"] >= start_mhz * 1e6) & (result["freq_hz"] <= stop_mhz * 1e6)
        return {"freq_hz": result["freq_hz"][keep], "level_db": result["level_db"][keep]}

    def transmit(self, samples: Any, tx_vga_gain_db: int = 0, repeat: bool = False, timeout_s: float | None = None) -> int:
        """Transmit *samples* (``complex64`` within ±1) at the configured frequency and rate; returns how many.

        This puts a signal on the air. Transmit only into a cable or a shielded box, or on a frequency and at a
        power you are licensed for.
        """
        if self.streaming:
            raise HackRFError("the HackRF is streaming; stop the stream before transmitting")
        if not 0 <= tx_vga_gain_db <= TX_VGA_MAX_DB:
            raise ValueError("TX VGA gain is 0 … 47 dB")
        tool = find_tool("hackrf_transfer")
        if not tool:
            raise HackRFError("hackrf_transfer is not installed (package 'hackrf'; or set HACKRF_BIN to its folder)")
        payload = iq_to_bytes(samples)
        command = [tool, "-t", "-"] + self.config.arguments() + ["-x", str(int(tx_vga_gain_db))]
        if repeat:
            command.append("-R")
        wait = timeout_s if timeout_s is not None else 10.0 + 2.0 * len(payload) / 2 / self.config.sample_rate_hz
        logger.info("HackRF transmit: %s (%d samples)", " ".join(command), len(payload) // 2)
        try:
            done = subprocess.run(command, input=payload, capture_output=True, timeout=wait, creationflags=_no_window())
        except subprocess.TimeoutExpired as exc:
            raise HackRFError(f"the transmission did not finish in {wait:g} s") from exc
        if done.returncode:
            said = [line for line in done.stderr.decode("utf-8", "replace").splitlines() if line.strip()]
            raise HackRFError(f"hackrf_transfer failed: {said[-1] if said else done.returncode}")
        return len(payload) // 2


def parse_sweep(text: str) -> dict[str, np.ndarray]:
    """The CSV of ``hackrf_sweep`` as one spectrum, lowest frequency first; repeated bins are averaged (in power)."""
    sums: dict[float, float] = {}
    counts: dict[float, int] = {}
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 7:
            continue
        try:
            low, width = float(parts[2]), float(parts[4])
            levels = [float(p) for p in parts[6:] if p]
        except ValueError:
            continue
        for i, level in enumerate(levels):
            freq = low + (i + 0.5) * width
            sums[freq] = sums.get(freq, 0.0) + 10.0 ** (level / 10.0)
            counts[freq] = counts.get(freq, 0) + 1
    freqs = np.array(sorted(sums), dtype=np.float64)
    power = np.array([sums[f] / counts[f] for f in freqs], dtype=np.float64)
    return {"freq_hz": freqs, "level_db": 10.0 * np.log10(np.maximum(power, 1e-20)) if len(power) else power}


class SimulatedSdr:
    """A made-up band for trying things without a radio: an FM station, two carriers and noise.

    Nothing here is measured. Everything that uses it has to say so (``simulated`` is True).
    """

    simulated = True

    def __init__(self, config: HackRFConfig | None = None, seed: int = 1) -> None:
        self.config = (config or HackRFConfig()).checked()
        self._rng = np.random.default_rng(seed)
        self._position = 0
        self.streaming = False
        self.dropped_samples = 0
        self.received_samples = 0

    def discover(self) -> list[DeviceInfo]:
        return [DeviceInfo(device_id="simulated", label="Simulated band (no radio)", driver="simulated")]

    def open(self, device_id: str = "") -> None:
        pass

    def close(self) -> None:
        self.streaming = False

    def configure(self, config: HackRFConfig) -> None:
        self.config = config.checked()

    def set_rx_config(self, cfg: RxConfig) -> None:
        self.configure(replace(self.config, freq_hz=cfg.center_freq_hz, sample_rate_hz=cfg.sample_rate_hz))

    def start_stream(self, num_samples: int | None = None) -> None:
        self.streaming = True

    def stop_stream(self) -> None:
        self.streaming = False

    def read_iq(self, num_samples: int, timeout_s: float = 5.0) -> np.ndarray:
        n, rate = int(num_samples), self.config.sample_rate_hz
        t = (self._position + np.arange(n, dtype=np.float64)) / rate
        self._position += n
        self.received_samples += n
        gain = 10.0 ** ((self.config.lna_gain_db + self.config.vga_gain_db - 36) / 20.0)
        noise = (self._rng.standard_normal(n, dtype=np.float32) + 1j * self._rng.standard_normal(n, dtype=np.float32)) * 0.01
        out = noise.astype(np.complex64)
        # an FM station 0.2 MHz above a round 0.5 MHz, a 1 kHz tone with 50 kHz deviation
        station = round(self.config.freq_hz / 5e5) * 5e5 + 2e5
        offset = station - self.config.freq_hz
        if abs(offset) < rate / 2:
            audio_phase = 2 * np.pi * 1000.0 * t
            phase = 2 * np.pi * offset * t + (50e3 / 1000.0) * np.sin(audio_phase)
            out += (0.2 * np.exp(1j * phase)).astype(np.complex64)
        for carrier_offset, level in ((-0.31 * rate, 0.05), (0.12 * rate, 0.02)):
            out += (level * np.exp(2j * np.pi * carrier_offset * t)).astype(np.complex64)
        np.clip(out.view(np.float32) * gain, -1.0, 1.0, out=out.view(np.float32))
        return out

    read_latest = read_iq

    def capture(self, num_samples: int, timeout_s: float | None = None) -> np.ndarray:
        return self.read_iq(num_samples)

    def sweep(self, start_mhz: int, stop_mhz: int, bin_width_hz: int = 1_000_000, sweeps: int = 1,
              timeout_s: float = 60.0) -> dict[str, np.ndarray]:
        freqs = np.arange(start_mhz * 1e6 + bin_width_hz / 2, stop_mhz * 1e6, bin_width_hz)
        level = -70.0 + self._rng.standard_normal(len(freqs)) * 1.5
        for centre, height in ((98e6, 35.0), (433.9e6, 25.0), (2440e6, 30.0)):
            level += height * np.exp(-((freqs - centre) / (4 * bin_width_hz)) ** 2)
        return {"freq_hz": freqs, "level_db": level}


def open_device(source: str = "hackrf", config: HackRFConfig | None = None) -> Any:
    """``"hackrf"`` for the radio, ``"simulated"`` for the made-up band."""
    if source == "simulated":
        return SimulatedSdr(config)
    if source == "hackrf":
        device = HackRFOne(config)
        device.open()
        return device
    raise ValueError(f"unknown SDR source {source!r}")
