"""More kinds of plot for the CSV plotter: visualizers and post-analysis tools.

Each tool takes the signals picked for a plot and returns one *analysis payload*: what to draw, the numbers it measured
and, where it helps, a table. `plotting.render_panel_payload_image` draws the payload, the page shows its numbers.

A payload::

    {"kind": "analysis", "tool": "Peaks", "title": "...", "xLabel": "...", "yLabel": "...",
     "xLog": False, "yLog": False,
     "series":  [{"label", "x", "y", "style": "line" | "markers" | "step", "axis": "left" | "right", "band": [lo, hi]}],
     "markers": [{"x", "y", "label"}], "hlines": [{"y", "label"}], "vlines": [{"x", "label"}],
     "heatmap": {"z": [[...]], "extent": [x0, x1, y0, y1], "label": "...", "xTicks": [...], "yTicks": [...]},
     "boxes":   [{"label", "min", "q1", "med", "q3", "max", "mean"}],
     "panels":  [payload, ...],                 # stacked plots that share the X axis
     "metrics": [{"label", "value", "unit", "hint"}],
     "table":   {"columns": [...], "rows": [[...], ...]},
     "note": "...", "error": "..."}

A tool that cannot work on what it was given says why in ``error``, in words that name what to change.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Callable

import numpy as np
import pandas as pd

from .panel_payloads import PanelFileEntry, _effective_x, _enabled_entries, _mask_from_window, _numeric_series
from .plot_scene import build_x_series

MAX_POINTS = 4000          # of one drawn line: more is thinned so that every peak stays
MAX_TABLE_ROWS = 200


# ── the data of a plot ────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Sig:
    label: str
    x: np.ndarray
    y: np.ndarray
    timed: bool            # the X axis is time in seconds (not a sample count)
    column: str = ""       # its column in the file
    rows: np.ndarray | None = None      # the rows of the first file its values come from (None: an overlay, or a part of a signal)

    @property
    def x_unit(self) -> str:
        return "s" if self.timed else "samples"

    @property
    def f_unit(self) -> str:
        return "Hz" if self.timed else "cycles/sample"


def _signals(entries: list[PanelFileEntry], selected: list[str], x_window, x_align: str) -> list[Sig]:
    out: list[Sig] = []
    used = _enabled_entries(entries)
    for entry in used:
        x_series = _effective_x(entry, x_align=x_align)
        mask = _mask_from_window(x_series, x_window)
        _x, x_label, _scale = build_x_series(entry.df)
        timed = str(x_label).startswith("Timestamp")
        for column in [str(c) for c in selected if str(c) in entry.df.columns and str(c) != "Timestamp"]:
            y = _numeric_series(entry.df, column, y_shift=entry.y_shift, mask=mask).to_numpy(dtype=float)
            x = pd.to_numeric(x_series, errors="coerce").to_numpy(dtype=float)
            n = min(len(x), len(y))
            x, y = x[:n], y[:n]
            ok = np.isfinite(x) & np.isfinite(y)
            rows = np.flatnonzero(ok)
            x, y = x[ok], y[ok]
            if x.size > 1 and np.any(np.diff(x) < 0):
                order = np.argsort(x, kind="mergesort")
                x, y, rows = x[order], y[order], rows[order]
            if x.size:
                out.append(Sig(f"{entry.label}:{column}" if len(used) > 1 else column, x, y, timed, column, rows if entry is used[0] else None))
    return out


def _pick(signals: list[Sig], name: Any, fallback: int) -> Sig | None:
    """The signal a tool's "which signal" option names; without a name, the one at `fallback` of those picked."""
    wanted = str(name or "").strip()
    if wanted:
        for sig in signals:
            if sig.label == wanted or sig.label.split(":")[-1] == wanted:
                return sig
    return signals[fallback] if 0 <= fallback < len(signals) else None


def _rate(x: np.ndarray) -> float:
    """Samples per unit of X, from the usual step."""
    if x.size < 2:
        return 0.0
    steps = np.diff(x)
    steps = steps[steps > 0]
    if not steps.size:
        return 0.0
    dt = float(np.median(steps))
    return 1.0 / dt if dt > 0 and math.isfinite(dt) else 0.0


def _uniform(sig: Sig) -> tuple[np.ndarray, np.ndarray, float]:
    """The signal on an even grid (what filters and transforms need). Evenly sampled data is returned as it is."""
    fs = _rate(sig.x)
    if fs <= 0 or sig.x.size < 4:
        return sig.x, sig.y, fs
    steps = np.diff(sig.x)
    if np.max(np.abs(steps - 1.0 / fs)) <= 0.02 / fs:
        return sig.x, sig.y, fs
    grid = np.arange(sig.x[0], sig.x[-1] + 0.5 / fs, 1.0 / fs)
    return grid, np.interp(grid, sig.x, sig.y), fs


def _thin(x: np.ndarray, y: np.ndarray, limit: int = MAX_POINTS) -> tuple[list[float], list[float]]:
    """At most `limit` points of a line, keeping the lowest and the highest of every stretch."""
    n = int(x.size)
    if n <= limit:
        return x.tolist(), y.tolist()
    buckets = limit // 2
    edges = np.linspace(0, n, buckets + 1, dtype=int)
    keep: list[int] = []
    for a, b in zip(edges[:-1], edges[1:]):
        if b <= a:
            continue
        part = y[a:b]
        lo, hi = a + int(np.argmin(part)), a + int(np.argmax(part))
        keep.extend(sorted({lo, hi}))
    idx = np.asarray(keep, dtype=int)
    return x[idx].tolist(), y[idx].tolist()


def _line(label: str, x: np.ndarray, y: np.ndarray, **more: Any) -> dict[str, Any]:
    xs, ys = _thin(np.asarray(x, dtype=float), np.asarray(y, dtype=float))
    return {"label": label, "x": xs, "y": ys, **more}


def _metric(label: str, value: Any, unit: str = "", hint: str = "") -> dict[str, Any]:
    return {"label": label, "value": value, "unit": unit, "hint": hint}


def _num(value: Any, digits: int = 5) -> Any:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    if not math.isfinite(number):
        return None
    return float(f"{number:.{digits}g}")


def _fail(tool: str, message: str) -> dict[str, Any]:
    return {"kind": "analysis", "tool": tool, "title": tool, "series": [], "metrics": [], "error": message}


def _need(tool: str, signals: list[Sig], count: int = 1, samples: int = 8) -> dict[str, Any] | None:
    if len(signals) < count:
        return _fail(tool, f"Pick {'a signal' if count == 1 else f'{count} signals'} for this plot." if not signals
                     else f"This needs {count} signals; {len(signals)} {'is' if len(signals) == 1 else 'are'} picked.")
    short = [s.label for s in signals[:count] if s.x.size < samples]
    if short:
        return _fail(tool, f"{short[0]} has fewer than {samples} values in the range shown: widen X min and X max.")
    return None


def _f(params: dict[str, Any], key: str, default: float) -> float:
    try:
        value = float(params.get(key, default))
        return value if math.isfinite(value) else float(default)
    except (TypeError, ValueError):
        return float(default)


def _i(params: dict[str, Any], key: str, default: int, lo: int = 1, hi: int = 10**9) -> int:
    return int(max(lo, min(hi, round(_f(params, key, default)))))


