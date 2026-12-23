"""Selections of the CSV plotter: named, coloured sets of samples that every plot shows.

A selection is a rule, not a list of rows (the idea is glue's, https://github.com/glue-viz/glue): stretches of the X axis
and conditions on signals. Because it is a rule it can be shown in a plot of any kind, applied to a file loaded later,
and read by a person::

    {"id": "sel-1", "name": "Selection 1", "color": "#e45756", "visible": True,
     "ranges": [[1.2, 3.4], ...],                       # of the X axis; a sample in any of them is in
     "conditions": [{"signal": "current_mA", "op": ">", "value": 10.0}, ...]}   # and all of these must hold

No ranges means the whole X axis. A selection with neither ranges nor conditions selects nothing.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

COLORS = ["#e45756", "#f2a900", "#54a24b", "#b279a2", "#4c9be8", "#ff7f0e", "#17becf", "#bcbd22"]
OPS = {">": np.greater, ">=": np.greater_equal, "<": np.less, "<=": np.less_equal}
MAX_RANGES = 5000


def merge_ranges(ranges: list[list[float]]) -> list[list[float]]:
    """The same stretches, in order and without overlaps."""
    clean = sorted([min(a, b), max(a, b)] for a, b in ranges if math.isfinite(a) and math.isfinite(b))
    out: list[list[float]] = []
    for lo, hi in clean:
        if out and lo <= out[-1][1]:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return out[:MAX_RANGES]


def subtract_ranges(ranges: list[list[float]], cut: list[float]) -> list[list[float]]:
    lo, hi = min(cut), max(cut)
    out: list[list[float]] = []
    for a, b in merge_ranges(ranges):
        if b <= lo or a >= hi:
            out.append([a, b])
            continue
        if a < lo:
            out.append([a, lo])
        if b > hi:
            out.append([hi, b])
    return out


def intersect_ranges(ranges: list[list[float]], keep: list[float]) -> list[list[float]]:
    lo, hi = min(keep), max(keep)
    return [[max(a, lo), min(b, hi)] for a, b in merge_ranges(ranges) if min(b, hi) > max(a, lo)]


def normalize(value: Any, index: int) -> dict[str, Any]:
    given = value if isinstance(value, dict) else {}
    ranges: list[list[float]] = []
    for item in list(given.get("ranges") or []):
        try:
            ranges.append([float(item[0]), float(item[1])])
        except (TypeError, ValueError, IndexError):
            continue
    conditions = []
    for item in list(given.get("conditions") or []):
        if not isinstance(item, dict) or str(item.get("op")) not in OPS:
            continue
        try:
            number = float(item.get("value"))
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and str(item.get("signal") or "").strip():
            conditions.append({"signal": str(item["signal"]), "op": str(item["op"]), "value": number})
    color = str(given.get("color") or "")
    if not (len(color) == 7 and color.startswith("#") and all(ch in "0123456789abcdefABCDEF" for ch in color[1:])):
        color = COLORS[(index - 1) % len(COLORS)]
    return {"id": str(given.get("id") or f"sel-{index}"), "name": str(given.get("name") or f"Selection {index}")[:60], "color": color,
            "visible": bool(given.get("visible", True)), "ranges": merge_ranges(ranges), "conditions": conditions[:16]}


def mask(selection: dict[str, Any], df: pd.DataFrame, x: np.ndarray) -> np.ndarray:
    """Which rows of the file the selection holds."""
    ranges, conditions = selection.get("ranges") or [], selection.get("conditions") or []
    rows = len(df)
    if not ranges and not conditions:
        return np.zeros(rows, dtype=bool)
    xs = np.asarray(x, dtype=float)[:rows]
    inside = np.ones(rows, dtype=bool)
    if ranges:
        inside = np.zeros(rows, dtype=bool)
        for lo, hi in ranges:
            inside |= (xs >= lo) & (xs <= hi)
    for cond in conditions:
        if cond["signal"] not in df.columns:
            return np.zeros(rows, dtype=bool)
        values = pd.to_numeric(df[cond["signal"]], errors="coerce").to_numpy(dtype=float)
        with np.errstate(invalid="ignore"):
            inside &= OPS[cond["op"]](values, cond["value"])
    return inside


def spans(selected: np.ndarray, x: np.ndarray, limit: int = 600) -> list[list[float]]:
    """The stretches of the X axis the selected rows cover, for shading a plot over time."""
    selected = np.asarray(selected, dtype=bool)
    if not selected.any():
        return []
    xs = np.asarray(x, dtype=float)[:selected.size]
    edges = np.flatnonzero(np.diff(np.concatenate([[0], selected.view(np.int8), [0]])))
    starts, ends = edges[::2], edges[1::2] - 1
    step = float(np.nanmedian(np.diff(xs))) if xs.size > 1 else 0.0
    out = [[float(xs[a]) - step / 2.0, float(xs[b]) + step / 2.0] for a, b in zip(starts, ends) if math.isfinite(xs[a]) and math.isfinite(xs[b])]
    if len(out) > limit:                         # more stripes than a screen can show: neighbours are joined
        gap = sorted(out[k + 1][0] - out[k][1] for k in range(len(out) - 1))[len(out) - limit]
        joined = [out[0]]
        for lo, hi in out[1:]:
            if lo - joined[-1][1] <= gap:
                joined[-1][1] = hi
            else:
                joined.append([lo, hi])
        out = joined
    return out


def describe(selection: dict[str, Any], x_name: str = "X") -> str:
    """The rule in words."""
    parts = []
    ranges = selection.get("ranges") or []
    if len(ranges) == 1:
        parts.append(f"{x_name} from {ranges[0][0]:.6g} to {ranges[0][1]:.6g}")
    elif ranges:
        parts.append(f"{len(ranges)} stretches of {x_name}")
    parts += [f"{c['signal']} {c['op']} {c['value']:.6g}" for c in selection.get("conditions") or []]
    return " and ".join(parts) or "nothing yet: drag over a plot"
