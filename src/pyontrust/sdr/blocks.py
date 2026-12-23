"""The blocks of a flowgraph: sources, filters, demodulators, sinks and probes.

Names follow GNU Radio where there is a counterpart (given in each docstring), so a flowgraph drawn in GNU Radio
Companion can be written down here block by block.
"""
from __future__ import annotations

import math
import pathlib
import threading
import time
import wave
from fractions import Fraction
from typing import Any, Callable

import numpy as np

from pyontrust.sdr import dsp
from pyontrust.sdr.flowgraph import Block, Sink, Source
from pyontrust.sdr.hackrf import HackRFConfig, HackRFOne, bytes_to_iq, iq_to_bytes, open_device

C64, F32 = np.complex64, np.float32

#: sample formats of IQ files: name → (NumPy type of one component, full scale)
IQ_FORMATS = {"cs8": (np.int8, 128.0), "cu8": (np.uint8, 128.0), "cs16": (np.dtype("<i2"), 32768.0), "cf32": (np.dtype("<f4"), 1.0)}


def iq_format_of(path: str | pathlib.Path, fmt: str = "auto") -> str:
    """The format *fmt*, or with ``"auto"`` the one the file name says (``.cs8``, ``.cu8``, ``.cs16``, ``.cf32``)."""
    if fmt != "auto":
        if fmt not in IQ_FORMATS:
            raise ValueError(f"unknown IQ format {fmt!r}; known: {', '.join(IQ_FORMATS)}")
        return fmt
    suffix = pathlib.Path(path).suffix.lower().lstrip(".")
    return {"cs8": "cs8", "iq": "cs8", "cu8": "cu8", "cs16": "cs16", "cf32": "cf32", "cfile": "cf32", "fc32": "cf32"}.get(suffix, "cs8")


def read_iq_file(path: str | pathlib.Path, fmt: str = "auto", max_samples: int | None = None, offset: int = 0) -> np.ndarray:
    """An IQ recording as ``complex64`` within ±1."""
    fmt = iq_format_of(path, fmt)
    kind, scale = IQ_FORMATS[fmt]
    item = np.dtype(kind).itemsize * 2
    raw = np.fromfile(path, dtype=kind, count=-1 if max_samples is None else int(max_samples) * 2, offset=int(offset) * item)
    return _to_complex(raw, fmt, scale)


def _to_complex(raw: np.ndarray, fmt: str, scale: float) -> np.ndarray:
    raw = raw[:len(raw) & ~1]
    if fmt == "cf32":
        return np.ascontiguousarray(raw, dtype=F32).view(C64)
    if fmt == "cs8":
        return bytes_to_iq(raw)
    values = raw.astype(F32)
    if fmt == "cu8":
        values -= F32(127.5)
    values *= F32(1.0 / scale)
    return values.view(C64)


def write_iq_file(path: str | pathlib.Path, samples: Any, fmt: str = "auto", append: bool = False) -> int:
    """Write ``complex64`` samples as an IQ recording; returns the number of samples."""
    fmt = iq_format_of(path, fmt)
    data = _from_complex(np.ascontiguousarray(samples, dtype=C64), fmt)
    with open(path, "ab" if append else "wb") as handle:
        handle.write(data)
    return len(samples)


def _from_complex(samples: np.ndarray, fmt: str) -> bytes:
    if fmt == "cf32":
        return samples.astype(C64).tobytes()
    if fmt == "cs8":
        return iq_to_bytes(samples)
    kind, scale = IQ_FORMATS[fmt]
    parts = samples.view(F32) * scale
    if fmt == "cu8":
        return np.clip(np.rint(parts + 127.5), 0, 255).astype(np.uint8).tobytes()
    return np.clip(np.rint(parts), -scale, scale - 1).astype(kind).tobytes()


def write_wav(path: str | pathlib.Path, audio: Any, sample_rate: float, normalise: bool = True) -> None:
    """Real samples as a 16-bit mono WAV file; *normalise* brings the loudest sample to 90 % of full scale."""
    audio = np.asarray(audio, dtype=np.float64)
    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    if normalise and peak > 0:
        audio = audio * (0.9 / peak)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(int(round(sample_rate)))
        out.writeframes(np.clip(np.rint(audio * 32767.0), -32768, 32767).astype("<i2").tobytes())


