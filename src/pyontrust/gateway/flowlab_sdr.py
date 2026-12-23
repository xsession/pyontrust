"""FlowLab blocks for software defined radio: the HackRF One and the signal processing of :mod:`pyontrust.sdr`.

Radio samples travel between these blocks as one :class:`pyontrust.sdr.receiver.IQ` object (port type ``iq``):
the samples with their rate and centre frequency, so no block has to be told them twice. Audio leaves a demodulator
as a ``power_trace``, which the plot, FFT, statistics and threshold blocks FlowLab has already can take.

NumPy and the rest are imported when a block runs, as everywhere in the FlowLab engine.
"""
from __future__ import annotations

import pathlib
import time
from typing import Any

#: block type → its output ports (for the code generator; the same as BLOCK_CATALOGUE in flowlab.js)
SDR_OUTPUTS: dict[str, list[str]] = {
    "sdr_hackrf_source": ["iq"], "sdr_simulated_source": ["iq"], "sdr_signal_source": ["iq"], "sdr_file_source": ["iq"],
    "sdr_hackrf_sweep": ["spectrum", "peaks"],
    "sdr_channel": ["iq"], "sdr_filter": ["iq"], "sdr_resample": ["iq"], "sdr_agc": ["iq"], "sdr_dc_block": ["iq"],
    "sdr_demod": ["audio"], "sdr_spectrum": ["spectrum", "peaks", "peak_freq_hz", "peak_db"],
    "sdr_waterfall": [], "sdr_power": ["power_db"], "sdr_iq_to_trace": ["trace"],
    "sdr_file_sink": ["path"], "sdr_wav_sink": ["path"],
}

#: blocks whose samples are made up
SDR_INVENTED = {"sdr_simulated_source", "sdr_signal_source"}

_MAX_AUDIO_POINTS = 480_000                                    # what a trace hands on to the browser
_PLOT_BINS = 512


def _iq(inputs: dict, port: str = "iq") -> Any:
    from pyontrust.sdr.receiver import IQ

    value = inputs.get(port)
    if not isinstance(value, IQ):
        raise ValueError(f"nothing is connected to '{port}' that carries radio samples (an SDR source or filter)")
    if not len(value):
        raise ValueError("the radio samples are empty")
    return value


def _number(params: dict, name: str, default: float) -> float:
    try:
        return float(params.get(name, default))
    except (TypeError, ValueError):
        raise ValueError(f"'{name}' must be a number") from None


def _hackrf_config(params: dict) -> Any:
    from pyontrust.sdr.hackrf import HackRFConfig

    return HackRFConfig(freq_hz=_number(params, "freq_mhz", 100.0) * 1e6,
                        sample_rate_hz=_number(params, "sample_rate_msps", 2.0) * 1e6,
                        lna_gain_db=int(_number(params, "lna_gain_db", 16)), vga_gain_db=int(_number(params, "vga_gain_db", 20)),
                        amp_enable=bool(params.get("amp_enable", False)),
                        serial=str(params.get("serial", "") or "").strip() or None).checked()


def _mhz(hz: float) -> str:
    return f"{hz / 1e6:.6g} MHz"


# ── Sources ─────────────────────────────────────────────────────────────

def _capture(params: dict, ctx: Any, source: str) -> dict:
    from pyontrust.sdr.receiver import get_receiver

    config = _hackrf_config(params)
    duration = _number(params, "duration_s", 0.1)
    if not 0 < duration <= 10:
        raise ValueError("a capture lasts up to 10 s")
    count = max(1, int(config.sample_rate_hz * duration))
    began = time.perf_counter()
    iq = get_receiver().capture(count, source, config)
    name = "simulated band" if source == "simulated" else "HackRF"
    ctx.log(f"📡 {name}: {len(iq)} samples at {_mhz(config.freq_hz)}, {config.sample_rate_hz / 1e6:g} MS/s "
            f"({time.perf_counter() - began:.2f} s)")
    return {"iq": iq}


