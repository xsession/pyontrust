"""Streaming DSP kernels: what GNU Radio's ``filter``, ``analog`` and ``fft`` modules do, on whole NumPy arrays.

Every kernel is an object that is fed one chunk of samples after the other and keeps what it needs between them
(filter history, oscillator phase), so that the result does not depend on where the stream was cut. Complex samples
stay ``complex64`` and real ones ``float32`` all the way.

Where the speed comes from:

* a filter that decimates computes only the samples it keeps (polyphase, :class:`PolyphaseFir`);
* a long filter that does not decimate much is done in the frequency domain (overlap-add);
* the frequency translating filter rotates its taps once and the samples after decimation, not before;
* loops with feedback per sample (AGC, squelch, de-emphasis) are single-pole filters here, done in C.
"""
from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

import numpy as np
from scipy import fft as _fft
from scipy import signal as _signal

C64 = np.complex64
F32 = np.float32

#: stop-band attenuation a window gives, dB (as GNU Radio's firdes has it)
_WINDOW_ATTENUATION = {"hamming": 53.0, "hann": 44.0, "blackman": 74.0, "rectangular": 21.0, "blackmanharris": 92.0}
_WINDOW_SCIPY = {"rectangular": "boxcar"}

#: taps per kept sample above which a filter is done with FFTs
FFT_FILTER_THRESHOLD = 3


def _as_stream(x: Any) -> np.ndarray:
    """*x* as a contiguous ``complex64`` or ``float32`` array."""
    a = np.asarray(x)
    kind = C64 if np.iscomplexobj(a) else F32
    return np.ascontiguousarray(a, dtype=kind)


# ── Filter design (firdes) ──────────────────────────────────────────────

def tap_count(sample_rate: float, transition_width: float, window: str = "hamming") -> int:
    """How many taps a windowed filter needs for *transition_width*; always odd."""
    if transition_width <= 0 or sample_rate <= 0:
        raise ValueError("sample rate and transition width must be positive")
    n = int(_WINDOW_ATTENUATION.get(window, 53.0) * sample_rate / (22.0 * transition_width))
    return max(3, n | 1)


def _window(window: str) -> str:
    return _WINDOW_SCIPY.get(window, window)


def _check_band(sample_rate: float, *edges: float) -> None:
    for edge in edges:
        if not 0 < edge < sample_rate / 2:
            raise ValueError(f"{edge:g} Hz is not between 0 and half the sample rate ({sample_rate / 2:g} Hz)")


def low_pass(gain: float, sample_rate: float, cutoff: float, transition_width: float, window: str = "hamming") -> np.ndarray:
    _check_band(sample_rate, cutoff)
    n = tap_count(sample_rate, transition_width, window)
    return (gain * _signal.firwin(n, cutoff, window=_window(window), fs=sample_rate)).astype(F32)


def high_pass(gain: float, sample_rate: float, cutoff: float, transition_width: float, window: str = "hamming") -> np.ndarray:
    _check_band(sample_rate, cutoff)
    n = tap_count(sample_rate, transition_width, window)
    return (gain * _signal.firwin(n, cutoff, window=_window(window), fs=sample_rate, pass_zero=False)).astype(F32)


def band_pass(gain: float, sample_rate: float, low: float, high: float, transition_width: float,
              window: str = "hamming") -> np.ndarray:
    _check_band(sample_rate, low, high)
    if low >= high:
        raise ValueError("the low edge of a band must be below the high one")
    n = tap_count(sample_rate, transition_width, window)
    return (gain * _signal.firwin(n, [low, high], window=_window(window), fs=sample_rate, pass_zero=False)).astype(F32)


def band_reject(gain: float, sample_rate: float, low: float, high: float, transition_width: float,
                window: str = "hamming") -> np.ndarray:
    _check_band(sample_rate, low, high)
    if low >= high:
        raise ValueError("the low edge of a band must be below the high one")
    n = tap_count(sample_rate, transition_width, window)
    return (gain * _signal.firwin(n, [low, high], window=_window(window), fs=sample_rate, pass_zero=True)).astype(F32)