# ── Sources ─────────────────────────────────────────────────────────────

class SignalSource(Source):
    """A generated waveform (``analog.sig_source_x``): ``cosine``, ``sine``, ``square``, ``triangle``, ``sawtooth``, ``constant``."""

    def __init__(self, sample_rate: float, waveform: str = "cosine", frequency: float = 1000.0, amplitude: float = 1.0,
                 offset: complex = 0.0, complex_output: bool = True) -> None:
        super().__init__()
        if waveform not in ("cosine", "sine", "square", "triangle", "sawtooth", "constant"):
            raise ValueError(f"unknown waveform {waveform!r}")
        self.sample_rate, self.waveform, self.frequency = float(sample_rate), waveform, float(frequency)
        self.amplitude, self.offset, self.complex_output = float(amplitude), offset, complex_output
        self._position = 0

    def start(self) -> None:
        self._position = 0

    def work(self, count: int) -> np.ndarray:
        cycles = (self._position + np.arange(count, dtype=np.float64)) * (self.frequency / self.sample_rate)
        self._position += count
        phase = cycles - np.floor(cycles)                      # 0 … 1 within the period
        if self.waveform == "constant":
            real = np.ones(count)
            imag = np.zeros(count)
        elif self.waveform in ("cosine", "sine"):
            angle = 2.0 * np.pi * phase
            real, imag = (np.cos(angle), np.sin(angle)) if self.waveform == "cosine" else (np.sin(angle), -np.cos(angle))
        else:
            shape: Callable[[np.ndarray], np.ndarray] = {
                "square": lambda p: np.where(p < 0.5, 1.0, -1.0),
                "triangle": lambda p: 1.0 - 4.0 * np.abs(p - 0.5),
                "sawtooth": lambda p: 2.0 * p - 1.0,
            }[self.waveform]
            real = shape(phase)
            imag = shape((phase + 0.75) % 1.0)                 # a quarter of a period behind
        if self.complex_output:
            out = np.empty(count, dtype=C64)
            out.real, out.imag = real * self.amplitude, imag * self.amplitude
            return out + C64(self.offset) if self.offset else out
        return (real * self.amplitude + float(np.real(self.offset))).astype(F32)


class NoiseSource(Source):
    """Gaussian noise of standard deviation *amplitude* (``analog.noise_source_x``)."""

    def __init__(self, amplitude: float = 1.0, seed: int | None = 0, complex_output: bool = True) -> None:
        super().__init__()
        self.amplitude, self.complex_output, self._seed = float(amplitude), complex_output, seed
        self._rng = np.random.default_rng(seed)

    def start(self) -> None:
        self._rng = np.random.default_rng(self._seed)

    def work(self, count: int) -> np.ndarray:
        if self.complex_output:
            parts = self._rng.standard_normal(2 * count, dtype=F32) * F32(self.amplitude / math.sqrt(2.0))
            return parts.view(C64)
        return self._rng.standard_normal(count, dtype=F32) * F32(self.amplitude)


class VectorSource(Source):
    """Samples from an array (``blocks.vector_source_x``)."""

    def __init__(self, data: Any, repeat: bool = False) -> None:
        super().__init__()
        self.data = dsp._as_stream(data)
        self.repeat = repeat
        self._position = 0

    def start(self) -> None:
        self._position = 0

    def work(self, count: int) -> np.ndarray | None:
        if not len(self.data):
            return None
        if self._position >= len(self.data):
            if not self.repeat:
                return None
            self._position = 0
        out = self.data[self._position:self._position + count]
        self._position += len(out)
        return out


class FileSource(Source):
    """An IQ recording (``blocks.file_source`` with the conversion to complex that follows it)."""

    def __init__(self, path: str | pathlib.Path, fmt: str = "auto", repeat: bool = False) -> None:
        super().__init__()
        self.path = pathlib.Path(path)
        self.fmt = iq_format_of(path, fmt)
        self.repeat = repeat
        self._handle: Any = None

    def start(self) -> None:
        self._handle = open(self.path, "rb")

    def stop(self) -> None:
        if self._handle:
            self._handle.close()
            self._handle = None

    def work(self, count: int) -> np.ndarray | None:
        kind, scale = IQ_FORMATS[self.fmt]
        raw = np.fromfile(self._handle, dtype=kind, count=count * 2)
        if len(raw) < 2:
            if not self.repeat or self._handle.tell() == 0:
                return None
            self._handle.seek(0)
            raw = np.fromfile(self._handle, dtype=kind, count=count * 2)
            if len(raw) < 2:
                return None
        return _to_complex(raw, self.fmt, scale)