def _blk_hackrf_source(params: dict, inputs: dict, ctx: Any) -> dict:
    """Receive with the HackRF One. No radio, no samples: this block never makes any up."""
    return _capture(params, ctx, "hackrf")


def _blk_simulated_source(params: dict, inputs: dict, ctx: Any) -> dict:
    """A made-up band (an FM station, two carriers, noise) to try a diagram without a radio."""
    return _capture(params, ctx, "simulated")


def _blk_signal_source(params: dict, inputs: dict, ctx: Any) -> dict:
    """A generated complex waveform with noise."""
    import numpy as np
    from pyontrust.sdr import Flowgraph, blocks
    from pyontrust.sdr.receiver import IQ

    rate = _number(params, "sample_rate_msps", 2.0) * 1e6
    duration = _number(params, "duration_s", 0.1)
    if rate <= 0 or not 0 < duration <= 10:
        raise ValueError("the rate must be positive and the duration up to 10 s")
    count = int(rate * duration)
    sink = blocks.VectorSink()
    source = blocks.SignalSource(rate, str(params.get("waveform", "cosine")), _number(params, "frequency_khz", 100.0) * 1e3,
                                 _number(params, "amplitude", 0.5))
    Flowgraph().connect(source, blocks.Head(count), sink).run()
    samples = sink.data
    noise = _number(params, "noise", 0.01)
    if noise > 0:
        rng = np.random.default_rng(int(_number(params, "seed", 1)))
        samples = samples + (rng.standard_normal(2 * count, dtype=np.float32) * np.float32(noise / 2 ** 0.5)).view(np.complex64)
    ctx.log(f"〜 Signal source: {count} samples, {params.get('waveform', 'cosine')}")
    return {"iq": IQ(samples, rate, _number(params, "center_freq_mhz", 100.0) * 1e6, True, "generated")}


def _blk_file_source(params: dict, inputs: dict, ctx: Any) -> dict:
    """An IQ recording; the rate and frequency come from the JSON file beside it, if there is one."""
    from pyontrust.sdr.blocks import read_iq_file
    from pyontrust.sdr.receiver import IQ, MAX_CAPTURE_SAMPLES, read_recording_meta

    path = pathlib.Path(str(params.get("path", "")).strip())
    if not path.is_file():
        raise ValueError(f"there is no IQ file {str(path)!r}")
    meta = read_recording_meta(path)
    fmt = str(params.get("format", "auto"))
    if fmt == "auto" and meta.get("format"):
        fmt = str(meta["format"])
    limit = int(_number(params, "max_samples", 4_000_000)) or MAX_CAPTURE_SAMPLES
    samples = read_iq_file(path, fmt, min(limit, MAX_CAPTURE_SAMPLES))
    rate = float(meta.get("sample_rate_hz") or _number(params, "sample_rate_msps", 2.0) * 1e6)
    centre = float(meta.get("center_freq_hz") or _number(params, "center_freq_mhz", 100.0) * 1e6)
    ctx.log(f"📼 {path.name}: {len(samples)} samples, {rate / 1e6:g} MS/s, centre {_mhz(centre)}"
            + ("" if meta else " (no .json beside it: rate and frequency as set in the block)"))
    return {"iq": IQ(samples, rate, centre, bool(meta.get("simulated")), path.name)}


def _spectrum_outputs(freqs: Any, level_db: Any, n_peaks: int, title: str) -> dict:
    import numpy as np
    from pyontrust.sdr import dsp
    from pyontrust.sdr.receiver import reduce_spectrum

    peaks = dsp.find_peaks(freqs, level_db, n_peaks)
    top = int(np.argmax(level_db))
    plot_f, plot_level = reduce_spectrum(np.asarray(freqs), np.asarray(level_db), _PLOT_BINS)
    rounded = np.round(level_db, 2).tolist()
    return {"spectrum": {"freq_hz": np.asarray(freqs).tolist(), "level_db": rounded, "amplitude": rounded, "unit": "dBFS"},
            "peaks": {"peaks": peaks}, "peak_freq_hz": float(freqs[top]), "peak_db": round(float(level_db[top]), 2),
            "_viz": {"type": "spectrum", "title": title, "freq_hz": plot_f.tolist(), "level_db": np.round(plot_level, 2).tolist(),
                     "peaks": peaks[:5]}}