def complex_band_pass(gain: float, sample_rate: float, low: float, high: float, transition_width: float,
                      window: str = "hamming") -> np.ndarray:
    """A band of a complex signal; the edges may be negative (below the centre frequency)."""
    if low >= high:
        raise ValueError("the low edge of a band must be below the high one")
    centre, half = (low + high) / 2.0, (high - low) / 2.0
    taps = low_pass(gain, sample_rate, half, transition_width, window)
    k = np.arange(len(taps)) - (len(taps) - 1) / 2.0
    return (taps * np.exp(2j * np.pi * centre / sample_rate * k)).astype(C64)


def root_raised_cosine(gain: float, sample_rate: float, symbol_rate: float, alpha: float, ntaps: int) -> np.ndarray:
    ntaps |= 1
    sps = sample_rate / symbol_rate
    t = (np.arange(ntaps) - (ntaps - 1) / 2.0) / sps
    taps = np.empty(ntaps)
    for i, ti in enumerate(t):
        if abs(ti) < 1e-12:
            taps[i] = 1.0 - alpha + 4 * alpha / np.pi
        elif alpha and abs(abs(4 * alpha * ti) - 1.0) < 1e-9:
            taps[i] = alpha / np.sqrt(2) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * alpha))
                                           + (1 - 2 / np.pi) * np.cos(np.pi / (4 * alpha)))
        else:
            taps[i] = ((np.sin(np.pi * ti * (1 - alpha)) + 4 * alpha * ti * np.cos(np.pi * ti * (1 + alpha)))
                       / (np.pi * ti * (1 - (4 * alpha * ti) ** 2)))
    return (gain * taps / taps.sum()).astype(F32)


def gaussian(gain: float, samples_per_symbol: float, bt: float, ntaps: int) -> np.ndarray:
    t = (np.arange(ntaps) - (ntaps - 1) / 2.0) / samples_per_symbol
    sigma = math.sqrt(math.log(2.0)) / (2 * math.pi * bt)
    taps = np.exp(-t * t / (2 * sigma * sigma))
    return (gain * taps / taps.sum()).astype(F32)


# ── FIR filters ─────────────────────────────────────────────────────────