class HackRFSource(Source):
    """Samples from a HackRF One (``osmosdr.source``). ``source="simulated"`` gives a made-up band instead."""

    def __init__(self, config: HackRFConfig | None = None, source: str = "hackrf", timeout_s: float = 5.0) -> None:
        super().__init__()
        self.config = (config or HackRFConfig()).checked()
        self.source, self.timeout_s = source, timeout_s
        self.device: Any = None

    @property
    def simulated(self) -> bool:
        return self.source == "simulated"

    def start(self) -> None:
        self.device = open_device(self.source, self.config)
        self.device.start_stream()

    def stop(self) -> None:
        if self.device is not None:
            self.device.stop_stream()

    def work(self, count: int) -> np.ndarray:
        return self.device.read_iq(count, self.timeout_s)

    @property
    def dropped_samples(self) -> int:
        return self.device.dropped_samples if self.device is not None else 0


# ── Flow control ────────────────────────────────────────────────────────

class Head(Block):
    """Lets *count* samples through and then ends the flowgraph (``blocks.head``)."""

    def __init__(self, count: int) -> None:
        super().__init__()
        self.count = int(count)
        self._left = self.count

    def start(self) -> None:
        self._left = self.count

    def work(self, x: np.ndarray) -> np.ndarray:
        out = x[:self._left]
        self._left -= len(out)
        if self._left <= 0:
            self.finished = True
        return out


class Throttle(Block):
    """Holds the stream back to *sample_rate* (``blocks.throttle``); only for flowgraphs without hardware."""

    def __init__(self, sample_rate: float) -> None:
        super().__init__()
        self.sample_rate = float(sample_rate)
        self._began = 0.0
        self._passed = 0

    def start(self) -> None:
        self._began, self._passed = time.perf_counter(), 0

    def work(self, x: np.ndarray) -> np.ndarray:
        self._passed += len(x)
        ahead = self._passed / self.sample_rate - (time.perf_counter() - self._began)
        if ahead > 0:
            time.sleep(ahead)
        return x


# ── Arithmetic ──────────────────────────────────────────────────────────

class Map(Block):
    """Any function of a whole array that keeps its length."""

    def __init__(self, function: Callable[[np.ndarray], np.ndarray], name: str = "Map") -> None:
        super().__init__()
        self._function, self._name = function, name

    @property
    def name(self) -> str:
        return self._name

    def work(self, x: np.ndarray) -> np.ndarray:
        return self._function(x)


def MultiplyConst(k: complex) -> Map:
    """``blocks.multiply_const_xx``"""
    factor = C64(k) if isinstance(k, complex) else F32(k)
    return Map(lambda x: x * factor, "MultiplyConst")


def AddConst(k: complex) -> Map:
    """``blocks.add_const_xx``"""
    term = C64(k) if isinstance(k, complex) else F32(k)
    return Map(lambda x: x + term, "AddConst")


def ComplexToMag() -> Map:
    """``blocks.complex_to_mag``"""
    return Map(lambda x: np.abs(x).astype(F32), "ComplexToMag")


def ComplexToMagSquared() -> Map:
    """``blocks.complex_to_mag_squared``"""
    return Map(lambda x: (x.real * x.real + x.imag * x.imag).astype(F32), "ComplexToMagSquared")


def ComplexToReal() -> Map:
    """``blocks.complex_to_real``"""
    return Map(lambda x: np.ascontiguousarray(x.real, dtype=F32), "ComplexToReal")


def ComplexToArg() -> Map:
    """``blocks.complex_to_arg``"""
    return Map(lambda x: np.angle(x).astype(F32), "ComplexToArg")


def Conjugate() -> Map:
    """``blocks.conjugate_cc``"""
    return Map(np.conj, "Conjugate")