def _blk_hackrf_sweep(params: dict, inputs: dict, ctx: Any) -> dict:
    """Power over a wide band (``hackrf_sweep``)."""
    from pyontrust.sdr.hackrf import HackRFConfig
    from pyontrust.sdr.receiver import get_receiver

    start, stop = int(_number(params, "start_mhz", 80)), int(_number(params, "stop_mhz", 110))
    config = HackRFConfig(lna_gain_db=int(_number(params, "lna_gain_db", 16)), vga_gain_db=int(_number(params, "vga_gain_db", 20)),
                          amp_enable=bool(params.get("amp_enable", False)))
    result = get_receiver().sweep(start, stop, int(_number(params, "bin_width_khz", 500) * 1e3),
                                  int(_number(params, "sweeps", 1)), "hackrf", config)
    out = _spectrum_outputs(result["freq_hz"], result["level_db"], int(_number(params, "n_peaks", 5)),
                            f"Sweep {start}–{stop} MHz")
    ctx.log(f"📡 Sweep {start}–{stop} MHz: {len(result['freq_hz'])} bins, strongest {_mhz(out['peak_freq_hz'])} "
            f"at {out['peak_db']} dB")
    return {k: v for k, v in out.items() if k in ("spectrum", "peaks", "_viz")}


# ── Processing ──────────────────────────────────────────────────────────