class PolyphaseFir:
    """FIR filter that also resamples by ``up / down``; ``up = down = 1`` is a plain filter, ``up = 1`` a decimator.

    Output sample *j* is ``sum(taps[k] * u[j * down - k])``, where *u* is the whole input stream with ``up - 1``
    zeros put after every sample. Which chunks the stream arrives in makes no difference.
    """

    def __init__(self, taps: Any, up: int = 1, down: int = 1) -> None:
        if up < 1 or down < 1:
            raise ValueError("up and down must be at least 1")
        self.up, self.down = int(up), int(down)                # as given: the taps are made for this up rate
        self._history_len = 0
        self._history: np.ndarray | None = None
        self._consumed = 0                                     # input samples taken so far
        self.set_taps(taps)

    def set_taps(self, taps: Any) -> None:
        taps = np.asarray(taps)
        if taps.ndim != 1 or not len(taps):
            raise ValueError("a filter needs at least one tap")
        self.taps = np.ascontiguousarray(taps, dtype=C64 if np.iscomplexobj(taps) else F32)
        needed = -(-(len(self.taps) - 1) // self.up) + self.down
        if self._history is not None and needed != self._history_len:
            grown = np.zeros(needed, dtype=self._history.dtype)
            keep = min(needed, self._history_len)
            if keep:
                grown[-keep:] = self._history[-keep:]
            self._history = grown
        self._history_len = needed
        # FFTs pay off when many taps are spent on every sample that is kept
        self._use_fft = self.up == 1 and len(self.taps) / self.down >= FFT_FILTER_THRESHOLD

    def reset(self) -> None:
        self._history = None
        self._consumed = 0

    @property
    def rate(self) -> Fraction:
        return Fraction(self.up, self.down)

    def process(self, x: Any) -> np.ndarray:
        x = _as_stream(x)
        complex_out = np.iscomplexobj(x) or np.iscomplexobj(self.taps)
        n = len(x)
        if not n:
            return np.empty(0, dtype=C64 if complex_out else F32)
        if self._history is None:
            self._history = np.zeros(self._history_len, dtype=x.dtype)
        elif self._history.dtype != x.dtype:
            self._history = self._history.astype(C64)
            x = x.astype(C64, copy=False)
        up, down, hist = self.up, self.down, self._history_len
        start = self._consumed
        first = -(-start * up // down)                         # first output sample of this chunk
        count = -(-(start + n) * up // down) - first
        skip = (hist - start) % down                           # puts the outputs on the decimation grid
        buffer = np.concatenate((self._history, x))
        self._history = buffer[-hist:].copy()
        self._consumed = start + n
        if count <= 0:
            return np.empty(0, dtype=C64 if complex_out else F32)
        base = (start - hist + skip) * up                      # stream position of buffer[skip], a multiple of down
        offset = first - base // down
        if self._use_fft:
            full = _signal.oaconvolve(buffer[skip:], self.taps, mode="full")
            out = full[offset * down:(offset + count - 1) * down + 1:down]
        else:
            out = _signal.upfirdn(self.taps, buffer[skip:], up, down)[offset:offset + count]
            if len(out) < count:                               # fewer taps than `up`: the rest is between two samples
                out = np.concatenate((out, np.zeros(count - len(out), dtype=out.dtype)))
        return np.ascontiguousarray(out, dtype=C64 if complex_out else F32)


class FirFilter(PolyphaseFir):
    """FIR filter with decimation (GNU Radio: ``fir_filter_xxx``)."""

    def __init__(self, taps: Any, decimation: int = 1) -> None:
        super().__init__(taps, 1, decimation)


class RationalResampler(PolyphaseFir):
    """Changes the sample rate by ``interpolation / decimation`` (GNU Radio: ``rational_resampler_xxx``)."""

    def __init__(self, interpolation: int, decimation: int, taps: Any = None, fractional_bw: float = 0.4) -> None:
        up, down = int(interpolation), int(decimation)
        if taps is None:                                       # own taps: for the ratio in lowest terms
            common = math.gcd(up, down)
            up, down = up // common, down // common
            taps = self.design(up, down, fractional_bw)
        super().__init__(taps, up, down)

    @staticmethod
    def design(up: int, down: int, fractional_bw: float = 0.4) -> np.ndarray:
        if not 0 < fractional_bw < 0.5:
            raise ValueError("fractional_bw must be between 0 and 0.5")
        if up == down == 1:
            return np.ones(1, dtype=F32)
        widest = max(up, down)
        beta, half_band = 7.0, 0.5 / widest                    # Kaiser, about 70 dB
        transition = (0.5 - fractional_bw) / widest
        n = int(math.ceil((70.0 - 7.95) / (14.36 * transition))) | 1
        cutoff = (half_band - transition / 2) * 2              # as a fraction of Nyquist
        return (up * _signal.firwin(n, cutoff, window=("kaiser", beta))).astype(F32)

    @classmethod
    def for_rates(cls, rate_in: float, rate_out: float, max_denominator: int = 2000) -> "RationalResampler":
        ratio = Fraction(rate_out / rate_in).limit_denominator(max_denominator)
        if ratio <= 0:
            raise ValueError("cannot resample to that rate")
        return cls(ratio.numerator, ratio.denominator)


class Rotator:
    """Multiplies by ``exp(j * 2 * pi * freq / rate * n)``: moves the spectrum up by *freq* Hz."""

    def __init__(self, frequency: float, sample_rate: float) -> None:
        self._phase = 0.0
        self.set_frequency(frequency, sample_rate)

    def set_frequency(self, frequency: float, sample_rate: float) -> None:
        self._step = 2.0 * math.pi * frequency / sample_rate

    def process(self, x: Any) -> np.ndarray:
        x = np.ascontiguousarray(x, dtype=C64)
        n = len(x)
        if not n or self._step == 0.0:
            return x
        angle = self._phase + self._step * np.arange(n, dtype=np.float64)
        self._phase = math.fmod(self._phase + self._step * n, 2.0 * math.pi)
        osc = np.empty(n, dtype=C64)
        osc.real = np.cos(angle)
        osc.imag = np.sin(angle)
        return x * osc


class FreqXlatingFir:
    """Selects a channel: moves *center_freq* to 0 Hz, filters and decimates (``freq_xlating_fir_filter_ccx``).

    The taps are moved up to the channel instead of the signal down to the taps, so the oscillator runs at the low
    rate, after the decimation.
    """

    def __init__(self, taps: Any, decimation: int, center_freq: float, sample_rate: float) -> None:
        self.decimation = int(decimation)
        self.sample_rate = float(sample_rate)
        self._proto = np.asarray(taps)
        self._fir = PolyphaseFir(self._shifted(center_freq), 1, self.decimation)
        self._rot = Rotator(-center_freq * self.decimation, self.sample_rate)
        self.center_freq = float(center_freq)

    def _shifted(self, center_freq: float) -> np.ndarray:
        k = np.arange(len(self._proto))
        return (self._proto * np.exp(2j * np.pi * center_freq / self.sample_rate * k)).astype(C64)

    def set_center_freq(self, center_freq: float) -> None:
        self.center_freq = float(center_freq)
        self._fir.set_taps(self._shifted(center_freq))
        self._rot.set_frequency(-center_freq * self.decimation, self.sample_rate)

    @property
    def rate(self) -> Fraction:
        return Fraction(1, self.decimation)

    def process(self, x: Any) -> np.ndarray:
        return self._rot.process(self._fir.process(np.ascontiguousarray(x, dtype=C64)))


# ── Single-pole helpers ─────────────────────────────────────────────────

class _OnePole:
    """``y[n] = (1 - a) * x[n] + a * y[n - 1]``, with its state kept."""

    def __init__(self, a: float, initial: float = 0.0) -> None:
        self._b, self._a = np.array([1.0 - a]), np.array([1.0, -a])
        self._zi = np.array([a * initial])

    def process(self, x: np.ndarray) -> np.ndarray:
        y, self._zi = _signal.lfilter(self._b, self._a, x, zi=self._zi)
        return y


def _pole(time_constant_s: float, sample_rate: float) -> float:
    return math.exp(-1.0 / max(time_constant_s * sample_rate, 1e-9))


class Agc:
    """Brings the level to *reference* (feed-forward: the gain follows the smoothed magnitude)."""

    def __init__(self, sample_rate: float, reference: float = 1.0, attack_s: float = 0.01, max_gain: float = 65536.0) -> None:
        self.reference, self.max_gain = float(reference), float(max_gain)
        self._envelope = _OnePole(_pole(attack_s, sample_rate))
        self._primed = False

    def process(self, x: Any) -> np.ndarray:
        x = _as_stream(x)
        if not len(x):
            return x
        magnitude = np.abs(x).astype(np.float64)
        if not self._primed:                                   # start at the level of the signal, not at silence
            self._envelope._zi[:] = -self._envelope._a[1] * float(magnitude[:256].mean())
            self._primed = True
        gain = self.reference / np.maximum(self._envelope.process(magnitude), self.reference / self.max_gain)
        return (x * gain.astype(F32)).astype(x.dtype, copy=False)


class DcBlocker:
    """Removes the constant part (the spike in the middle of a HackRF spectrum)."""

    def __init__(self, sample_rate: float, time_constant_s: float = 0.002) -> None:
        self._a = _pole(time_constant_s, sample_rate)
        self._zi: np.ndarray | None = None

    def process(self, x: Any) -> np.ndarray:
        x = _as_stream(x)
        if not len(x):
            return x
        b, a = np.array([1.0, -1.0]), np.array([1.0, -self._a])
        if self._zi is None:
            self._zi = _signal.lfilter_zi(b, a).astype(np.complex128 if np.iscomplexobj(x) else np.float64) * x[0]
        y, self._zi = _signal.lfilter(b, a, x, zi=self._zi)
        return y.astype(x.dtype, copy=False)


class Deemphasis:
    """FM de-emphasis: 75 µs in the Americas and Korea, 50 µs elsewhere."""

    def __init__(self, sample_rate: float, tau: float = 50e-6) -> None:
        self._filter = _OnePole(_pole(tau, sample_rate))

    def process(self, x: Any) -> np.ndarray:
        return self._filter.process(np.asarray(x, dtype=np.float64)).astype(F32)


class PowerSquelch:
    """Lets the signal through while its smoothed power is above *threshold_db* (dBFS), zeros otherwise."""

    def __init__(self, sample_rate: float, threshold_db: float = -50.0, time_constant_s: float = 0.005) -> None:
        self.threshold = 10.0 ** (threshold_db / 10.0)
        self._power = _OnePole(_pole(time_constant_s, sample_rate))
        self.open = False

    def process(self, x: Any) -> np.ndarray:
        x = _as_stream(x)
        if not len(x):
            return x
        level = self._power.process((x.real * x.real + x.imag * x.imag) if np.iscomplexobj(x) else x * x)
        passing = level > self.threshold
        self.open = bool(passing[-1])
        return np.where(passing, x, 0).astype(x.dtype, copy=False)


# ── Demodulators ────────────────────────────────────────────────────────

class QuadratureDemod:
    """Frequency demodulator: the angle between each sample and the one before, times *gain*."""

    def __init__(self, gain: float = 1.0) -> None:
        self.gain = float(gain)
        self._last = C64(0)

    def process(self, x: Any) -> np.ndarray:
        x = np.ascontiguousarray(x, dtype=C64)
        if not len(x):
            return np.empty(0, dtype=F32)
        previous = np.empty_like(x)
        previous[0] = self._last
        previous[1:] = x[:-1]
        self._last = x[-1]
        return (np.angle(x * np.conj(previous)) * self.gain).astype(F32)


class FmDemod:
    """FM receiver for a channel already at 0 Hz: demodulate, de-emphasise, bring down to the audio rate."""

    def __init__(self, channel_rate: float, audio_rate: float = 48000.0, deviation: float = 75000.0,
                 tau: float | None = 50e-6, audio_cutoff: float | None = None) -> None:
        self.channel_rate, self.audio_rate = float(channel_rate), float(audio_rate)
        if audio_rate > channel_rate:
            raise ValueError("the audio rate cannot be above the channel rate")
        self._demod = QuadratureDemod(channel_rate / (2.0 * math.pi * deviation))
        self._deemphasis = Deemphasis(channel_rate, tau) if tau else None
        ratio = Fraction(audio_rate / channel_rate).limit_denominator(2000)
        cutoff = min(audio_cutoff or 15000.0, 0.45 * audio_rate)
        widest = max(ratio.numerator, ratio.denominator)
        design_rate = channel_rate * ratio.numerator
        taps = low_pass(ratio.numerator, design_rate, min(cutoff, 0.45 * design_rate / widest),
                        max(cutoff * 0.25, design_rate / widest * 0.05))
        self._audio = PolyphaseFir(taps, ratio.numerator, ratio.denominator)
        self.audio_rate = channel_rate * ratio.numerator / ratio.denominator

    def process(self, x: Any) -> np.ndarray:
        audio = self._demod.process(x)
        if self._deemphasis:
            audio = self._deemphasis.process(audio)
        return self._audio.process(audio)


class AmDemod:
    """AM envelope detector for a channel at 0 Hz, with the carrier level taken out, at the audio rate."""

    def __init__(self, channel_rate: float, audio_rate: float = 48000.0, audio_cutoff: float = 5000.0) -> None:
        if audio_rate > channel_rate:
            raise ValueError("the audio rate cannot be above the channel rate")
        ratio = Fraction(audio_rate / channel_rate).limit_denominator(2000)
        widest = max(ratio.numerator, ratio.denominator)
        design_rate = channel_rate * ratio.numerator
        cutoff = min(audio_cutoff, 0.45 * audio_rate)
        taps = low_pass(ratio.numerator, design_rate, min(cutoff, 0.45 * design_rate / widest),
                        max(cutoff * 0.25, design_rate / widest * 0.05))
        self._audio = PolyphaseFir(taps, ratio.numerator, ratio.denominator)
        self.audio_rate = channel_rate * ratio.numerator / ratio.denominator
        self._dc = DcBlocker(self.audio_rate, 0.05)

    def process(self, x: Any) -> np.ndarray:
        return self._dc.process(self._audio.process(np.abs(np.ascontiguousarray(x, dtype=C64))))


# ── Spectrum ────────────────────────────────────────────────────────────

_WINDOWS: dict[tuple[str, int], tuple[np.ndarray, float]] = {}


def _spectrum_window(name: str, size: int) -> tuple[np.ndarray, float]:
    key = (name, size)
    if key not in _WINDOWS:
        if len(_WINDOWS) > 32:
            _WINDOWS.clear()
        w = _signal.get_window(_window(name), size, fftbins=True).astype(F32)
        _WINDOWS[key] = (w, float(np.sum(w.astype(np.float64)) ** 2))
    return _WINDOWS[key]


def power_spectrum(x: Any, fft_size: int = 1024, window: str = "blackmanharris", overlap: float = 0.0,
                   max_frames: int | None = None) -> np.ndarray:
    """Averaged power per FFT bin (linear, 1.0 = a full-scale tone), lowest frequency first.

    Complex input gives *fft_size* bins from ``-rate/2``, real input ``fft_size // 2 + 1`` bins from 0.
    """
    x = _as_stream(x)
    fft_size = int(min(fft_size, len(x)))
    if fft_size < 2:
        raise ValueError("not enough samples for a spectrum")
    hop = max(1, int(fft_size * (1.0 - min(max(overlap, 0.0), 0.95))))
    frames = np.lib.stride_tricks.sliding_window_view(x, fft_size)[::hop]
    if max_frames and len(frames) > max_frames:                # spread the frames over the whole capture
        frames = frames[np.linspace(0, len(frames) - 1, max_frames).astype(int)]
    w, norm = _spectrum_window(window, fft_size)
    if np.iscomplexobj(x):
        spectrum = _fft.fft(frames * w, axis=1, workers=-1)
        power = (spectrum.real ** 2 + spectrum.imag ** 2).mean(axis=0, dtype=np.float64) / norm
        return np.fft.fftshift(power)
    spectrum = _fft.rfft(frames * w, axis=1, workers=-1)
    power = (spectrum.real ** 2 + spectrum.imag ** 2).mean(axis=0, dtype=np.float64) / norm
    power[1:-1] *= 4.0                                         # one-sided: a real tone has half its amplitude here
    return power


def spectrum_frequencies(fft_size: int, sample_rate: float, center_freq: float = 0.0, complex_input: bool = True) -> np.ndarray:
    if complex_input:
        return np.fft.fftshift(np.fft.fftfreq(fft_size, 1.0 / sample_rate)) + center_freq
    return np.fft.rfftfreq(fft_size, 1.0 / sample_rate)


def to_db(power: Any, floor_db: float = -160.0) -> np.ndarray:
    return 10.0 * np.log10(np.maximum(np.asarray(power, dtype=np.float64), 10.0 ** (floor_db / 10.0)))


def spectrogram(x: Any, fft_size: int = 512, rows: int = 64, window: str = "blackmanharris") -> np.ndarray:
    """*rows* spectra over the length of *x*, oldest first, in dBFS."""
    x = _as_stream(x)
    fft_size = int(min(fft_size, len(x)))
    if fft_size < 2:
        raise ValueError("not enough samples for a spectrogram")
    rows = max(1, min(int(rows), len(x) // fft_size))
    per_row = len(x) // rows
    frames_per_row = max(1, min(8, per_row // fft_size))
    out = np.empty((rows, fft_size if np.iscomplexobj(x) else fft_size // 2 + 1))
    for r in range(rows):
        out[r] = power_spectrum(x[r * per_row:(r + 1) * per_row], fft_size, window, max_frames=frames_per_row)
    return to_db(out)


def find_peaks(freqs: np.ndarray, level_db: np.ndarray, count: int = 5, min_above_floor_db: float = 10.0,
               min_distance_bins: int | None = None) -> list[dict[str, float]]:
    """The strongest separate peaks that stand out of the noise floor (its median)."""
    level_db = np.asarray(level_db, dtype=np.float64)
    if len(level_db) < 3:
        return []
    floor = float(np.median(level_db))
    distance = min_distance_bins or max(2, len(level_db) // 100)
    index, _ = _signal.find_peaks(level_db, height=floor + min_above_floor_db, distance=distance)
    strongest = index[np.argsort(level_db[index])[::-1][:count]]
    return [{"freq_hz": float(freqs[i]), "level_db": round(float(level_db[i]), 2)} for i in strongest]


def channel_power_db(x: Any, sample_rate: float | None = None, low: float | None = None, high: float | None = None) -> float:
    """Mean power in dBFS: of everything, or of the band *low* … *high* Hz (relative to the centre for complex input)."""
    x = _as_stream(x)
    if not len(x):
        return float("-inf")
    if low is None or high is None or sample_rate is None:
        power = float(np.mean(x.real.astype(np.float64) ** 2 + x.imag.astype(np.float64) ** 2)) if np.iscomplexobj(x) \
            else float(np.mean(x.astype(np.float64) ** 2))
        return float(to_db(power))
    size = int(min(4096, len(x)))
    power = power_spectrum(x, size, "blackmanharris")
    freqs = spectrum_frequencies(size, sample_rate, 0.0, np.iscomplexobj(x))
    band = (freqs >= low) & (freqs <= high)
    if not band.any():
        raise ValueError("the band is outside the spectrum")
    w, norm = _spectrum_window("blackmanharris", size)
    noise_bandwidth = size * float(np.sum(w.astype(np.float64) ** 2)) / norm     # in bins
    return float(to_db(power[band].sum() / noise_bandwidth))