class Add(Block):
    """Sum of its inputs (``blocks.add_xx``)."""

    def __init__(self, inputs: int = 2) -> None:
        super().__init__()
        self.inputs = int(inputs)

    def work(self, *xs: np.ndarray) -> np.ndarray:
        out = xs[0].copy()
        for x in xs[1:]:
            out = out + x
        return out


class Multiply(Block):
    """Product of its inputs (``blocks.multiply_xx``): a mixer."""

    def __init__(self, inputs: int = 2) -> None:
        super().__init__()
        self.inputs = int(inputs)

    def work(self, *xs: np.ndarray) -> np.ndarray:
        out = xs[0].copy()
        for x in xs[1:]:
            out = out * x
        return out


# ── Kernels as blocks ───────────────────────────────────────────────────

class _Kernel(Block):
    """A block around one of the stream kernels of :mod:`pyontrust.sdr.dsp`."""

    def __init__(self, kernel: Any) -> None:
        super().__init__()
        self.kernel = kernel
        self.rate = getattr(kernel, "rate", Fraction(1))

    def work(self, x: np.ndarray) -> np.ndarray:
        return self.kernel.process(x)


class FirFilter(_Kernel):
    """``filter.fir_filter_xxx``: FIR filter, optionally decimating."""

    def __init__(self, taps: Any, decimation: int = 1) -> None:
        super().__init__(dsp.FirFilter(taps, decimation))


class LowPassFilter(_Kernel):
    """``low_pass_filter`` of GNU Radio Companion: a designed low-pass, optionally decimating."""

    def __init__(self, sample_rate: float, cutoff: float, transition_width: float, decimation: int = 1, gain: float = 1.0,
                 window: str = "hamming") -> None:
        super().__init__(dsp.FirFilter(dsp.low_pass(gain, sample_rate, cutoff, transition_width, window), decimation))


class BandPassFilter(_Kernel):
    """``band_pass_filter`` of GNU Radio Companion; for complex input the band may be on either side of the centre."""

    def __init__(self, sample_rate: float, low: float, high: float, transition_width: float, decimation: int = 1,
                 gain: float = 1.0, complex_taps: bool = False) -> None:
        design = dsp.complex_band_pass if complex_taps else dsp.band_pass
        super().__init__(dsp.FirFilter(design(gain, sample_rate, low, high, transition_width), decimation))


class FreqXlatingFirFilter(_Kernel):
    """``filter.freq_xlating_fir_filter_ccx``: tune to a channel, filter it out and decimate."""

    def __init__(self, taps: Any, decimation: int, center_freq: float, sample_rate: float) -> None:
        super().__init__(dsp.FreqXlatingFir(taps, decimation, center_freq, sample_rate))

    def set_center_freq(self, center_freq: float) -> None:
        self.kernel.set_center_freq(center_freq)


class RationalResampler(_Kernel):
    """``filter.rational_resampler_xxx``"""

    def __init__(self, interpolation: int, decimation: int, taps: Any = None, fractional_bw: float = 0.4) -> None:
        super().__init__(dsp.RationalResampler(interpolation, decimation, taps, fractional_bw))


class Rotator(_Kernel):
    """``blocks.rotator_cc``: shift the spectrum by *frequency* Hz."""

    def __init__(self, frequency: float, sample_rate: float) -> None:
        super().__init__(dsp.Rotator(frequency, sample_rate))


class QuadratureDemod(_Kernel):
    """``analog.quadrature_demod_cf``"""

    def __init__(self, gain: float = 1.0) -> None:
        super().__init__(dsp.QuadratureDemod(gain))


class Agc(_Kernel):
    """``analog.agc_xx`` (feed-forward here)."""

    def __init__(self, sample_rate: float, reference: float = 1.0, attack_s: float = 0.01, max_gain: float = 65536.0) -> None:
        super().__init__(dsp.Agc(sample_rate, reference, attack_s, max_gain))


class DcBlocker(_Kernel):
    """``filter.dc_blocker_xx``"""

    def __init__(self, sample_rate: float, time_constant_s: float = 0.002) -> None:
        super().__init__(dsp.DcBlocker(sample_rate, time_constant_s))