def _clean(value: Any) -> Any:
    """Plain JSON: no NumPy types, and no NaN or infinity (they are not JSON)."""
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, np.ndarray):
        return _clean(value.tolist())
    if isinstance(value, (np.floating, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.bool_):
        return bool(value)
    return value


# ── visualizers ───────────────────────────────────────────────────────────────────────────────────────────────────────
def _xy_plot(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "XY plot"
    if (bad := _need(tool, signals, 2)):
        return bad
    xs = _pick(signals, p.get("x_signal"), 0)
    others = [s for s in signals if s is not xs]
    series, rows = [], []
    for sig in others:
        n = min(xs.y.size, sig.y.size)
        a, b = xs.y[:n], sig.y[:n]
        step = max(1, n // MAX_POINTS)
        series.append({"label": sig.label, "x": a[::step].tolist(), "y": b[::step].tolist(), "style": "markers"})
        if n >= 3 and np.ptp(a) > 0:
            slope, offset = np.polyfit(a, b, 1)
            r = float(np.corrcoef(a, b)[0, 1]) if np.ptp(b) > 0 else float("nan")
            ends = np.array([a.min(), a.max()])
            series.append({"label": f"{sig.label} fit", "x": ends.tolist(), "y": (slope * ends + offset).tolist(), "style": "line"})
            rows.append([sig.label, _num(slope), _num(offset), _num(r, 4), _num(r * r, 4), _num(float(np.sqrt(np.mean((b - (slope * a + offset)) ** 2))))])
    first = rows[0] if rows else None
    return {"kind": "analysis", "tool": tool, "title": f"XY: against {xs.label}", "xLabel": xs.label, "yLabel": ", ".join(s.label for s in others)[:60],
            "series": series,
            "metrics": [_metric("Slope", first[1]), _metric("Offset", first[2]), _metric("Correlation r", first[3], hint="1 or -1: a straight line; 0: no linear relation"),
                        _metric("R²", first[4])] if first else [],
            "table": {"columns": ["Signal", "Slope", "Offset", "r", "R²", "RMS error of the fit"], "rows": rows}}


def _spectrogram(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    from scipy import signal as sp
    tool = "Spectrogram"
    if (bad := _need(tool, signals, 1, 64)):
        return bad
    sig = _pick(signals, p.get("signal"), 0)
    x, y, fs = _uniform(sig)
    seg = min(_i(p, "segment", 256, 16, 65536), y.size)
    overlap = min(max(_f(p, "overlap", 75.0), 0.0), 95.0) / 100.0
    freqs, times, power = sp.spectrogram(y - np.mean(y), fs=fs or 1.0, nperseg=seg, noverlap=int(seg * overlap), scaling="spectrum")
    if power.size == 0:
        return _fail(tool, "Too few values for one segment: make the segment shorter.")
    level = 10.0 * np.log10(np.maximum(power, 1e-30))
    top = float(np.max(level))
    level = np.maximum(level, top - _f(p, "range_db", 80.0))
    strongest = freqs[np.argmax(power, axis=0)]
    while level.shape[1] > 1200:                      # more columns than a screen has pixels
        level = level[:, ::2]
        times = times[::2]
    return {"kind": "analysis", "tool": tool, "title": f"Spectrogram of {sig.label}", "xLabel": f"Time ({sig.x_unit})", "yLabel": f"Frequency ({sig.f_unit})",
            "heatmap": {"z": level[::-1].tolist(), "extent": [float(x[0] + times[0]), float(x[0] + times[-1]), float(freqs[0]), float(freqs[-1])], "label": "dB"},
            "metrics": [_metric("Sample rate", _num(fs), sig.f_unit), _metric("Frequency step", _num(freqs[1] - freqs[0]) if freqs.size > 1 else None, sig.f_unit),
                        _metric("Time step", _num(times[1] - times[0]) if times.size > 1 else None, sig.x_unit),
                        _metric("Strongest frequency", _num(float(np.median(strongest))), sig.f_unit, "The median over time of the strongest frequency")],
            "note": "A longer segment tells frequencies apart better and times worse."}


def _psd(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    from scipy import signal as sp
    tool = "Power spectral density"
    if (bad := _need(tool, signals, 1, 32)):
        return bad
    series, rows = [], []
    for sig in signals:
        _x, y, fs = _uniform(sig)
        seg = min(_i(p, "segment", 1024, 16, 1 << 20), y.size)
        freqs, power = sp.welch(y, fs=fs or 1.0, window=str(p.get("window") or "hann"), nperseg=seg, detrend="constant")
        if freqs.size < 3:
            continue
        density = np.sqrt(np.maximum(power, 0.0))
        peak = int(np.argmax(power[1:]) + 1)
        total = float(np.sqrt(np.trapezoid(power, freqs)))
        series.append(_line(sig.label, freqs[1:], density[1:]))
        rows.append([sig.label, _num(freqs[peak]), _num(density[peak]), _num(total), _num(float(np.median(density[1:])))])
    if not series:
        return _fail(tool, "Too few values for a spectrum: widen the range.")
    unit = signals[0].f_unit
    return {"kind": "analysis", "tool": tool, "title": "Noise density (Welch)", "xLabel": f"Frequency ({unit})", "yLabel": f"Amplitude / √{unit}",
            "xLog": bool(p.get("log_x", True)), "yLog": True, "series": series,
            "metrics": [_metric("Strongest at", rows[0][1], unit), _metric("RMS without the mean", rows[0][3], "", "The area under the curve"),
                        _metric("Typical noise density", rows[0][4], f"/√{unit}", "The median over all frequencies")],
            "table": {"columns": ["Signal", f"Peak ({unit})", "Density at the peak", "RMS (AC)", "Median density"], "rows": rows}}


def _box_plot(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Box plot"
    if (bad := _need(tool, signals, 1, 4)):
        return bad
    boxes, rows = [], []
    for sig in signals:
        q1, med, q3 = np.percentile(sig.y, [25, 50, 75])
        spread = q3 - q1
        inside = sig.y[(sig.y >= q1 - 1.5 * spread) & (sig.y <= q3 + 1.5 * spread)]
        outliers = int(sig.y.size - inside.size)
        boxes.append({"label": sig.label, "min": float(inside.min()), "q1": float(q1), "med": float(med), "q3": float(q3), "max": float(inside.max()), "mean": float(sig.y.mean())})
        rows.append([sig.label, _num(sig.y.min()), _num(q1), _num(med), _num(q3), _num(sig.y.max()), _num(spread), outliers])
    return {"kind": "analysis", "tool": tool, "title": "Spread of each signal", "yLabel": "Value", "boxes": boxes,
            "metrics": [_metric("Median", rows[0][3]), _metric("Middle half spans", rows[0][6], "", "Q3 − Q1"), _metric("Outliers", rows[0][7], "", "Beyond 1.5 × that span from the box")],
            "table": {"columns": ["Signal", "Min", "Q1", "Median", "Q3", "Max", "Q3 − Q1", "Outliers"], "rows": rows}}


def _correlation(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Correlation matrix"
    if (bad := _need(tool, signals, 2, 4)):
        return bad
    n = min(s.y.size for s in signals)
    data = np.vstack([s.y[:n] for s in signals])
    with np.errstate(invalid="ignore", divide="ignore"):
        matrix = np.nan_to_num(np.corrcoef(data), nan=0.0)
    labels = [s.label for s in signals]
    pairs = sorted(((abs(matrix[i, j]), i, j) for i in range(len(labels)) for j in range(i + 1, len(labels))), reverse=True)
    rows = [[labels[i], labels[j], _num(matrix[i, j], 4)] for _a, i, j in pairs[:MAX_TABLE_ROWS]]
    return {"kind": "analysis", "tool": tool, "title": "Which signals move together",
            "heatmap": {"z": matrix.tolist(), "label": "r", "xTicks": labels, "yTicks": labels, "vmin": -1.0, "vmax": 1.0, "cmap": "coolwarm", "annotate": len(labels) <= 12},
            "metrics": [_metric("Closest pair", f"{rows[0][0]} / {rows[0][1]}"), _metric("Its r", rows[0][2], "", "1: rise together; -1: one rises as the other falls")] if rows else [],
            "table": {"columns": ["Signal", "Signal", "r"], "rows": rows}}


def _cdf(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Cumulative distribution"
    if (bad := _need(tool, signals, 1, 4)):
        return bad
    marks = [1, 5, 25, 50, 75, 95, 99]
    series, rows = [], []
    for sig in signals:
        ordered = np.sort(sig.y)
        series.append(_line(sig.label, ordered, np.linspace(0.0, 100.0, ordered.size), style="step"))
        rows.append([sig.label] + [_num(v) for v in np.percentile(sig.y, marks)])
    return {"kind": "analysis", "tool": tool, "title": "Share of the values below a level", "xLabel": "Value", "yLabel": "Values at or below (%)", "series": series,
            "metrics": [_metric("Median", rows[0][4]), _metric("5 % to 95 %", f"{rows[0][2]} … {rows[0][6]}"), _metric("1 % to 99 %", f"{rows[0][1]} … {rows[0][7]}")],
            "table": {"columns": ["Signal"] + [f"{m} %" for m in marks], "rows": rows}}


def _qq(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    from scipy import stats
    tool = "Normal probability plot"
    if (bad := _need(tool, signals, 1, 8)):
        return bad
    series, rows = [], []
    for sig in signals:
        ordered = np.sort(sig.y)
        n = ordered.size
        theory = stats.norm.ppf((np.arange(1, n + 1) - 0.375) / (n + 0.25))
        step = max(1, n // MAX_POINTS)
        series.append({"label": sig.label, "x": theory[::step].tolist(), "y": ordered[::step].tolist(), "style": "markers"})
        mean, std = float(ordered.mean()), float(ordered.std(ddof=1))
        series.append({"label": f"{sig.label} if normal", "x": [float(theory[0]), float(theory[-1])], "y": [mean + std * float(theory[0]), mean + std * float(theory[-1])], "style": "line"})
        r = float(np.corrcoef(theory, ordered)[0, 1]) if std > 0 else float("nan")
        rows.append([sig.label, _num(mean), _num(std), _num(float(stats.skew(ordered)), 3), _num(float(stats.kurtosis(ordered)), 3), _num(r, 4)])
    return {"kind": "analysis", "tool": tool, "title": "Is it normally distributed?", "xLabel": "Where a normal value would lie (σ)", "yLabel": "Value", "series": series,
            "metrics": [_metric("Mean", rows[0][1]), _metric("Standard deviation", rows[0][2]), _metric("Skew", rows[0][3], "", "0 for a normal signal; the sign names the longer tail"),
                        _metric("Excess kurtosis", rows[0][4], "", "0 for a normal signal; above: more outliers"), _metric("Straightness", rows[0][5], "", "1: the dots lie on the line, the signal is normal")],
            "table": {"columns": ["Signal", "Mean", "Std", "Skew", "Excess kurtosis", "Straightness"], "rows": rows}}


def _heat_strip(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Signal heat map"
    if (bad := _need(tool, signals, 1, 4)):
        return bad
    columns = min(1200, max(s.y.size for s in signals))
    x0, x1 = min(s.x[0] for s in signals), max(s.x[-1] for s in signals)
    grid = np.linspace(x0, x1, columns)
    rows_z = []
    for sig in signals:
        y = np.interp(grid, sig.x, sig.y, left=np.nan, right=np.nan)
        if str(p.get("scale") or "each").startswith("each"):
            lo, hi = np.nanmin(y), np.nanmax(y)
            y = (y - lo) / (hi - lo) if hi > lo else np.zeros_like(y)
        rows_z.append(np.nan_to_num(y, nan=0.0))
    each = str(p.get("scale") or "each").startswith("each")
    return {"kind": "analysis", "tool": tool, "title": "Every signal as a strip of colour", "xLabel": f"Time ({signals[0].x_unit})",
            "heatmap": {"z": np.vstack(rows_z).tolist(), "extent": [float(x0), float(x1), 0.0, float(len(signals))], "label": "0 = lowest, 1 = highest of the signal" if each else "Value",
                        "yTicks": [s.label for s in signals], "rowBands": True},
            "metrics": [_metric("Signals", len(signals)), _metric("Columns", columns, "", "Each is one stretch of time")],
            "note": "Each strip is scaled to its own lowest and highest value." if each else "All strips share one colour scale."}


# ── post-analysis ─────────────────────────────────────────────────────────────────────────────────────────────────────
def _filter(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    from scipy import signal as sp
    tool = "Filter"
    if (bad := _need(tool, signals, 1, 16)):
        return bad
    kind = str(p.get("kind") or "low-pass")
    order = _i(p, "order", 4, 1, 10)
    series, rows = [], []
    for sig in signals:
        x, y, fs = _uniform(sig)
        nyquist = (fs or 1.0) / 2.0
        try:
            if kind == "moving average":
                width = min(_i(p, "window", 21, 2, y.size), y.size)
                out = np.convolve(np.pad(y, (width // 2, width - 1 - width // 2), mode="edge"), np.ones(width) / width, mode="valid")
            elif kind == "median":
                width = min(_i(p, "window", 21, 3, y.size), y.size - (1 - y.size % 2)) | 1
                out = sp.medfilt(y, width)
            elif kind == "Savitzky-Golay":
                width = min(_i(p, "window", 21, 5, y.size), y.size - (1 - y.size % 2)) | 1
                out = sp.savgol_filter(y, width, min(3, width - 1))
            else:
                low, high = _f(p, "cutoff", nyquist / 10.0), _f(p, "cutoff_high", nyquist / 2.0)
                if kind in ("band-pass", "band-stop"):
                    if not 0 < low < high < nyquist:
                        return _fail(tool, f"The two cutoffs must lie between 0 and {nyquist:g} {sig.f_unit} (half the sample rate), the lower one first.")
                    band: Any = [low / nyquist, high / nyquist]
                else:
                    if not 0 < low < nyquist:
                        return _fail(tool, f"The cutoff must lie between 0 and {nyquist:g} {sig.f_unit}, half the sample rate of {fs:g}.")
                    band = low / nyquist
                kinds = {"low-pass": "lowpass", "high-pass": "highpass", "band-pass": "bandpass", "band-stop": "bandstop"}
                sos = sp.butter(order, band, btype=kinds.get(kind, "lowpass"), output="sos")
                out = sp.sosfiltfilt(sos, y)
        except ValueError as error:
            return _fail(tool, f"The filter could not be made: {error}")
        series.append(_line(f"{sig.label} as measured", x, y, alpha=0.35))
        series.append(_line(f"{sig.label} filtered", x, out))
        gone = y - out
        rows.append([sig.label, _num(float(np.std(y))), _num(float(np.std(out))), _num(float(np.sqrt(np.mean(gone ** 2)))), _num(float(np.ptp(out)))])
    return {"kind": "analysis", "tool": tool, "title": f"{kind.capitalize()} filter", "xLabel": f"Time ({signals[0].x_unit})", "yLabel": "Value", "series": series,
            "metrics": [_metric("Std before", rows[0][1]), _metric("Std after", rows[0][2]), _metric("Taken out (RMS)", rows[0][3], "", "What the filter removed"),
                        _metric("Peak to peak after", rows[0][4])],
            "table": {"columns": ["Signal", "Std before", "Std after", "Removed RMS", "Peak to peak after"], "rows": rows},
            "note": "Filtered forwards and backwards: no delay is added." if kind in ("low-pass", "high-pass", "band-pass", "band-stop") else ""}


def _calculus(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Derivative and integral"
    if (bad := _need(tool, signals, 1, 4)):
        return bad
    integral = str(p.get("operation") or "derivative") == "integral"
    smooth = _i(p, "smooth", 1, 1, 100000)
    series, rows = [], []
    for sig in signals:
        y = sig.y
        if smooth > 1 and not integral:
            width = min(smooth, y.size)
            y = np.convolve(np.pad(y, (width // 2, width - 1 - width // 2), mode="edge"), np.ones(width) / width, mode="valid")
        if integral:
            out = np.concatenate([[0.0], np.cumsum(0.5 * (y[1:] + y[:-1]) * np.diff(sig.x))])
            rows.append([sig.label, _num(out[-1]), _num(float(out.max())), _num(float(out.min())), _num(float(np.mean(sig.y)))])
        else:
            out = np.gradient(y, sig.x)
            rows.append([sig.label, _num(float(out.max())), _num(float(out.min())), _num(float(np.mean(np.abs(out)))), _num(float(sig.x[int(np.argmax(np.abs(out)))]))])
        series.append(_line(f"{'∫' if integral else 'd/dt'} {sig.label}", sig.x, out))
    unit = signals[0].x_unit
    if integral:
        return {"kind": "analysis", "tool": tool, "title": "Running integral", "xLabel": f"Time ({unit})", "yLabel": f"Value · {unit}", "series": series,
                "metrics": [_metric("Total", rows[0][1], f"·{unit}", "The area under the signal"), _metric("Mean of the signal", rows[0][4])],
                "table": {"columns": ["Signal", "Total", "Highest", "Lowest", "Mean of the signal"], "rows": rows}}
    return {"kind": "analysis", "tool": tool, "title": "Rate of change", "xLabel": f"Time ({unit})", "yLabel": f"Value / {unit}", "series": series,
            "metrics": [_metric("Fastest rise", rows[0][1], f"/{unit}"), _metric("Fastest fall", rows[0][2], f"/{unit}"), _metric("Steepest at", rows[0][4], unit)],
            "table": {"columns": ["Signal", "Fastest rise", "Fastest fall", "Mean |rate|", "Steepest at"], "rows": rows},
            "note": "A derivative makes noise larger: smooth over a few samples if it looks ragged."}


def _rolling(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Rolling statistics"
    if (bad := _need(tool, signals, 1, 8)):
        return bad
    what = str(p.get("statistic") or "mean ± std")
    series, rows = [], []
    for sig in signals:
        width = min(_i(p, "window", max(8, sig.y.size // 50), 2, sig.y.size), sig.y.size)
        roll = pd.Series(sig.y).rolling(width, center=True, min_periods=max(2, width // 4))
        mean, std = roll.mean().to_numpy(), roll.std().to_numpy()
        if what == "RMS":
            value = np.sqrt(pd.Series(sig.y ** 2).rolling(width, center=True, min_periods=max(2, width // 4)).mean().to_numpy())
            series.append(_line(f"{sig.label} RMS", sig.x, np.nan_to_num(value, nan=float(np.nanmean(value)))))
        elif what == "min and max":
            series.append(_line(f"{sig.label} max", sig.x, np.nan_to_num(roll.max().to_numpy(), nan=float(sig.y.max()))))
            series.append(_line(f"{sig.label} min", sig.x, np.nan_to_num(roll.min().to_numpy(), nan=float(sig.y.min()))))
        else:
            mean_f, std_f = np.nan_to_num(mean, nan=float(np.nanmean(mean))), np.nan_to_num(std, nan=0.0)
            xs, ms = _thin(sig.x, mean_f)
            step = max(1, sig.x.size // (MAX_POINTS // 2))
            series.append(_line(f"{sig.label} as measured", sig.x, sig.y, alpha=0.3))
            series.append({"label": f"{sig.label} mean ± std", "x": sig.x[::step].tolist(), "y": mean_f[::step].tolist(),
                           "band": [(mean_f - std_f)[::step].tolist(), (mean_f + std_f)[::step].tolist()]})
        rows.append([sig.label, width, _num(float(np.nanmax(mean) - np.nanmin(mean))), _num(float(np.nanmean(std))), _num(float(np.nanmax(std)))])
    return {"kind": "analysis", "tool": tool, "title": f"Rolling {what}", "xLabel": f"Time ({signals[0].x_unit})", "yLabel": "Value", "series": series,
            "metrics": [_metric("Window", rows[0][1], "samples"), _metric("The mean wanders by", rows[0][2]), _metric("Typical std", rows[0][3]), _metric("Largest std", rows[0][4])],
            "table": {"columns": ["Signal", "Window (samples)", "Mean wanders by", "Typical std", "Largest std"], "rows": rows}}


def _trend(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Trend and drift"
    if (bad := _need(tool, signals, 1, 4)):
        return bad
    degree = _i(p, "degree", 1, 1, 6)
    residual_view = str(p.get("show") or "signal and trend") == "what is left"
    series, rows = [], []
    for sig in signals:
        centre, scale = float(sig.x.mean()), float(np.ptp(sig.x)) or 1.0
        t = (sig.x - centre) / scale
        coeffs = np.polyfit(t, sig.y, min(degree, sig.y.size - 1))
        fit = np.polyval(coeffs, t)
        left = sig.y - fit
        slope = float(np.polyfit(sig.x, sig.y, 1)[0])
        if residual_view:
            series.append(_line(f"{sig.label} without its trend", sig.x, left))
        else:
            series.append(_line(f"{sig.label} as measured", sig.x, sig.y, alpha=0.4))
            series.append(_line(f"{sig.label} trend", sig.x, fit))
        rows.append([sig.label, _num(slope), _num(float(fit[-1] - fit[0])), _num(float(np.std(left))), _num(float(np.ptp(left))),
                     _num(100.0 * (1.0 - float(np.var(left)) / float(np.var(sig.y))) if np.var(sig.y) > 0 else 0.0, 4)])
    unit = signals[0].x_unit
    return {"kind": "analysis", "tool": tool, "title": "Trend" if not residual_view else "Signal without its trend", "xLabel": f"Time ({unit})", "yLabel": "Value", "series": series,
            "metrics": [_metric("Slope", rows[0][1], f"/{unit}"), _metric("Drift over the range", rows[0][2]), _metric("Noise around the trend (std)", rows[0][3]),
                        _metric("Explained by the trend", rows[0][5], "%")],
            "table": {"columns": ["Signal", f"Slope (/{unit})", "Drift over the range", "Std around the trend", "Peak to peak around it", "Explained (%)"], "rows": rows}}


def _peaks(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    from scipy import signal as sp
    tool = "Peaks"
    if (bad := _need(tool, signals, 1, 8)):
        return bad
    valleys = str(p.get("direction") or "peaks") == "valleys"
    series, markers, rows, summary = [], [], [], []
    for sig in signals:
        y = -sig.y if valleys else sig.y
        prominence = _f(p, "prominence", 0.0) or 0.1 * float(np.ptp(sig.y))
        found, info = sp.find_peaks(y, prominence=prominence or None, distance=_i(p, "distance", 1, 1, sig.y.size), width=0)
        series.append(_line(sig.label, sig.x, sig.y))
        for k, index in enumerate(found):
            if len(markers) < 400:
                markers.append({"x": float(sig.x[index]), "y": float(sig.y[index])})
            if len(rows) < MAX_TABLE_ROWS:
                width = float(info["widths"][k]) / (_rate(sig.x) or 1.0)
                rows.append([sig.label, k + 1, _num(sig.x[index]), _num(sig.y[index]), _num(float(info["prominences"][k])), _num(width)])
        spacing = np.diff(sig.x[found]) if found.size > 1 else np.array([])
        summary.append((sig.label, int(found.size), float(spacing.mean()) if spacing.size else float("nan"), float(spacing.std()) if spacing.size > 1 else float("nan"),
                        float(sig.y[found].mean()) if found.size else float("nan")))
    _l, count, gap, jitter, height = summary[0]
    unit = signals[0].x_unit
    return {"kind": "analysis", "tool": tool, "title": "Valleys found" if valleys else "Peaks found", "xLabel": f"Time ({unit})", "yLabel": "Value", "series": series, "markers": markers,
            "metrics": [_metric("Found", count), _metric("Mean spacing", _num(gap), unit), _metric("That is", _num(1.0 / gap) if gap and math.isfinite(gap) else None, signals[0].f_unit),
                        _metric("Spacing varies by (std)", _num(jitter), unit), _metric("Mean height", _num(height))],
            "table": {"columns": ["Signal", "#", f"At ({unit})", "Value", "Stands out by", f"Width ({unit})"], "rows": rows},
            "note": "" if count else "None found: lower \"Stands out by at least\"."}


def _outliers(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Outliers"
    if (bad := _need(tool, signals, 1, 8)):
        return bad
    method = str(p.get("method") or "robust (MAD)")
    limit = _f(p, "threshold", 4.0)
    series, markers, rows, summary = [], [], [], []
    for sig in signals:
        window = _i(p, "window", 0, 0, sig.y.size)
        base = pd.Series(sig.y).rolling(window, center=True, min_periods=1).median().to_numpy() if window > 2 else np.full(sig.y.size, float(np.median(sig.y)))
        left = sig.y - base
        if method == "standard deviation":
            scale = float(np.std(left)) or 1.0
        elif method == "quartiles (IQR)":
            q1, q3 = np.percentile(left, [25, 75])
            scale = float(q3 - q1) / 1.349 or 1.0
        else:
            scale = 1.4826 * float(np.median(np.abs(left - np.median(left)))) or float(np.std(left)) or 1.0
        score = left / scale
        found = np.flatnonzero(np.abs(score) > limit)
        series.append(_line(sig.label, sig.x, sig.y))
        for index in found[:400]:
            markers.append({"x": float(sig.x[index]), "y": float(sig.y[index])})
        for index in found[np.argsort(-np.abs(score[found]))][:MAX_TABLE_ROWS // max(1, len(signals))]:
            rows.append([sig.label, _num(sig.x[index]), _num(sig.y[index]), _num(float(score[index]), 3)])
        summary.append((int(found.size), 100.0 * found.size / sig.y.size, float(np.max(np.abs(score))) if score.size else 0.0, scale))
    count, share, worst, scale = summary[0]
    unit = signals[0].x_unit
    return {"kind": "analysis", "tool": tool, "title": "Values that do not fit", "xLabel": f"Time ({unit})", "yLabel": "Value", "series": series, "markers": markers,
            "metrics": [_metric("Outliers", count), _metric("Share", _num(share, 3), "%"), _metric("Worst", _num(worst, 3), "× the usual spread"), _metric("Usual spread", _num(scale))],
            "table": {"columns": ["Signal", f"At ({unit})", "Value", "Times the usual spread"], "rows": rows},
            "note": "Give a window when the signal drifts: each value is then held against the values around it."}


def _step_response(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Step response"
    if (bad := _need(tool, signals, 1, 16)):
        return bad
    band = _f(p, "band", 2.0) / 100.0
    series, hlines, vlines, rows = [], [], [], []
    for sig in signals:
        n = sig.y.size
        edge = max(2, n // 10)
        start, final = float(np.median(sig.y[:edge])), float(np.median(sig.y[-edge:]))
        height = final - start
        series.append(_line(sig.label, sig.x, sig.y))
        if abs(height) < 1e-12 * max(1.0, abs(final)) or abs(height) < 3 * float(np.std(sig.y[:edge]) + np.std(sig.y[-edge:])) / 2 + 1e-15:
            rows.append([sig.label, _num(start), _num(final), None, None, None, None, None])
            continue
        level = (sig.y - start) / height                      # 0 before the step, 1 after it

        def crossing(fraction: float) -> float:
            above = np.flatnonzero(level >= fraction)
            if not above.size:
                return float("nan")
            k = int(above[0])
            if k == 0:
                return float(sig.x[0])
            a, b = level[k - 1], level[k]
            return float(sig.x[k - 1] + (fraction - a) / (b - a) * (sig.x[k] - sig.x[k - 1])) if b != a else float(sig.x[k])

        t10, t50, t90 = crossing(0.1), crossing(0.5), crossing(0.9)
        overshoot = max(0.0, float(level.max()) - 1.0) * 100.0
        outside = np.flatnonzero(np.abs(level - 1.0) > band)
        settled = float(sig.x[min(int(outside[-1]) + 1, n - 1)]) if outside.size else float(sig.x[0])
        settling = settled - t10 if math.isfinite(t10) else float("nan")
        rows.append([sig.label, _num(start), _num(final), _num(t90 - t10), _num(overshoot, 3), _num(settling), _num(t50), _num(float(sig.x[int(np.argmax(level))]))])
        if sig is signals[0]:
            hlines += [{"y": final, "label": "final"}, {"y": final + band * height, "label": f"±{band * 100:g} %"}, {"y": final - band * height}]
            vlines += [{"x": t10, "label": "10 %"}, {"x": t90, "label": "90 %"}, {"x": settled, "label": "settled"}]
    first = rows[0]
    unit = signals[0].x_unit
    if first[3] is None:
        return {"kind": "analysis", "tool": tool, "title": "Step response", "xLabel": f"Time ({unit})", "yLabel": "Value", "series": series, "metrics": [],
                "table": {"columns": ["Signal", "Before", "After", "Rise time", "Overshoot (%)", "Settling time", "Half way at", "Highest at"], "rows": rows},
                "error": f"{first[0]} does not step: it begins and ends at the same level. Set X min and X max so that the range begins before the step and ends after it has settled."}
    return {"kind": "analysis", "tool": tool, "title": "Step response", "xLabel": f"Time ({unit})", "yLabel": "Value", "series": series, "hlines": hlines, "vlines": vlines,
            "metrics": [_metric("Rise time 10–90 %", first[3], unit), _metric("Overshoot", first[4], "%"), _metric(f"Settled within ±{band * 100:g} %", first[5], unit, "From 10 % of the step"),
                        _metric("From", first[1]), _metric("To", first[2])],
            "table": {"columns": ["Signal", "Before", "After", f"Rise time ({unit})", "Overshoot (%)", f"Settling time ({unit})", f"Half way at ({unit})", f"Highest at ({unit})"], "rows": rows},
            "note": "The levels before and after are the medians of the first and the last tenth of the range."}


def _pulses(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Pulses and edges"
    if (bad := _need(tool, signals, 1, 8)):
        return bad
    series, hlines, markers, rows = [], [], [], []
    for sig in signals:
        low, high = np.percentile(sig.y, [5, 95])
        swing = float(high - low)
        level = _f(p, "level", float("nan"))
        if not math.isfinite(level) or str(p.get("level", "")).strip() == "":
            level = float(low + high) / 2.0
        hyst = _f(p, "hysteresis", 10.0) / 100.0 * swing / 2.0
        state = np.zeros(sig.y.size, dtype=bool)
        current = bool(sig.y[0] > level)
        for k, value in enumerate(sig.y):                     # a Schmitt trigger: noise at the level makes no edges
            if current and value < level - hyst:
                current = False
            elif not current and value > level + hyst:
                current = True
            state[k] = current
        change = np.flatnonzero(np.diff(state.astype(np.int8)))
        rising = sig.x[change[state[change + 1]] + 1] if change.size else np.array([])
        falling = sig.x[change[~state[change + 1]] + 1] if change.size else np.array([])
        periods = np.diff(rising)
        series.append(_line(sig.label, sig.x, sig.y))
        if sig is signals[0]:
            hlines.append({"y": level, "label": "level"})
            markers += [{"x": float(t), "y": level} for t in np.concatenate([rising, falling])[:400]]
        highs = [f - r for r in rising for f in [falling[falling > r][:1]] if f.size for f in [float(f[0])]] if rising.size and falling.size else []
        mean_period = float(periods.mean()) if periods.size else float("nan")
        duty = 100.0 * float(np.mean(highs)) / mean_period if highs and math.isfinite(mean_period) and mean_period > 0 else 100.0 * float(np.mean(state))
        rows.append([sig.label, int(rising.size), int(falling.size), _num(1.0 / mean_period) if mean_period and math.isfinite(mean_period) else None, _num(mean_period),
                     _num(float(periods.std())) if periods.size > 1 else None, _num(duty, 4), _num(float(np.mean(highs))) if highs else None, _num(float(low)), _num(float(high))])
    first = rows[0]
    unit = signals[0].x_unit
    return {"kind": "analysis", "tool": tool, "title": "Pulses and edges", "xLabel": f"Time ({unit})", "yLabel": "Value", "series": series, "hlines": hlines, "markers": markers,
            "metrics": [_metric("Frequency", first[3], signals[0].f_unit), _metric("Period", first[4], unit), _metric("Period varies by (std)", first[5], unit, "Jitter from cycle to cycle"),
                        _metric("Duty", first[6], "%"), _metric("Rising edges", first[1]), _metric("Low / high level", f"{first[8]} / {first[9]}")],
            "table": {"columns": ["Signal", "Rising", "Falling", f"Frequency ({signals[0].f_unit})", f"Period ({unit})", f"Period std ({unit})", "Duty (%)", f"High time ({unit})", "Low level", "High level"], "rows": rows},
            "note": "" if first[1] else "No edge found: the signal never crosses the level."}


def _autocorrelation(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    from scipy import signal as sp
    tool = "Autocorrelation"
    if (bad := _need(tool, signals, 1, 16)):
        return bad
    series, rows = [], []
    for sig in signals:
        _x, y, fs = _uniform(sig)
        y = y - y.mean()
        full = sp.correlate(y, y, mode="full", method="fft")[y.size - 1:]
        if full[0] <= 0:
            continue
        corr = full / full[0]
        lags = np.arange(corr.size) / (fs or 1.0)
        keep = max(8, int(corr.size * min(max(_f(p, "share", 50.0), 1.0), 100.0) / 100.0))
        corr, lags = corr[:keep], lags[:keep]
        found, _info = sp.find_peaks(corr, height=0.1)
        period = float(lags[found[0]]) if found.size else float("nan")
        below = np.flatnonzero(corr < 1.0 / math.e)
        series.append(_line(sig.label, lags, corr))
        rows.append([sig.label, _num(period), _num(1.0 / period) if period and math.isfinite(period) else None, _num(float(corr[found[0]]), 3) if found.size else None,
                     _num(float(lags[below[0]])) if below.size else None])
    if not series:
        return _fail(tool, "The signal is constant: there is nothing to correlate.")
    unit = signals[0].x_unit
    return {"kind": "analysis", "tool": tool, "title": "Does the signal repeat?", "xLabel": f"Shift ({unit})", "yLabel": "Likeness to itself", "series": series, "hlines": [{"y": 0.0}],
            "metrics": [_metric("Repeats every", rows[0][1], unit), _metric("That is", rows[0][2], signals[0].f_unit), _metric("How alike after one period", rows[0][3], "", "1: exactly the same"),
                        _metric("Forgets itself after", rows[0][4], unit, "The shift at which the likeness falls to 1/e")],
            "table": {"columns": ["Signal", f"Repeats every ({unit})", f"Frequency ({signals[0].f_unit})", "Likeness there", f"Forgets itself after ({unit})"], "rows": rows},
            "note": "" if rows[0][1] else "No repetition found in the shifts shown."}


def _delay(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    from scipy import signal as sp
    tool = "Delay between two signals"
    if (bad := _need(tool, signals, 2, 16)):
        return bad
    ref = _pick(signals, p.get("reference"), 0)
    other = _pick(signals, p.get("other"), 1 if signals[0] is ref else 0)
    if other is ref:
        other = next(s for s in signals if s is not ref)
    fs = _rate(ref.x)
    grid = np.arange(max(ref.x[0], other.x[0]), min(ref.x[-1], other.x[-1]), 1.0 / (fs or 1.0))
    if grid.size < 16:
        return _fail(tool, "The two signals share too little of the time axis.")
    a, b = np.interp(grid, ref.x, ref.y), np.interp(grid, other.x, other.y)
    a, b = a - a.mean(), b - b.mean()
    scale = float(np.sqrt(np.sum(a * a) * np.sum(b * b)))
    if scale <= 0:
        return _fail(tool, "One of the signals is constant.")
    corr = sp.correlate(b, a, mode="full", method="fft") / scale
    lags = sp.correlation_lags(b.size, a.size, mode="full") / (fs or 1.0)
    reach = _f(p, "max_shift", 0.0)
    if reach > 0:
        keep = np.abs(lags) <= reach
        corr, lags = corr[keep], lags[keep]
    k = int(np.argmax(np.abs(corr)))
    shift = float(lags[k])
    if 0 < k < corr.size - 1:                                 # between two samples: the top of a parabola through three
        y0, y1, y2 = abs(corr[k - 1]), abs(corr[k]), abs(corr[k + 1])
        bend = y0 - 2 * y1 + y2
        if bend != 0:
            shift += 0.5 * (y0 - y2) / bend / (fs or 1.0)
    unit = ref.x_unit
    return {"kind": "analysis", "tool": tool, "title": f"{other.label} against {ref.label}", "xLabel": f"Shift of {other.label} ({unit})", "yLabel": "Likeness",
            "series": [_line("likeness", lags, corr)], "vlines": [{"x": shift, "label": "best"}], "hlines": [{"y": 0.0}],
            "metrics": [_metric(f"{other.label} is {'late' if shift > 0 else 'early'} by", _num(abs(shift)), unit), _metric("Likeness there", _num(float(corr[k]), 4), "", "1: the same shape; negative: upside down"),
                        _metric("In samples", _num(shift * (fs or 1.0), 4)), _metric("Likeness without a shift", _num(float(np.corrcoef(a, b)[0, 1]), 4))],
            "table": {"columns": ["Reference", "Other", f"Delay ({unit})", "Likeness"], "rows": [[ref.label, other.label, _num(shift), _num(float(corr[k]), 4)]]}}


def _transfer(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    from scipy import signal as sp
    tool = "Transfer function"
    if (bad := _need(tool, signals, 2, 64)):
        return bad
    inp = _pick(signals, p.get("input"), 0)
    out = _pick(signals, p.get("output"), 1 if signals[0] is inp else 0)
    if out is inp:
        out = next(s for s in signals if s is not inp)
    fs = _rate(inp.x)
    grid = np.arange(max(inp.x[0], out.x[0]), min(inp.x[-1], out.x[-1]), 1.0 / (fs or 1.0))
    if grid.size < 64:
        return _fail(tool, "The two signals share too little of the time axis.")
    a, b = np.interp(grid, inp.x, inp.y), np.interp(grid, out.x, out.y)
    seg = min(_i(p, "segment", 1024, 32, 1 << 20), grid.size)
    freqs, pxx = sp.welch(a, fs=fs or 1.0, nperseg=seg)
    _f2, pxy = sp.csd(a, b, fs=fs or 1.0, nperseg=seg)
    _f3, coh = sp.coherence(a, b, fs=fs or 1.0, nperseg=seg)
    good = pxx[1:] > 0
    freqs, h, coh = freqs[1:][good], (pxy[1:] / np.where(pxx[1:] > 0, pxx[1:], 1.0))[good], coh[1:][good]
    if freqs.size < 3:
        return _fail(tool, "The input holds no signal to measure with.")
    gain = 20.0 * np.log10(np.maximum(np.abs(h), 1e-15))
    phase = np.degrees(np.unwrap(np.angle(h)))
    trusted = coh >= 0.8
    low_gain = float(np.median(gain[: max(3, gain.size // 20)]))
    below = np.flatnonzero(gain < low_gain - 3.0)
    corner = float(freqs[below[0]]) if below.size else float("nan")
    unit = inp.f_unit
    log_x = bool(p.get("log_x", True))
    common = {"kind": "analysis", "tool": tool, "xLog": log_x}
    return {**common, "title": f"From {inp.label} to {out.label}", "xLabel": f"Frequency ({unit})",
            "panels": [{**common, "yLabel": "Gain (dB)", "series": [_line("gain", freqs, gain)], "hlines": [{"y": low_gain - 3.0, "label": "−3 dB"}]},
                       {**common, "yLabel": "Phase (°)", "series": [_line("phase", freqs, phase)]},
                       {**common, "yLabel": "Coherence", "xLabel": f"Frequency ({unit})", "series": [_line("coherence", freqs, coh)], "hlines": [{"y": 0.8, "label": "trust above"}]}],
            "metrics": [_metric("Gain at low frequency", _num(low_gain, 4), "dB"), _metric("−3 dB at", _num(corner), unit, "Where the gain has fallen 3 dB below the low-frequency gain"),
                        _metric("Phase there", _num(float(np.interp(corner, freqs, phase)), 4) if math.isfinite(corner) else None, "°"),
                        _metric("Trusted", _num(100.0 * float(np.mean(trusted)), 3), "% of the frequencies", "Coherence of 0.8 or more: the output there follows the input")],
            "table": {"columns": [f"Frequency ({unit})", "Gain (dB)", "Phase (°)", "Coherence"],
                      "rows": [[_num(freqs[i]), _num(gain[i], 4), _num(phase[i], 4), _num(coh[i], 3)] for i in np.unique(np.geomspace(1, freqs.size, 24).astype(int) - 1)]},
            "note": "Where the coherence is low the input had too little signal, or noise ruled: gain and phase mean nothing there."}


def _harmonics(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Harmonics and distortion"
    if (bad := _need(tool, signals, 1, 64)):
        return bad
    sig = _pick(signals, p.get("signal"), 0)
    _x, y, fs = _uniform(sig)
    n = y.size
    window = np.blackman(n) if n < 16 else __import__("scipy.signal", fromlist=["windows"]).windows.blackmanharris(n)
    spectrum = np.abs(np.fft.rfft((y - y.mean()) * window)) ** 2
    freqs = np.fft.rfftfreq(n, 1.0 / (fs or 1.0))
    width = 4                                                 # bins on each side that belong to one line of this window
    wanted = _f(p, "fundamental", 0.0)
    start = int(np.argmin(np.abs(freqs - wanted))) if wanted > 0 else int(np.argmax(spectrum[width:]) + width)
    start = max(width, min(start, spectrum.size - 1))
    lo, hi = max(1, start - width), min(spectrum.size, start + width + 1)
    fund = lo + int(np.argmax(spectrum[lo:hi]))
    f0 = float(np.sum(freqs[max(1, fund - width):fund + width + 1] * spectrum[max(1, fund - width):fund + width + 1]) / np.sum(spectrum[max(1, fund - width):fund + width + 1]))

    def power_at(freq: float) -> tuple[float, int]:
        k = int(round(freq / (freqs[1] - freqs[0])))
        if k < 1 or k >= spectrum.size:
            return 0.0, -1
        a, b = max(1, k - width), min(spectrum.size, k + width + 1)
        return float(np.sum(spectrum[a:b])), a + int(np.argmax(spectrum[a:b]))

    p_fund, _k = power_at(f0)
    count = _i(p, "harmonics", 9, 1, 50)
    rows, markers, p_harm, taken = [], [], 0.0, np.zeros(spectrum.size, dtype=bool)
    taken[:width + 1] = True
    taken[max(0, fund - width):fund + width + 1] = True
    level = 10.0 * np.log10(np.maximum(spectrum / max(spectrum.max(), 1e-300), 1e-30))
    markers.append({"x": f0, "y": 0.0, "label": "1"})
    for order in range(2, count + 2):
        freq = order * f0
        if freq >= freqs[-1]:
            break
        power, k = power_at(freq)
        if k < 0:
            break
        p_harm += power
        taken[max(0, k - width):k + width + 1] = True
        rows.append([order, _num(freq), _num(10.0 * math.log10(max(power, 1e-300) / p_fund), 4)])
        markers.append({"x": float(freqs[k]), "y": float(level[k]), "label": str(order)})
    p_noise = float(np.sum(spectrum[~taken]))
    spur = float(np.max(spectrum[~taken])) if np.any(~taken) else 0.0
    thd = 10.0 * math.log10(max(p_harm, 1e-300) / p_fund)
    snr = 10.0 * math.log10(p_fund / max(p_noise, 1e-300))
    sinad = 10.0 * math.log10(p_fund / max(p_noise + p_harm, 1e-300))
    return {"kind": "analysis", "tool": tool, "title": f"Tone analysis of {sig.label}", "xLabel": f"Frequency ({sig.f_unit})", "yLabel": "Level against the tone (dBc)",
            "series": [_line(sig.label, freqs[1:], level[1:])], "markers": markers,
            "metrics": [_metric("Tone", _num(f0, 7), sig.f_unit), _metric("THD", _num(thd, 4), "dBc", "The harmonics together against the tone"),
                        _metric("THD", _num(100.0 * 10 ** (thd / 20.0), 4), "%"), _metric("SNR", _num(snr, 4), "dB", "The tone against everything that is neither the tone nor a harmonic"),
                        _metric("SINAD", _num(sinad, 4), "dB"), _metric("ENOB", _num((sinad - 1.76) / 6.02, 4), "bits", "The resolution an ideal converter with this SINAD would have"),
                        _metric("SFDR", _num(10.0 * math.log10(p_fund / max(spur, max((10 ** (r[2] / 10.0) * p_fund for r in rows), default=0.0), 1e-300)), 4), "dBc", "The tone against the largest other line")],
            "table": {"columns": ["Harmonic", f"Frequency ({sig.f_unit})", "Level (dBc)"], "rows": rows},
            "note": "Meant for one steady tone over many periods. The level axis is relative to the strongest line."}


def _allan(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Allan deviation"
    if (bad := _need(tool, signals, 1, 32)):
        return bad
    series, rows = [], []
    for sig in signals:
        _x, y, fs = _uniform(sig)
        if fs <= 0:
            continue
        n = y.size
        sums = np.concatenate([[0.0], np.cumsum(y)]) / fs      # the integral of the signal
        sizes = np.unique(np.geomspace(1, max(1, n // 3), 60).astype(int))
        taus, devs = [], []
        for m in sizes:
            if n - 2 * m < 1:
                break
            second = sums[2 * m:] - 2.0 * sums[m:-m] + sums[:-2 * m]
            tau = m / fs
            taus.append(tau)
            devs.append(math.sqrt(float(np.mean(second ** 2)) / (2.0 * tau * tau)))
        if len(taus) < 3:
            continue
        taus_a, devs_a = np.asarray(taus), np.asarray(devs)
        k = int(np.argmin(devs_a))
        at_one = float(np.exp(np.interp(0.0, np.log(taus_a), np.log(np.maximum(devs_a, 1e-300))))) if taus_a[0] <= 1.0 <= taus_a[-1] else float("nan")
        series.append({"label": sig.label, "x": taus, "y": devs})
        rows.append([sig.label, _num(devs_a[k]), _num(taus_a[k]), _num(at_one), _num(devs_a[0]), _num(taus_a[-1])])
    if not series:
        return _fail(tool, "Too few values: the Allan deviation needs a long, still recording.")
    unit = signals[0].x_unit
    return {"kind": "analysis", "tool": tool, "title": "How stable the signal is, by averaging time", "xLabel": f"Averaging time τ ({unit})", "yLabel": "Allan deviation", "xLog": True, "yLog": True,
            "series": series,
            "metrics": [_metric("Lowest", rows[0][1], "", "The bias instability: averaging longer than this no longer helps"), _metric("At an averaging time of", rows[0][2], unit),
                        _metric(f"At τ = 1 {unit}", rows[0][3], "", "The white-noise part: for a gyroscope its angle random walk"), _metric("Unaveraged", rows[0][4])],
            "table": {"columns": ["Signal", "Lowest", f"At τ ({unit})", "At τ = 1", "At the shortest τ", f"Longest τ ({unit})"], "rows": rows},
            "note": "Record the sensor at rest. Left of the lowest point white noise rules, right of it drift."}


def _envelope(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    from scipy import signal as sp
    tool = "Envelope"
    if (bad := _need(tool, signals, 1, 16)):
        return bad
    series, rows = [], []
    for sig in signals:
        x, y, fs = _uniform(sig)
        mean = float(y.mean())
        analytic = sp.hilbert(y - mean)
        env = np.abs(analytic)
        freq = np.diff(np.unwrap(np.angle(analytic))) * (fs or 1.0) / (2.0 * math.pi)
        inner = slice(max(1, y.size // 20), -max(1, y.size // 20))          # the ends of a Hilbert transform are unreliable
        series.append(_line(f"{sig.label} as measured", x, y, alpha=0.4))
        series.append(_line(f"{sig.label} envelope", x, mean + env))
        series.append(_line(f"{sig.label} lower envelope", x, mean - env))
        fit = np.polyfit(x[inner], np.log(np.maximum(env[inner], 1e-300)), 1) if env[inner].size > 3 else [0.0, 0.0]
        rows.append([sig.label, _num(float(env[inner].mean())), _num(float(env[inner].max())), _num(float(env[inner].min())), _num(float(np.median(freq[inner]))),
                     _num(-1.0 / fit[0]) if fit[0] < 0 else None])
    unit = signals[0].x_unit
    return {"kind": "analysis", "tool": tool, "title": "Amplitude over time", "xLabel": f"Time ({unit})", "yLabel": "Value", "series": series,
            "metrics": [_metric("Mean amplitude", rows[0][1]), _metric("Largest", rows[0][2]), _metric("Smallest", rows[0][3]), _metric("Frequency of the oscillation", rows[0][4], signals[0].f_unit),
                        _metric("Decays to 1/e in", rows[0][5], unit, "For a ringing that dies away: its time constant")],
            "table": {"columns": ["Signal", "Mean amplitude", "Largest", "Smallest", f"Frequency ({signals[0].f_unit})", f"Decay time ({unit})"], "rows": rows},
            "note": "Meant for one oscillation whose amplitude changes: a ringing, a beat, a modulated carrier."}


def _difference(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Difference of two signals"
    if (bad := _need(tool, signals, 2, 4)):
        return bad
    ref = _pick(signals, p.get("reference"), 0)
    others = [s for s in signals if s is not ref]
    relative = str(p.get("show") or "difference") == "percent of the reference"
    series, rows = [], []
    for sig in others:
        grid = sig.x[(sig.x >= ref.x[0]) & (sig.x <= ref.x[-1])]
        if grid.size < 2:
            continue
        b = np.interp(grid, sig.x, sig.y)
        a = np.interp(grid, ref.x, ref.y)
        diff = b - a
        shown = 100.0 * diff / np.where(np.abs(a) > 1e-12 * max(1.0, float(np.max(np.abs(a)))), a, np.nan) if relative else diff
        series.append(_line(f"{sig.label} − {ref.label}", grid, np.nan_to_num(shown, nan=0.0)))
        worst = int(np.argmax(np.abs(diff)))
        rows.append([sig.label, _num(float(diff.mean())), _num(float(np.sqrt(np.mean(diff ** 2)))), _num(float(np.abs(diff).max())), _num(float(grid[worst])),
                     _num(float(np.corrcoef(a, b)[0, 1]), 4) if np.ptp(a) > 0 and np.ptp(b) > 0 else None])
    if not rows:
        return _fail(tool, "The signals do not share any of the time axis.")
    unit = ref.x_unit
    return {"kind": "analysis", "tool": tool, "title": f"Against {ref.label}", "xLabel": f"Time ({unit})", "yLabel": "Difference (%)" if relative else "Difference", "series": series, "hlines": [{"y": 0.0}],
            "metrics": [_metric("Mean difference", rows[0][1], "", "A steady offset between the two"), _metric("RMS difference", rows[0][2]), _metric("Largest", rows[0][3]), _metric("At", rows[0][4], unit),
                        _metric("Correlation", rows[0][5])],
            "table": {"columns": ["Signal", "Mean difference", "RMS difference", "Largest", f"At ({unit})", "Correlation"], "rows": rows}}


def _energy(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Charge and energy"
    if (bad := _need(tool, signals, 1, 4)):
        return bad
    current = _pick(signals, p.get("current"), 0)
    volts_fixed = _f(p, "voltage", 0.0)
    voltage = _pick(signals, p.get("voltage_signal"), -1) if str(p.get("voltage_signal") or "").strip() else None
    scale = {"A": 1.0, "mA": 1e-3, "µA": 1e-6, "nA": 1e-9}.get(str(p.get("unit") or "A"), 1.0)
    amps = current.y * scale
    if not current.timed:
        return _fail(tool, "This needs a time axis in seconds: the file has no Timestamp column.")
    charge = np.concatenate([[0.0], np.cumsum(0.5 * (amps[1:] + amps[:-1]) * np.diff(current.x))])
    span = float(current.x[-1] - current.x[0])
    metrics = [_metric("Mean current", _num(float(charge[-1] / span) / scale if span > 0 else float(amps.mean()) / scale), str(p.get("unit") or "A")),
               _metric("Peak current", _num(float(amps.max()) / scale), str(p.get("unit") or "A")), _metric("Charge", _num(charge[-1] / 3.6), "mAh"), _metric("Charge", _num(charge[-1]), "C")]
    series = [_line("charge (mAh)", current.x, charge / 3.6)]
    rows = [["Time span", _num(span), "s"], ["Charge", _num(charge[-1] / 3.6), "mAh"]]
    y_label = "Charge (mAh)"
    if voltage is not None or volts_fixed > 0:
        volts = np.interp(current.x, voltage.x, voltage.y) if voltage is not None else np.full(amps.size, volts_fixed)
        power = volts * amps
        energy = np.concatenate([[0.0], np.cumsum(0.5 * (power[1:] + power[:-1]) * np.diff(current.x))])
        series = [_line("energy (mWh)", current.x, energy / 3.6)]
        y_label = "Energy (mWh)"
        metrics += [_metric("Mean power", _num(float(energy[-1] / span) * 1e3 if span > 0 else 0.0), "mW"), _metric("Peak power", _num(float(power.max()) * 1e3), "mW"),
                    _metric("Energy", _num(energy[-1] / 3.6), "mWh"), _metric("Energy", _num(energy[-1]), "J")]
        rows += [["Energy", _num(energy[-1] / 3.6), "mWh"], ["Mean power", _num(float(energy[-1] / span) * 1e3 if span > 0 else 0.0), "mW"]]
    capacity = _f(p, "battery_mah", 0.0)
    if capacity > 0 and charge[-1] > 0 and span > 0:
        hours = capacity / (charge[-1] / 3.6) * span / 3600.0
        metrics.append(_metric("A battery of that size lasts", _num(hours if hours < 48 else hours / 24.0, 4), "hours" if hours < 48 else "days", "If the recording repeats unchanged"))
        rows.append(["Battery life", _num(hours), "h"])
    return {"kind": "analysis", "tool": tool, "title": f"What {current.label} adds up to", "xLabel": "Time (s)", "yLabel": y_label, "series": series, "metrics": metrics,
            "table": {"columns": ["Quantity", "Value", "Unit"], "rows": rows},
            "note": "Give a supply voltage, or a voltage signal, for power and energy." if voltage is None and volts_fixed <= 0 else ""}


def _time_above(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Time above a level"
    if (bad := _need(tool, signals, 1, 4)):
        return bad
    below = str(p.get("side") or "above") == "below"
    series, hlines, rows = [], [], []
    for sig in signals:
        level = _f(p, "level", float("nan"))
        if not math.isfinite(level) or str(p.get("level", "")).strip() == "":
            level = float(np.mean(sig.y))
        inside = sig.y < level if below else sig.y > level
        steps = np.diff(sig.x)
        held = float(np.sum(steps[inside[:-1]]))
        span = float(sig.x[-1] - sig.x[0])
        change = np.flatnonzero(np.diff(inside.astype(np.int8)))
        starts = sig.x[change[inside[change + 1]] + 1]
        ends = sig.x[change[~inside[change + 1]] + 1]
        if inside[0]:
            starts = np.concatenate([[sig.x[0]], starts])
        if inside[-1]:
            ends = np.concatenate([ends, [sig.x[-1]]])
        lengths = ends[:starts.size] - starts[:ends.size] if starts.size and ends.size else np.array([])
        series.append(_line(sig.label, sig.x, sig.y))
        if sig is signals[0]:
            hlines.append({"y": level, "label": "level"})
        rows.append([sig.label, _num(level), _num(held), _num(100.0 * held / span if span > 0 else 0.0, 4), int(starts.size), _num(float(lengths.max())) if lengths.size else None,
                     _num(float(lengths.mean())) if lengths.size else None])
    unit = signals[0].x_unit
    word = "below" if below else "above"
    return {"kind": "analysis", "tool": tool, "title": f"Time {word} the level", "xLabel": f"Time ({unit})", "yLabel": "Value", "series": series, "hlines": hlines,
            "metrics": [_metric(f"Time {word}", rows[0][2], unit), _metric("Share of the range", rows[0][3], "%"), _metric("Times it went there", rows[0][4]),
                        _metric("Longest stay", rows[0][5], unit), _metric("Mean stay", rows[0][6], unit)],
            "table": {"columns": ["Signal", "Level", f"Time {word} ({unit})", "Share (%)", "Times", f"Longest ({unit})", f"Mean ({unit})"], "rows": rows}}


# ── clustering ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _cluster_signals(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    from scipy.cluster import hierarchy
    from scipy.spatial.distance import squareform
    tool = "Cluster signals"
    if (bad := _need(tool, signals, 3, 8)):
        return bad
    n = min(s.y.size for s in signals)
    data = np.vstack([s.y[:n] for s in signals])
    spread = data.std(axis=1)
    flat = [signals[i].label for i in range(len(signals)) if spread[i] <= 0]
    if flat:
        return _fail(tool, f"{flat[0]} never changes, so it is like no other signal: take it out.")
    corr = np.clip(np.corrcoef(data), -1.0, 1.0)
    by_sign = str(p.get("alike") or "").startswith("same direction")
    distance = (1.0 - corr) / 2.0 if by_sign else 1.0 - np.abs(corr)          # 0: the same shape; 1: nothing in common
    np.fill_diagonal(distance, 0.0)
    links = hierarchy.linkage(squareform(np.maximum((distance + distance.T) / 2.0, 0.0), checks=False), method="average")
    wanted = _i(p, "groups", 0, 0, len(signals))
    cut = min(max(_f(p, "threshold", 0.5), 0.01), 1.0)
    groups = hierarchy.fcluster(links, wanted, criterion="maxclust") if wanted >= 2 else hierarchy.fcluster(links, cut, criterion="distance")
    shown_cut = float(links[-(wanted - 1), 2] + links[-wanted, 2]) / 2.0 if 2 <= wanted <= len(signals) - 1 else (cut if wanted < 2 else 0.0)
    tree = hierarchy.dendrogram(links, no_plot=True, color_threshold=shown_cut, labels=[s.label for s in signals])
    palette: dict[str, int] = {}
    series = [{"label": "_link", "x": list(xs), "y": list(ys), "color": palette.setdefault(colour, len(palette))}
              for xs, ys, colour in zip(tree["icoord"], tree["dcoord"], tree["color_list"])]
    order = list(tree["leaves"])
    names = sorted(set(int(g) for g in groups), key=lambda g: min(order.index(i) for i in range(len(signals)) if groups[i] == g))
    rows = []
    for number, group in enumerate(names, start=1):
        members = [i for i in order if groups[i] == group]
        inside = [abs(corr[a, b]) for k, a in enumerate(members) for b in members[k + 1:]]
        centre = max(members, key=lambda i: float(np.mean([abs(corr[i, j]) for j in members])))
        rows.append([number, len(members), ", ".join(signals[i].label for i in members), signals[centre].label if len(members) > 1 else "–", _num(float(np.mean(inside)), 3) if inside else None])
    alone = sum(1 for r in rows if r[1] == 1)
    return {"kind": "analysis", "tool": tool, "title": "Signals that behave alike, joined", "yLabel": "How unlike (0: the same shape)", "series": series,
            "hlines": [{"y": shown_cut, "label": "groups are cut here"}] if shown_cut > 0 else [],
            "xTickLabels": {"positions": [5.0 + 10.0 * k for k in range(len(order))], "labels": [signals[i].label for i in order]},
            "metrics": [_metric("Groups", len(rows)), _metric("Largest group", max(r[1] for r in rows), "signals"), _metric("Signals on their own", alone),
                        _metric("Cut at", _num(shown_cut, 3), "", "Signals joined below this height are in one group")],
            "table": {"columns": ["Group", "Signals", "Members", "Most typical", "Mean |r| inside"], "rows": rows},
            "note": "Two signals join low in the tree when they have the same shape. \"Most typical\" is the one to keep if you want one signal per group."}


def _kmeans(points: np.ndarray, k: int, seed: int = 1) -> tuple[np.ndarray, np.ndarray]:
    from scipy.cluster.vq import kmeans2
    best = None
    for attempt in range(3):                                   # a start can be unlucky: the tightest of three is taken
        centres, labels = kmeans2(points, k, minit="++", seed=seed + attempt, iter=30)
        cost = float(np.sum((points - centres[labels]) ** 2))
        if best is None or cost < best[0]:
            best = (cost, centres, labels)
    return best[1], best[2]


def _silhouette(points: np.ndarray, labels: np.ndarray) -> float:
    """How well apart the groups are: near 1 clearly apart, near 0 overlapping. On at most 1500 points."""
    if points.shape[0] > 1500:
        pick = np.linspace(0, points.shape[0] - 1, 1500).astype(int)
        points, labels = points[pick], labels[pick]
    groups = [g for g in np.unique(labels) if np.count_nonzero(labels == g) > 1]
    if len(groups) < 2:
        return -1.0
    dist = np.sqrt(np.maximum(((points[:, None, :] - points[None, :, :]) ** 2).sum(axis=2), 0.0))
    scores = []
    for g in groups:
        mine = labels == g
        own = dist[np.ix_(mine, mine)].sum(axis=1) / max(1, mine.sum() - 1)
        other = np.min([dist[np.ix_(mine, labels == h)].mean(axis=1) for h in groups if h != g], axis=0)
        scores.append((other - own) / np.maximum(np.maximum(own, other), 1e-12))
    return float(np.mean(np.concatenate(scores)))


def _cluster_states(signals: list[Sig], p: dict[str, Any]) -> dict[str, Any]:
    tool = "Cluster into states"
    if (bad := _need(tool, signals, 1, 16)):
        return bad
    base = signals[0]
    data = np.column_stack([np.interp(base.x, s.x, s.y) for s in signals])
    smooth = _i(p, "smooth", 1, 1, max(1, base.x.size // 4))
    if smooth > 1:                                             # short spikes must not make states of their own
        data = np.column_stack([pd.Series(col).rolling(smooth, center=True, min_periods=1).median().to_numpy() for col in data.T])
    scale = data.std(axis=0)
    scale[scale <= 0] = 1.0
    points = (data - data.mean(axis=0)) / scale
    step = max(1, points.shape[0] // 20000)
    sample = points[::step]
    wanted = _i(p, "states", 0, 0, 12)
    tried = []
    if wanted >= 2:
        centres, _labels = _kmeans(sample, wanted)
    else:
        for k in range(2, 7):
            c, l = _kmeans(sample, k)
            tried.append((_silhouette(sample, l), k, c))
        _score, wanted, centres = max(tried, key=lambda item: item[0])
    labels = np.argmin(((points[:, None, :] - centres[None, :, :]) ** 2).sum(axis=2), axis=1)
    order = np.argsort([float(data[labels == g, 0].mean()) if np.any(labels == g) else float("inf") for g in range(centres.shape[0])])
    rank = np.empty_like(order)
    rank[order] = np.arange(order.size)
    labels = rank[labels]                                      # state 1 is the one where the first signal is lowest
    span = float(base.x[-1] - base.x[0]) or 1.0
    steps = np.diff(base.x, append=base.x[-1])
    change = np.flatnonzero(np.diff(labels)) + 1
    starts = np.concatenate([[0], change])
    ends = np.concatenate([change, [labels.size]])
    against = str(p.get("view") or "over time").startswith("signal against")
    if against and len(signals) < 2:
        against = False
    series, rows = [], []
    for g in range(int(labels.max()) + 1):
        mine = labels == g
        if not np.any(mine):
            continue
        visits = [(a, b) for a, b in zip(starts, ends) if labels[a] == g]
        stays = [float(base.x[min(b, labels.size - 1)] - base.x[a]) for a, b in visits]
        every = max(1, int(mine.sum()) // (MAX_POINTS // 2))
        xs = data[mine, 0][::every] if against else base.x[mine][::every]
        ys = data[mine, 1][::every] if against else data[mine, 0][::every]
        series.append({"label": f"state {g + 1}", "x": xs.tolist(), "y": ys.tolist(), "style": "markers", "color": g})
        rows.append([g + 1, _num(100.0 * float(steps[mine].sum()) / span, 4), _num(float(steps[mine].sum())), len(visits), _num(float(np.mean(stays))) if stays else None]
                    + [_num(float(data[mine, j].mean())) for j in range(data.shape[1])])
    quality = _silhouette(sample, np.argmin(((sample[:, None, :] - centres[None, :, :]) ** 2).sum(axis=2), axis=1))
    half = float(np.median(np.diff(base.x))) / 2.0 if base.x.size > 1 else 0.0
    offered = [{"name": f"state {g + 1}", "ranges": [[float(base.x[a]) - half, float(base.x[min(b, labels.size) - 1]) + half] for a, b in zip(starts, ends) if labels[a] == g][:2000]}
               for g in range(int(labels.max()) + 1) if np.any(labels == g)]
    unit = base.x_unit
    longest = max(rows, key=lambda r: r[1])
    return {"kind": "analysis", "tool": tool, "title": "The states the signals are in", "xLabel": signals[0].label if against else f"Time ({unit})",
            "yLabel": signals[1].label if against else signals[0].label, "series": series,
            "metrics": [_metric("States", len(rows), "", "Chosen by how well apart they are" if tried else "As asked"), _metric("How clearly apart", _num(quality, 3), "", "Near 1: clearly apart; near 0: they overlap"),
                        _metric("Most of the time in", f"state {longest[0]}"), _metric("Its share", longest[1], "%"), _metric("Changes of state", int(change.size))],
            "table": {"columns": ["State", "Share of the time (%)", f"Time ({unit})", "Visits", f"Mean stay ({unit})"] + [f"Mean of {s.label}" for s in signals], "rows": rows},
            "offers": offered,
            "note": "Every sample is put into the state whose typical values it is nearest to. With several signals each counts the same, whatever its unit. "
                    "A smoothing window keeps single spikes from counting as changes of state."}


# ── the list of tools ─────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Tool:
    name: str
    group: str
    title: str             # what the plot shows, in a few words
    help: str              # what to do with it
    build: Callable[[list[Sig], dict[str, Any]], dict[str, Any]]
    params: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    needs: int = 1         # signals


def _n(key: str, label: str, default: Any, hint: str = "", **more: Any) -> dict[str, Any]:
    return {"key": key, "label": label, "type": "number", "default": default, "hint": hint, **more}


def _s(key: str, label: str, options: list[str], hint: str = "") -> dict[str, Any]:
    return {"key": key, "label": label, "type": "select", "options": options, "default": options[0], "hint": hint}


def _sig(key: str, label: str, hint: str = "") -> dict[str, Any]:
    return {"key": key, "label": label, "type": "signal", "default": "", "hint": hint}


def _b(key: str, label: str, default: bool, hint: str = "") -> dict[str, Any]:
    return {"key": key, "label": label, "type": "bool", "default": default, "hint": hint}


VIEW, MEASURE, CHANGE, COMPARE, FREQUENCY = "Look at it another way", "Measure", "Change the signal", "Compare signals", "Frequencies"

TOOLS: tuple[Tool, ...] = (
    Tool("XY plot", VIEW, "One signal against another", "Pick two or more signals. One is the X axis; a line is fitted through each of the others.", _xy_plot,
         (_sig("x_signal", "X axis", "Empty: the first signal picked"),), needs=2),
    Tool("Box plot", VIEW, "The spread of each signal, side by side", "The box holds the middle half of the values, the line in it is the median.", _box_plot),
    Tool("Cumulative distribution", VIEW, "What share of the values lies below a level", "Read a percentile off the curve; the table lists the usual ones.", _cdf),
    Tool("Normal probability plot", VIEW, "Is the signal normally distributed?", "Dots on the line: normal noise. A bend at the ends: outliers or a limit.", _qq),
    Tool("Signal heat map", VIEW, "Many signals as strips of colour over time", "Good for seeing which of many channels changes when.", _heat_strip,
         (_s("scale", "Colours", ["each signal by its own range", "one scale for all"]),)),
    Tool("Correlation matrix", COMPARE, "Which signals move together", "Pick several signals. Red: they rise together; blue: one rises as the other falls.", _correlation, needs=2),
    Tool("Cluster signals", COMPARE, "Groups of signals that behave alike", "Pick many signals: those with the same shape are joined into groups, with one typical signal for each.", _cluster_signals,
         (_n("groups", "Number of groups", 0, "0: decided by the height below", min=0, step=1), _n("threshold", "Join below", 0.5, "0: only identical shapes join; 1: everything joins", min=0.01, max=1, step=0.05),
          _s("alike", "Alike means", ["same shape, either way up", "same direction only"], "Either way up: a signal and its mirror image count as alike")), needs=3),
    Tool("Difference of two signals", COMPARE, "How far signals are from a reference", "Pick the reference and what is compared with it.", _difference,
         (_sig("reference", "Reference", "Empty: the first signal picked"), _s("show", "Show", ["difference", "percent of the reference"])), needs=2),
    Tool("Delay between two signals", COMPARE, "How much later one signal is than another", "Finds the shift at which the two are most alike.", _delay,
         (_sig("reference", "Reference", "Empty: the first signal picked"), _sig("other", "Compared with it", "Empty: the second signal picked"),
          _n("max_shift", "Largest shift to try", 0, "In the unit of the X axis. 0: any", min=0, step="any")), needs=2),
    Tool("Transfer function", COMPARE, "Gain and phase from an input to an output", "Record an input that holds many frequencies (a sweep, noise, a step) and the output.", _transfer,
         (_sig("input", "Input", "Empty: the first signal picked"), _sig("output", "Output", "Empty: the second signal picked"),
          _n("segment", "Segment length", 1024, "Samples per average: longer tells frequencies apart better, with more noise", min=32, step=1), _b("log_x", "Logarithmic frequency axis", True)), needs=2),
    Tool("Spectrogram", FREQUENCY, "Which frequencies are there, and when", "Time runs to the right, frequency upwards, the colour is the level.", _spectrogram,
         (_sig("signal", "Signal", "Empty: the first signal picked"), _n("segment", "Segment length", 256, "Samples per column", min=16, step=1),
          _n("overlap", "Overlap", 75, "Percent that neighbouring segments share", min=0, max=95, step=5), _n("range_db", "Shown below the strongest", 80, "dB", min=10, max=200, step=10))),
    Tool("Power spectral density", FREQUENCY, "Noise density over frequency", "Averaged (Welch), so noise floors can be read off.", _psd,
         (_n("segment", "Segment length", 1024, "Samples per average", min=16, step=1), _s("window", "Window", ["hann", "hamming", "blackman", "flattop", "boxcar"]),
          _b("log_x", "Logarithmic frequency axis", True))),
    Tool("Harmonics and distortion", FREQUENCY, "THD, SNR, SINAD and ENOB of one tone", "Record one steady tone over many periods.", _harmonics,
         (_sig("signal", "Signal", "Empty: the first signal picked"), _n("fundamental", "Frequency of the tone", 0, "0: the strongest line", min=0, step="any"),
          _n("harmonics", "Harmonics counted", 9, "", min=1, max=50, step=1))),
    Tool("Autocorrelation", FREQUENCY, "Does the signal repeat, and how often", "A peak at a shift means the signal looks like itself again after that time.", _autocorrelation,
         (_n("share", "Shifts shown", 50, "Percent of the range", min=1, max=100, step=1),)),
    Tool("Allan deviation", FREQUENCY, "How stable a sensor is, by averaging time", "Record the sensor at rest for as long as you can.", _allan),
    Tool("Filter", CHANGE, "The signal with a filter applied", "The measured signal stays in the plot, pale, behind the filtered one.", _filter,
         (_s("kind", "Filter", ["low-pass", "high-pass", "band-pass", "band-stop", "moving average", "median", "Savitzky-Golay"]),
          _n("cutoff", "Cutoff frequency", 10, "For low-pass and high-pass; the lower one of a band", min=0, step="any"),
          _n("cutoff_high", "Upper cutoff", 100, "Band-pass and band-stop only", min=0, step="any"), _n("order", "Order", 4, "Steepness of the Butterworth filter", min=1, max=10, step=1),
          _n("window", "Window", 21, "Samples: moving average, median and Savitzky-Golay", min=2, step=1))),
    Tool("Derivative and integral", CHANGE, "Rate of change, or the running sum", "Speed from position, charge from current, and the like.", _calculus,
         (_s("operation", "Operation", ["derivative", "integral"]), _n("smooth", "Smooth first over", 1, "Samples, for the derivative. 1: not at all", min=1, step=1))),
    Tool("Rolling statistics", CHANGE, "Mean, spread or RMS in a moving window", "Shows whether noise or level change during the recording.", _rolling,
         (_s("statistic", "Show", ["mean ± std", "RMS", "min and max"]), _n("window", "Window", 200, "Samples", min=2, step=1))),
    Tool("Envelope", CHANGE, "The amplitude of an oscillation over time", "For a ringing, a beat or a modulated carrier.", _envelope),
    Tool("Trend and drift", MEASURE, "The slow change under the noise", "Fits a line or a curve; the table gives slope and drift.", _trend,
         (_n("degree", "Curve of degree", 1, "1: a straight line", min=1, max=6, step=1), _s("show", "Show", ["signal and trend", "what is left"]))),
    Tool("Peaks", MEASURE, "Every peak, with its time and height", "Their spacing gives a frequency.", _peaks,
         (_s("direction", "Find", ["peaks", "valleys"]), _n("prominence", "Stands out by at least", 0, "0: a tenth of the signal's range", min=0, step="any"),
          _n("distance", "At least this far apart", 1, "Samples", min=1, step=1))),
    Tool("Outliers", MEASURE, "Values that do not fit the rest", "Marked in the plot and listed, worst first.", _outliers,
         (_s("method", "Spread measured by", ["robust (MAD)", "standard deviation", "quartiles (IQR)"]), _n("threshold", "Outlier beyond", 4, "Times the usual spread", min=0.5, step=0.5),
          _n("window", "Against the values around it", 0, "Samples of a moving median. 0: against the whole signal", min=0, step=1))),
    Tool("Step response", MEASURE, "Rise time, overshoot and settling time", "Set the range so that it begins before the step and ends after it has settled.", _step_response,
         (_n("band", "Settled within", 2, "Percent of the step", min=0.1, max=50, step=0.5),)),
    Tool("Pulses and edges", MEASURE, "Frequency, period, jitter and duty of a pulse train", "Counts crossings of a level; a hysteresis keeps noise from counting.", _pulses,
         ({"key": "level", "label": "Level", "type": "number", "default": "", "hint": "Empty: half way between low and high", "step": "any"},
          _n("hysteresis", "Hysteresis", 10, "Percent of the swing", min=0, max=90, step=1))),
    Tool("Time above a level", MEASURE, "How long, and how often, the signal is beyond a level", "For duty of a load, time over temperature, time in a fault band.", _time_above,
         ({"key": "level", "label": "Level", "type": "number", "default": "", "hint": "Empty: the mean of the signal", "step": "any"}, _s("side", "Count the time", ["above", "below"]))),
    Tool("Cluster into states", MEASURE, "The operating states in a recording, found by themselves", "For a current trace: sleep, idle, active. For several signals: the combinations that occur. The table says how long each lasts.", _cluster_states,
         (_n("states", "Number of states", 0, "0: found automatically, between 2 and 6", min=0, max=12, step=1), _n("smooth", "Ignore spikes shorter than", 1, "Samples. 1: every sample counts", min=1, step=1),
          _s("view", "Show", ["over time", "signal against signal"], "Signal against signal: the first two signals picked")), ),
    Tool("Charge and energy", MEASURE, "What a current adds up to: charge, energy, battery life", "Pick the current signal. Add a supply voltage for power and energy.", _energy,
         (_sig("current", "Current", "Empty: the first signal picked"), _s("unit", "The current is in", ["A", "mA", "µA", "nA"]),
          _n("voltage", "Supply voltage", 0, "Volts. 0: none, or a signal below", min=0, step="any"), _sig("voltage_signal", "Or a voltage signal", "In volts"),
          _n("battery_mah", "Battery capacity", 0, "mAh, for the battery life. 0: none", min=0, step="any"))),
)

# The tools whose X axis is the time of the recording: a selection is shaded in them, and a drag over them selects a time.
TIME_TOOLS = {"Signal heat map", "Spectrogram", "Filter", "Derivative and integral", "Rolling statistics", "Envelope", "Trend and drift", "Peaks", "Outliers",
              "Step response", "Pulses and edges", "Time above a level", "Charge and energy", "Difference of two signals", "Cluster into states"}
# The tools that describe the values of a signal: they show the selected part of each signal beside the whole.
PER_SELECTION = {"Box plot", "Cumulative distribution"}

TOOL_BY_NAME: dict[str, Tool] = {tool.name: tool for tool in TOOLS}
TOOL_NAMES: list[str] = [tool.name for tool in TOOLS]


def tool_catalogue() -> list[dict[str, Any]]:
    """What the page needs to offer the tools: name, group, a line of help and the options of each."""
    return [{"name": t.name, "group": t.group, "title": t.title, "help": t.help, "needs": t.needs, "params": list(t.params)} for t in TOOLS]


def normalize_tool_params(value: Any) -> dict[str, dict[str, Any]]:
    """Only the options the tools have, as plain values: what a saved layout or a request may carry."""
    out: dict[str, dict[str, Any]] = {}
    given = value if isinstance(value, dict) else {}
    for tool in TOOLS:
        mine = given.get(tool.name) if isinstance(given.get(tool.name), dict) else {}
        kept: dict[str, Any] = {}
        for spec in tool.params:
            raw = mine.get(spec["key"], spec["default"])
            if spec["type"] == "bool":
                kept[spec["key"]] = bool(raw) if not isinstance(raw, str) else raw.strip().lower() in ("1", "true", "yes", "on")
            elif spec["type"] == "select":
                kept[spec["key"]] = raw if raw in spec["options"] else spec["default"]
            elif spec["type"] == "number":
                try:
                    number = float(raw)
                    kept[spec["key"]] = number if math.isfinite(number) else spec["default"]
                except (TypeError, ValueError):
                    kept[spec["key"]] = spec["default"]
            else:
                kept[spec["key"]] = str(raw or "")[:200]
        out[tool.name] = kept
    return out


def build_analysis_panel_payload(
    tool_name: str,
    file_entries: list[PanelFileEntry],
    selected_columns: list[str],
    *,
    params: dict[str, Any] | None = None,
    x_window: tuple[float, float] | None = None,
    x_align: str = "aligned",
    selections: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """`selections`: what is selected in the first file, each {"name", "color", "mask" (one per row), "spans"}."""
    tool = TOOL_BY_NAME.get(str(tool_name))
    if tool is None:
        return _fail(str(tool_name), f"There is no tool called {tool_name}.")
    chosen = [item for item in list(selections or []) if item.get("mask") is not None]
    try:
        signals = _signals(file_entries, selected_columns, x_window, x_align)
        own = list(signals)
        if tool.name in PER_SELECTION:                       # the selected part of each signal, as a signal beside it
            for item in chosen:
                for sig in own:
                    if sig.rows is None:
                        continue
                    part = np.asarray(item["mask"], dtype=bool)[sig.rows]
                    if int(part.sum()) >= 4:
                        signals.append(Sig(f"{sig.label} · {item['name']}", sig.x[part], sig.y[part], sig.timed))
        payload = tool.build(signals, dict(params or {}))
        if tool.name == "XY plot" and len(own) >= 2 and not payload.get("error"):
            xs = _pick(own, (params or {}).get("x_signal"), 0)
            others = [s for s in own if s is not xs]
            payload.update({"xKind": "signal", "xSignal": xs.column, "ySignal": others[0].column})
            for item in chosen:
                for sig in others:
                    if xs.rows is None or sig.rows is None:
                        continue
                    n = min(xs.y.size, sig.y.size)
                    part = np.asarray(item["mask"], dtype=bool)[xs.rows[:n]]
                    step = max(1, int(part.sum()) // MAX_POINTS)
                    if part.any():
                        payload["series"].append({"label": f"{sig.label} · {item['name']}", "x": xs.y[:n][part][::step].tolist(), "y": sig.y[:n][part][::step].tolist(),
                                                  "style": "markers", "hex": item["color"]})
        elif tool.name in TIME_TOOLS and not (tool.name == "Cluster into states" and str((params or {}).get("view") or "").startswith("signal against")):
            payload["xKind"] = "time"
            payload["spans"] = [{"color": item["color"], "ranges": item.get("spans") or []} for item in chosen]
        elif tool.name == "Cumulative distribution" and own:
            payload.update({"xKind": "value", "xSignal": own[0].column})
    except Exception as error:                               # a tool must never take the page down with it
        payload = _fail(tool.name, f"{tool.name} could not be worked out for these signals: {error}")
    payload.setdefault("kind", "analysis")
    payload.setdefault("tool", tool.name)
    payload.setdefault("series", [])
    payload.setdefault("metrics", [])
    return _clean(payload)
