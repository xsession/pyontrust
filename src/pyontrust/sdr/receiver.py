"""One radio for the whole gateway: the live spectrum of the SDR page and the captures of FlowLab share it.

A HackRF can be opened by one program at a time, so everything that wants samples asks the :class:`Receiver`. While
the live view runs, a capture takes its samples from the running stream (retuning it for the time of the capture if
other settings are asked for) instead of failing with "device busy".
"""
from __future__ import annotations

import json
import pathlib
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

from pyontrust.sdr import dsp
from pyontrust.sdr.hackrf import HackRFConfig, HackRFError, open_device

#: the largest capture kept in memory: 40 M samples are 320 MB
MAX_CAPTURE_SAMPLES = 40_000_000


@dataclass
class IQ:
    """Complex samples and what is needed to read them: the rate and the frequency of their centre."""

    samples: np.ndarray
    sample_rate_hz: float
    center_freq_hz: float = 0.0
    simulated: bool = False
    source: str = ""

    def __len__(self) -> int:
        return len(self.samples)

    @property
    def duration_s(self) -> float:
        return len(self.samples) / self.sample_rate_hz if self.sample_rate_hz else 0.0

    def derived(self, samples: np.ndarray, sample_rate_hz: float | None = None, center_freq_hz: float | None = None) -> "IQ":
        return IQ(samples, self.sample_rate_hz if sample_rate_hz is None else sample_rate_hz,
                  self.center_freq_hz if center_freq_hz is None else center_freq_hz, self.simulated, self.source)

    def __repr__(self) -> str:
        tag = ", simulated" if self.simulated else ""
        return (f"IQ({len(self.samples)} samples, {self.sample_rate_hz / 1e6:g} MS/s, "
                f"centre {self.center_freq_hz / 1e6:g} MHz{tag})")