class PowerSquelch(_Kernel):
    """``analog.pwr_squelch_xx`` (without gating the stream: it gives zeros while closed)."""

    def __init__(self, sample_rate: float, threshold_db: float = -50.0, time_constant_s: float = 0.005) -> None:
        super().__init__(dsp.PowerSquelch(sample_rate, threshold_db, time_constant_s))


class WbfmReceive(_Kernel):
    """``analog.wfm_rcv``: broadcast FM (75 kHz deviation) from a channel at 0 Hz to audio."""

    def __init__(self, channel_rate: float, audio_rate: float = 48000.0, tau: float = 50e-6) -> None:
        kernel = dsp.FmDemod(channel_rate, audio_rate, 75000.0, tau, 15000.0)
        super().__init__(kernel)
        self.rate = Fraction(kernel.audio_rate / channel_rate).limit_denominator(2000)
        self.audio_rate = kernel.audio_rate


class NbfmReceive(_Kernel):
    """``analog.nbfm_rx``: narrow-band FM (5 kHz deviation) from a channel at 0 Hz to audio."""

    def __init__(self, channel_rate: float, audio_rate: float = 16000.0, deviation: float = 5000.0) -> None:
        kernel = dsp.FmDemod(channel_rate, audio_rate, deviation, 750e-6, 3000.0)
        super().__init__(kernel)
        self.rate = Fraction(kernel.audio_rate / channel_rate).limit_denominator(2000)
        self.audio_rate = kernel.audio_rate


class AmDemod(_Kernel):
    """``analog.am_demod_cf``: envelope detector from a channel at 0 Hz to audio."""

    def __init__(self, channel_rate: float, audio_rate: float = 16000.0, audio_cutoff: float = 5000.0) -> None:
        kernel = dsp.AmDemod(channel_rate, audio_rate, audio_cutoff)
        super().__init__(kernel)
        self.rate = Fraction(kernel.audio_rate / channel_rate).limit_denominator(2000)
        self.audio_rate = kernel.audio_rate


# ── Sinks and probes ────────────────────────────────────────────────────

class NullSink(Sink):
    """``blocks.null_sink``"""

    def work(self, x: np.ndarray) -> None:
        return None


class VectorSink(Sink):
    """Keeps everything it gets (``blocks.vector_sink_x``); *limit* keeps only the newest samples."""

    def __init__(self, limit: int | None = None) -> None:
        super().__init__()
        self.limit = limit
        self._chunks: list[np.ndarray] = []
        self._count = 0

    def start(self) -> None:
        self._chunks, self._count = [], 0

    def work(self, x: np.ndarray) -> None:
        self._chunks.append(np.array(x))
        self._count += len(x)
        while self.limit and len(self._chunks) > 1 and self._count - len(self._chunks[0]) >= self.limit:
            self._count -= len(self._chunks.pop(0))

    @property
    def data(self) -> np.ndarray:
        if not self._chunks:
            return np.empty(0, dtype=C64)
        joined = np.concatenate(self._chunks)
        return joined[-self.limit:] if self.limit else joined