def _blk_channel(params: dict, inputs: dict, ctx: Any) -> dict:
    """Tune to a channel inside what was received, filter it out and lower the rate."""
    from pyontrust.sdr import dsp

    iq = _iq(inputs)
    offset = _number(params, "offset_khz", 0.0) * 1e3
    width = _number(params, "bandwidth_khz", 200.0) * 1e3
    rate = iq.sample_rate_hz
    if width <= 0 or abs(offset) + width / 2 > rate / 2:
        raise ValueError(f"a {width / 1e3:g} kHz channel at {offset / 1e3:+g} kHz does not fit into {rate / 1e6:g} MS/s")
    decimation = int(_number(params, "decimation", 0)) or max(1, int(rate // (width * 1.25)))
    if rate / decimation < width:
        raise ValueError(f"decimation {decimation} leaves {rate / decimation / 1e3:g} kS/s, less than the channel is wide")
    transition = min(width / 4, max((rate / decimation - width) / 2, width / 20))
    taps = dsp.low_pass(1.0, rate, width / 2, transition)
    out = dsp.FreqXlatingFir(taps, decimation, offset, rate).process(iq.samples)
    ctx.log(f"🎚 Channel {_mhz(iq.center_freq_hz + offset)}, {width / 1e3:g} kHz: {rate / 1e6:g} → {rate / decimation / 1e3:g} kS/s "
            f"({len(taps)} taps)")
    return {"iq": iq.derived(out, rate / decimation, iq.center_freq_hz + offset)}


def _blk_filter(params: dict, inputs: dict, ctx: Any) -> dict:
    """Low-pass, high-pass, band-pass or band-stop FIR filter; the frequencies are relative to the centre."""
    from pyontrust.sdr import dsp

    iq = _iq(inputs)
    kind = str(params.get("kind", "low_pass"))
    rate = iq.sample_rate_hz
    low, high = _number(params, "low_khz", 50.0) * 1e3, _number(params, "high_khz", 100.0) * 1e3
    transition = _number(params, "transition_khz", 10.0) * 1e3
    window = str(params.get("window", "hamming"))
    if kind == "low_pass":
        taps = dsp.low_pass(1.0, rate, high, transition, window)
    elif kind == "high_pass":
        taps = dsp.high_pass(1.0, rate, low, transition, window)
    elif kind == "band_pass":
        taps = dsp.complex_band_pass(1.0, rate, low, high, transition, window)
    elif kind == "band_stop":
        taps = dsp.band_reject(1.0, rate, low, high, transition, window)
    else:
        raise ValueError(f"unknown filter {kind!r}")
    decimation = max(1, int(_number(params, "decimation", 1)))
    out = dsp.FirFilter(taps, decimation).process(iq.samples)
    ctx.log(f"⧫ {kind.replace('_', '-')} filter: {len(taps)} taps" + (f", ÷{decimation}" if decimation > 1 else ""))
    return {"iq": iq.derived(out, rate / decimation)}


def _blk_resample(params: dict, inputs: dict, ctx: Any) -> dict:
    """Change the sample rate."""
    from pyontrust.sdr import dsp

    iq = _iq(inputs)
    target = _number(params, "rate_ksps", 48.0) * 1e3
    if target <= 0:
        raise ValueError("the new rate must be positive")
    resampler = dsp.RationalResampler.for_rates(iq.sample_rate_hz, target)
    out = resampler.process(iq.samples)
    actual = iq.sample_rate_hz * resampler.up / resampler.down
    ctx.log(f"⇅ Resample ×{resampler.up}/{resampler.down}: {iq.sample_rate_hz / 1e3:g} → {actual / 1e3:g} kS/s")
    return {"iq": iq.derived(out, actual)}


def _blk_agc(params: dict, inputs: dict, ctx: Any) -> dict:
    """Automatic gain control."""
    from pyontrust.sdr import dsp

    iq = _iq(inputs)
    agc = dsp.Agc(iq.sample_rate_hz, _number(params, "reference", 0.5), _number(params, "attack_ms", 10.0) / 1e3,
                  _number(params, "max_gain", 10000.0))
    return {"iq": iq.derived(agc.process(iq.samples))}


def _blk_dc_block(params: dict, inputs: dict, ctx: Any) -> dict:
    """Remove the DC spike in the middle of the spectrum."""
    from pyontrust.sdr import dsp

    iq = _iq(inputs)
    return {"iq": iq.derived(dsp.DcBlocker(iq.sample_rate_hz, _number(params, "time_constant_ms", 2.0) / 1e3).process(iq.samples))}


def _blk_demod(params: dict, inputs: dict, ctx: Any) -> dict:
    """Demodulate a station to audio."""
    import numpy as np
    from pyontrust.sdr.receiver import demodulate

    iq = _iq(inputs)
    mode = str(params.get("mode", "wbfm"))
    width = _number(params, "bandwidth_khz", 0.0) * 1e3
    audio, rate = demodulate(iq, mode, _number(params, "offset_khz", 0.0) * 1e3, _number(params, "audio_rate_hz", 16000.0),
                             width or None)
    if len(audio) > _MAX_AUDIO_POINTS:
        ctx.log(f"🔊 audio cut to its first {_MAX_AUDIO_POINTS} samples")
        audio = audio[:_MAX_AUDIO_POINTS]
    rms = float(np.sqrt(np.mean(np.asarray(audio, dtype=np.float64) ** 2))) if len(audio) else 0.0
    ctx.log(f"🔊 {mode.upper()} demodulator: {len(audio)} audio samples at {rate:g} S/s, RMS {rms:.4f}")
    values = np.round(audio.astype(np.float64), 6)
    return {"audio": {"time_s": np.round(np.arange(len(values)) / rate, 7).tolist(), "current_a": values.tolist(),
                      "sample_rate_hz": rate, "n_samples": len(values), "unit": "audio", "rms": rms}}


# ── Measurements and displays ───────────────────────────────────────────

def _blk_spectrum(params: dict, inputs: dict, ctx: Any) -> dict:
    """Averaged spectrum in dBFS with its peaks."""
    from pyontrust.sdr import dsp

    iq = _iq(inputs)
    size = int(_number(params, "fft_size", 2048))
    if size < 16:
        raise ValueError("the FFT size is at least 16")
    size = min(size, len(iq))
    power = dsp.power_spectrum(iq.samples, size, str(params.get("window", "blackmanharris")), max_frames=int(_number(params, "averages", 64)))
    freqs = dsp.spectrum_frequencies(len(power), iq.sample_rate_hz, iq.center_freq_hz)
    out = _spectrum_outputs(freqs, dsp.to_db(power), int(_number(params, "n_peaks", 5)),
                            f"Spectrum {_mhz(iq.center_freq_hz)} ± {iq.sample_rate_hz / 2e6:g} MHz")
    ctx.log(f"🌈 Spectrum: {len(power)} bins of {iq.sample_rate_hz / len(power):.4g} Hz, strongest {_mhz(out['peak_freq_hz'])} "
            f"at {out['peak_db']} dBFS")
    return out


def _blk_waterfall(params: dict, inputs: dict, ctx: Any) -> dict:
    """Spectrum over time."""
    import numpy as np
    from pyontrust.sdr import dsp

    iq = _iq(inputs)
    rows = max(2, min(128, int(_number(params, "rows", 48))))
    grid = dsp.spectrogram(iq.samples, int(_number(params, "fft_size", 256)), rows)
    columns = grid.shape[1]
    if columns > 256:                                          # keep the strongest bin of each group
        group = -(-columns // 256)
        grid = grid[:, :columns // group * group].reshape(len(grid), -1, group).max(axis=2)
    half = iq.sample_rate_hz / 2
    ctx.log(f"🌊 Waterfall: {len(grid)} rows × {grid.shape[1]} bins over {iq.duration_s * 1e3:.4g} ms")
    return {"_viz": {"type": "waterfall", "title": str(params.get("title", "Waterfall")), "grid": np.round(grid, 1).tolist(),
                     "freq_hz": [iq.center_freq_hz - half, iq.center_freq_hz + half], "n_rows": len(grid),
                     "freq_label": [_mhz(iq.center_freq_hz - half), _mhz(iq.center_freq_hz + half)],
                     "colorscale": str(params.get("colorscale", "Inferno"))}}


def _blk_power(params: dict, inputs: dict, ctx: Any) -> dict:
    """Power in dBFS: of everything received, or of a band around the centre."""
    from pyontrust.sdr import dsp

    iq = _iq(inputs)
    low, high = _number(params, "low_khz", 0.0) * 1e3, _number(params, "high_khz", 0.0) * 1e3
    if low == high:
        level = dsp.channel_power_db(iq.samples)
        ctx.log(f"📶 Power: {level:.2f} dBFS")
    else:
        level = dsp.channel_power_db(iq.samples, iq.sample_rate_hz, min(low, high), max(low, high))
        ctx.log(f"📶 Power {min(low, high) / 1e3:+g} … {max(low, high) / 1e3:+g} kHz: {level:.2f} dBFS")
    return {"power_db": round(level, 3)}


def _blk_iq_to_trace(params: dict, inputs: dict, ctx: Any) -> dict:
    """One real signal out of the complex samples, for the plot and analysis blocks."""
    import numpy as np

    iq = _iq(inputs)
    part = str(params.get("component", "magnitude"))
    x = iq.samples
    pick = {"magnitude": lambda: np.abs(x), "real": lambda: x.real, "imag": lambda: x.imag, "phase": lambda: np.angle(x),
            "power_db": lambda: 10.0 * np.log10(np.maximum(x.real.astype(np.float64) ** 2 + x.imag.astype(np.float64) ** 2, 1e-16))}
    if part not in pick:
        raise ValueError(f"unknown component {part!r}")
    values = np.asarray(pick[part](), dtype=np.float64)
    limit = max(16, int(_number(params, "max_points", 20000)))
    step = max(1, -(-len(values) // limit))
    values = values[::step]
    rate = iq.sample_rate_hz / step
    return {"trace": {"time_s": np.round(np.arange(len(values)) / rate, 9).tolist(), "current_a": np.round(values, 6).tolist(),
                      "sample_rate_hz": rate, "n_samples": len(values), "unit": part}}


# ── Sinks ───────────────────────────────────────────────────────────────

def _blk_file_sink(params: dict, inputs: dict, ctx: Any) -> dict:
    """Save the samples as an IQ recording, with a JSON file beside it."""
    from pyontrust.sdr.receiver import write_recording

    iq = _iq(inputs)
    path = pathlib.Path(str(params.get("path", "artifacts/sdr/capture")).strip() or "artifacts/sdr/capture")
    fmt = str(params.get("format", "cs8"))
    if path.suffix.lstrip(".") in ("cs8", "cu8", "cs16", "cf32"):
        fmt, path = path.suffix.lstrip("."), path.with_suffix("")
    meta = write_recording(path.parent, path.name, iq, fmt)
    ctx.log(f"💾 {meta['path']}: {len(iq)} samples ({fmt})")
    return {"path": meta["path"]}


def _blk_wav_sink(params: dict, inputs: dict, ctx: Any) -> dict:
    """Save audio as a WAV file."""
    from pyontrust.sdr.blocks import write_wav

    trace = inputs.get("audio") or {}
    values = trace.get("current_a") if isinstance(trace, dict) else None
    if not values:
        raise ValueError("nothing is connected to 'audio' that carries a trace")
    path = pathlib.Path(str(params.get("path", "artifacts/sdr/audio.wav")).strip() or "artifacts/sdr/audio.wav")
    path.parent.mkdir(parents=True, exist_ok=True)
    write_wav(path, values, float(trace.get("sample_rate_hz", 16000.0)), bool(params.get("normalise", True)))
    ctx.log(f"💾 {path}: {len(values)} samples of audio")
    return {"path": str(path)}


SDR_BLOCKS: dict[str, Any] = {
    "sdr_hackrf_source": _blk_hackrf_source, "sdr_simulated_source": _blk_simulated_source,
    "sdr_signal_source": _blk_signal_source, "sdr_file_source": _blk_file_source, "sdr_hackrf_sweep": _blk_hackrf_sweep,
    "sdr_channel": _blk_channel, "sdr_filter": _blk_filter, "sdr_resample": _blk_resample, "sdr_agc": _blk_agc,
    "sdr_dc_block": _blk_dc_block, "sdr_demod": _blk_demod, "sdr_spectrum": _blk_spectrum, "sdr_waterfall": _blk_waterfall,
    "sdr_power": _blk_power, "sdr_iq_to_trace": _blk_iq_to_trace, "sdr_file_sink": _blk_file_sink, "sdr_wav_sink": _blk_wav_sink,
}


# ── For exported scripts ────────────────────────────────────────────────

class _Console:
    """What a block needs of the engine's context when it runs in an exported script."""

    stop_requested = False

    def log(self, message: str) -> None:
        print(message)


def run_block(block_type: str, params: dict, inputs: dict) -> dict:
    """Run one SDR block outside FlowLab: this is what a script exported from a diagram calls."""
    out = SDR_BLOCKS[block_type](params, {k: v for k, v in inputs.items() if v is not None}, _Console())
    out.pop("_viz", None)
    return out


def generate(block_type: str) -> Any:
    """The code generator of one SDR block, in the form :mod:`pyontrust.gateway.flowlab_codegen` wants."""

    def gen(bid: str, params: dict, inputs: dict, outs: dict) -> tuple[list[str], set[str]]:
        given = ", ".join(f"{port!r}: {variable}" for port, variable in inputs.items())
        lines = ["from pyontrust.gateway.flowlab_sdr import run_block as _sdr_block",
                 f"_out = _sdr_block({block_type!r}, {params!r}, {{{given}}})"]
        lines += [f"{variable} = _out.get({port!r})" for port, variable in outs.items()]
        return lines, set()

    return gen