def demodulate(iq: IQ, mode: str = "wbfm", offset_hz: float = 0.0, audio_rate: float = 48000.0,
               bandwidth_hz: float | None = None) -> tuple[np.ndarray, float]:
    """Audio of the station *offset_hz* from the centre of *iq*: ``(samples, rate)``. Modes: wbfm, nbfm, am."""
    defaults = {"wbfm": (200e3, 240e3), "nbfm": (12.5e3, 48e3), "am": (10e3, 48e3)}
    if mode not in defaults:
        raise ValueError(f"unknown demodulator {mode!r}; known: wbfm, nbfm, am")
    width, wanted_rate = defaults[mode]
    width = float(bandwidth_hz or width)
    rate = iq.sample_rate_hz
    if abs(offset_hz) + width / 2 > rate / 2:
        raise ValueError(f"a {width / 1e3:g} kHz channel at {offset_hz / 1e3:+g} kHz is outside the "
                         f"{rate / 1e6:g} MHz that was received")
    decimation = max(1, int(rate // max(wanted_rate, width * 1.2)))
    channel_rate = rate / decimation
    taps = dsp.low_pass(1.0, rate, width / 2, min(width / 4, (channel_rate - width) / 2 if channel_rate > width else width / 4))
    channel = dsp.FreqXlatingFir(taps, decimation, offset_hz, rate).process(iq.samples)
    audio_rate = min(audio_rate, channel_rate)
    if mode == "wbfm":
        demod: Any = dsp.FmDemod(channel_rate, audio_rate, 75000.0, 50e-6, 15000.0)
    elif mode == "nbfm":
        demod = dsp.FmDemod(channel_rate, audio_rate, 5000.0, 750e-6, 3000.0)
    else:
        demod = dsp.AmDemod(channel_rate, audio_rate)
    return demod.process(channel), float(demod.audio_rate)


def reduce_spectrum(freqs: np.ndarray, level_db: np.ndarray, max_bins: int) -> tuple[np.ndarray, np.ndarray]:
    """At most *max_bins* points for a plot; each keeps the highest level of the bins it stands for."""
    n = len(level_db)
    if n <= max_bins:
        return freqs, level_db
    group = -(-n // max_bins)
    usable = n // group * group
    return (freqs[:usable].reshape(-1, group).mean(axis=1), level_db[:usable].reshape(-1, group).max(axis=1))


def write_recording(folder: pathlib.Path, name: str, iq: IQ, fmt: str = "cs8") -> dict[str, Any]:
    """An IQ file and a JSON file beside it that says what is in it."""
    from pyontrust.sdr.blocks import write_iq_file

    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.{fmt}"
    write_iq_file(path, iq.samples, fmt)
    meta = {"file": path.name, "format": fmt, "sample_rate_hz": iq.sample_rate_hz, "center_freq_hz": iq.center_freq_hz,
            "samples": len(iq), "duration_s": round(iq.duration_s, 6), "simulated": iq.simulated, "source": iq.source,
            "recorded": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    path.with_suffix(".json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return dict(meta, path=str(path))


def read_recording_meta(path: pathlib.Path) -> dict[str, Any]:
    """What the JSON file beside a recording says, or nothing."""
    try:
        meta = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        return meta if isinstance(meta, dict) else {}
    except (OSError, ValueError):
        return {}


class Receiver:
    """The radio, a thread that keeps a live spectrum of it, and captures."""

    def __init__(self) -> None:
        self._state = threading.RLock()                        # start, stop, settings
        self._io = threading.Lock()                            # whoever reads from the device
        self._data = threading.Lock()                          # the spectrum the live thread leaves for the readers
        self._device: Any = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.source = "hackrf"
        self.config = HackRFConfig()
        self.fft_size = 2048
        self.average = 0.6
        self.error: str | None = None
        self._power: np.ndarray | None = None
        self._hold: np.ndarray | None = None
        self._frame = 0
        self._level_db = float("-inf")
        self._clipping = 0.0

    # ── live view ───────────────────────────────────────────────────

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self, source: str, config: HackRFConfig, fft_size: int = 2048, average: float = 0.6) -> None:
        """Start the live view, or give a running one new settings."""
        if fft_size < 64 or fft_size > 65536 or fft_size & (fft_size - 1):
            raise ValueError("the FFT size is a power of two from 64 to 65536")
        config = config.checked()
        with self._state:
            self.stop()
            device = open_device(source, config)
            device.start_stream()
            self._device, self.source, self.config = device, source, config
            self.fft_size, self.average = int(fft_size), min(max(float(average), 0.0), 0.98)
            self.error = None
            with self._data:
                self._power = self._hold = None
                self._frame = 0
            self._stop.clear()
            self._thread = threading.Thread(target=self._live, args=(device,), name="sdr-live", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._state:
            self._stop.set()
            thread, self._thread = self._thread, None
            if thread:
                thread.join(timeout=8)
            device, self._device = self._device, None
            if device is not None:
                device.close()

    def _live(self, device: Any) -> None:
        period = 1.0 / 20.0
        while not self._stop.is_set():
            began = time.monotonic()
            try:
                with self._io:
                    rate = device.config.sample_rate_hz
                    count = int(max(self.fft_size * 4, min(rate * period, self.fft_size * 16)))
                    samples = device.read_latest(count, 5.0)
                parts = samples.view(np.float32)
                # without the offset of the converter, which would stand in the middle as the strongest "signal"
                power = dsp.power_spectrum(samples - samples.mean(), self.fft_size, max_frames=16)
                with self._data:
                    same = self._power is not None and len(self._power) == len(power)
                    self._power = self.average * self._power + (1 - self.average) * power if same else power
                    self._hold = np.maximum(self._hold, power) if same and self._hold is not None else power.copy()
                    self._level_db = float(dsp.to_db(float(np.mean(parts.astype(np.float64) ** 2)) * 2))
                    self._clipping = float(np.mean(np.abs(parts) >= 0.99))
                    self._frame += 1
            except Exception as exc:                           # the device went away: say so and end the view
                self.error = str(exc)
                break
            left = period - (time.monotonic() - began)
            if left > 0:
                self._stop.wait(left)

    def clear_hold(self) -> None:
        with self._data:
            self._hold = None if self._power is None else self._power.copy()

    def status(self) -> dict[str, Any]:
        device = self._device
        return {"running": self.running, "source": self.source, "simulated": self.source == "simulated",
                "config": asdict(self.config), "fft_size": self.fft_size, "average": self.average, "error": self.error,
                "frame": self._frame, "dropped_samples": getattr(device, "dropped_samples", 0) if device is not None else 0}

    def spectrum(self, max_bins: int = 1024, peaks: int = 5) -> dict[str, Any]:
        """The live spectrum for a plot: levels in dBFS, the peak hold, the strongest peaks."""
        with self._data:
            power, hold = self._power, self._hold
            frame, level, clipping, config, fft_size = self._frame, self._level_db, self._clipping, self.config, self.fft_size
        out = self.status()
        if power is None:
            return dict(out, freq_hz=[], level_db=[], hold_db=[], peaks=[])
        freqs = dsp.spectrum_frequencies(len(power), config.sample_rate_hz, config.freq_hz)
        level_db = dsp.to_db(power)
        found = dsp.find_peaks(freqs, level_db, peaks)
        plot_f, plot_level = reduce_spectrum(freqs, level_db, max_bins)
        _, plot_hold = reduce_spectrum(freqs, dsp.to_db(hold if hold is not None else power), max_bins)
        return dict(out, frame=frame, freq_hz=plot_f.tolist(), level_db=np.round(plot_level, 2).tolist(),
                    hold_db=np.round(plot_hold, 2).tolist(), peaks=found, level_dbfs=round(level, 2),
                    clipping=round(clipping, 5), noise_floor_db=round(float(np.median(level_db)), 2),
                    bin_hz=config.sample_rate_hz / fft_size)

    # ── captures ────────────────────────────────────────────────────

    def capture(self, num_samples: int, source: str | None = None, config: HackRFConfig | None = None) -> IQ:
        """*num_samples* samples in one piece. Without *source* and *config*: with the settings of the live view."""
        num_samples = int(num_samples)
        if not 1 <= num_samples <= MAX_CAPTURE_SAMPLES:
            raise ValueError(f"a capture has 1 … {MAX_CAPTURE_SAMPLES} samples")
        with self._state:
            source = source or self.source
            config = (config or self.config).checked()
            timeout = 5.0 + 2.0 * num_samples / config.sample_rate_hz
            device = self._device if self.running else None
            if device is not None and source != self.source:
                raise HackRFError(f"the live view is on the {self.source} source; stop it to capture from {source}")
            if device is None:
                one_shot = open_device(source, config)
                try:
                    samples = one_shot.capture(num_samples, timeout)
                finally:
                    one_shot.close()
        if device is not None:                                 # from the running stream; the live view waits meanwhile
            with self._io:
                live = device.config
                retune = config != live
                try:
                    if retune:
                        device.configure(config)
                    samples = device.read_latest(num_samples, timeout)
                finally:
                    if retune:
                        device.configure(live)
        return IQ(samples, config.sample_rate_hz, config.freq_hz, source == "simulated", source)

    def sweep(self, start_mhz: int, stop_mhz: int, bin_width_hz: int = 1_000_000, sweeps: int = 1,
              source: str | None = None, config: HackRFConfig | None = None) -> dict[str, np.ndarray]:
        """A wide sweep; the live view is stopped for it and started again."""
        with self._state:
            source = source or self.source
            config = (config or self.config).checked()
            resume = (self.source, self.config, self.fft_size, self.average) if self.running else None
            self.stop()
            try:
                device = open_device(source, config)
                try:
                    return device.sweep(start_mhz, stop_mhz, bin_width_hz, sweeps)
                finally:
                    device.close()
            finally:
                if resume:
                    self.start(*resume)


_receiver: Receiver | None = None
_receiver_lock = threading.Lock()


def get_receiver() -> Receiver:
    """The receiver of this process."""
    global _receiver
    with _receiver_lock:
        if _receiver is None:
            _receiver = Receiver()
        return _receiver