class FileSink(Sink):
    """Writes an IQ recording (``blocks.file_sink``)."""

    def __init__(self, path: str | pathlib.Path, fmt: str = "auto") -> None:
        super().__init__()
        self.path = pathlib.Path(path)
        self.fmt = iq_format_of(path, fmt)
        self._handle: Any = None
        self.samples = 0

    def start(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = open(self.path, "wb")
        self.samples = 0

    def stop(self) -> None:
        if self._handle:
            self._handle.close()
            self._handle = None

    def work(self, x: np.ndarray) -> None:
        self._handle.write(_from_complex(np.ascontiguousarray(x, dtype=C64), self.fmt))
        self.samples += len(x)


class WavFileSink(Sink):
    """Writes real samples as a 16-bit mono WAV file (``blocks.wavfile_sink``)."""

    def __init__(self, path: str | pathlib.Path, sample_rate: float, gain: float = 1.0) -> None:
        super().__init__()
        self.path, self.sample_rate, self.gain = pathlib.Path(path), float(sample_rate), float(gain)
        self._out: Any = None

    def start(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._out = wave.open(str(self.path), "wb")
        self._out.setnchannels(1)
        self._out.setsampwidth(2)
        self._out.setframerate(int(round(self.sample_rate)))

    def stop(self) -> None:
        if self._out:
            self._out.close()
            self._out = None

    def work(self, x: np.ndarray) -> None:
        scaled = np.asarray(x, dtype=np.float64) * (self.gain * 32767.0)
        self._out.writeframes(np.clip(np.rint(scaled), -32768, 32767).astype("<i2").tobytes())


class HackRFSink(Sink):
    """Transmits through a HackRF One when the flowgraph ends (``osmosdr.sink``).

    This puts a signal on the air: see :meth:`pyontrust.sdr.hackrf.HackRFOne.transmit`.
    """

    def __init__(self, config: HackRFConfig, tx_vga_gain_db: int = 0) -> None:
        super().__init__()
        self.config, self.tx_vga_gain_db = config.checked(), int(tx_vga_gain_db)
        self._chunks: list[np.ndarray] = []
        self.transmitted = 0

    def start(self) -> None:
        self._chunks, self.transmitted = [], 0

    def work(self, x: np.ndarray) -> None:
        self._chunks.append(np.array(x, dtype=C64))

    def stop(self) -> None:
        if self._chunks:
            chunks, self._chunks = self._chunks, []
            self.transmitted = HackRFOne(self.config).transmit(np.concatenate(chunks), self.tx_vga_gain_db)


class SpectrumProbe(Sink):
    """Averaged spectrum of what passes (``qtgui.freq_sink_x`` without the window): read :meth:`latest` from anywhere."""

    def __init__(self, sample_rate: float, fft_size: int = 1024, center_freq: float = 0.0, average: float = 0.5,
                 window: str = "blackmanharris", max_frames: int = 16) -> None:
        super().__init__()
        self.sample_rate, self.fft_size, self.center_freq = float(sample_rate), int(fft_size), float(center_freq)
        self.average, self.window, self.max_frames = float(average), window, int(max_frames)
        self._power: np.ndarray | None = None
        self._lock = threading.Lock()
        self.updates = 0

    def start(self) -> None:
        with self._lock:
            self._power, self.updates = None, 0

    def work(self, x: np.ndarray) -> None:
        if len(x) < self.fft_size:
            return
        power = dsp.power_spectrum(x, self.fft_size, self.window, max_frames=self.max_frames)
        with self._lock:
            keep = self.average if self._power is not None and len(self._power) == len(power) else 0.0
            self._power = power if not keep else keep * self._power + (1.0 - keep) * power
            self.updates += 1
            self._complex = bool(np.iscomplexobj(x))

    def latest(self) -> dict[str, np.ndarray] | None:
        """``{"freq_hz": …, "level_db": …}`` in dBFS, or None before the first samples."""
        with self._lock:
            if self._power is None:
                return None
            power, is_complex = self._power.copy(), self._complex
        freqs = dsp.spectrum_frequencies(self.fft_size, self.sample_rate, self.center_freq, is_complex)
        return {"freq_hz": freqs, "level_db": dsp.to_db(power)}


class WaterfallProbe(Sink):
    """The last *rows* spectra (``qtgui.waterfall_sink_x`` without the window), newest last."""

    def __init__(self, sample_rate: float, fft_size: int = 512, rows: int = 100, center_freq: float = 0.0) -> None:
        super().__init__()
        self.sample_rate, self.fft_size, self.rows, self.center_freq = float(sample_rate), int(fft_size), int(rows), float(center_freq)
        self._rows: list[np.ndarray] = []
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            self._rows = []

    def work(self, x: np.ndarray) -> None:
        if len(x) < self.fft_size:
            return
        row = dsp.to_db(dsp.power_spectrum(x, self.fft_size, max_frames=8))
        with self._lock:
            self._rows.append(row)
            del self._rows[:-self.rows]

    def latest(self) -> np.ndarray:
        with self._lock:
            return np.array(self._rows)


class PowerProbe(Sink):
    """Mean power of the last chunk in dBFS (``analog.probe_avg_mag_sqrd_x``)."""

    def __init__(self) -> None:
        super().__init__()
        self.level_db = float("-inf")

    def work(self, x: np.ndarray) -> None:
        self.level_db = dsp.channel_power_db(x)
