"""The visualizers, post-analysis tools and selections of the CSV plotter, on signals whose answers are known."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from pyontrust.csv_plotter import selections as sel
from pyontrust.csv_plotter.analysis_tools import TOOLS, build_analysis_panel_payload, normalize_tool_params, tool_catalogue
from pyontrust.csv_plotter.panel_payloads import PanelFileEntry
from pyontrust.csv_plotter.plotting import render_panel_payload_image

FS = 1000.0


@pytest.fixture(scope="module")
def frame() -> pd.DataFrame:
    t = np.arange(0, 4, 1 / FS)
    rng = np.random.default_rng(1)
    slow = np.sin(2 * np.pi * 3 * t) + 0.3 * np.sin(2 * np.pi * 7 * t)
    return pd.DataFrame({
        "Timestamp": t,
        "tone": np.sin(2 * np.pi * 50 * t) + 0.01 * np.sin(2 * np.pi * 150 * t) + 0.001 * rng.standard_normal(t.size),
        "noise": 0.2 * rng.standard_normal(t.size) + 0.05 * t,
        "square": (np.sin(2 * np.pi * 5 * t) > 0.3).astype(float) * 3.3,
        "step": np.where(t > 1.0, 1 - np.exp(-(t - 1) / 0.05) * np.cos(2 * np.pi * 8 * (t - 1)), 0.0) * 2 + 1,
        "ref": slow,
        "delayed": np.roll(slow, 25),
        "inverted": -slow + 0.02 * rng.standard_normal(t.size),
        "current_mA": np.select([(t % 2) < 1.2, (t % 2) < 1.7], [0.02, 4.0], default=45.0) + 0.05 * rng.standard_normal(t.size),
        "ring": np.exp(-t / 0.8) * np.sin(2 * np.pi * 20 * t),
    })


def run(frame: pd.DataFrame, tool: str, columns: list[str], **params):
    entries = [PanelFileEntry(path="demo.csv", label="Primary", df=frame)]
    return build_analysis_panel_payload(tool, entries, columns, params=normalize_tool_params({tool: params})[tool])


def metric(payload: dict, label: str, unit: str | None = None) -> float:
    return next(float(m["value"]) for m in payload["metrics"] if m["label"].startswith(label) and (unit is None or m["unit"] == unit))


PICKS = {"XY plot": ["ref", "delayed"], "Delay between two signals": ["ref", "delayed"], "Transfer function": ["ref", "delayed"], "Difference of two signals": ["ref", "delayed"],
         "Correlation matrix": ["tone", "noise", "ref"], "Cluster signals": ["ref", "delayed", "inverted", "noise", "square"], "Step response": ["step"],
         "Pulses and edges": ["square"], "Charge and energy": ["current_mA"], "Cluster into states": ["current_mA"]}


@pytest.mark.parametrize("tool", [tool.name for tool in TOOLS])
def test_every_tool_answers_and_draws(frame: pd.DataFrame, tool: str) -> None:
    payload = run(frame, tool, PICKS.get(tool, ["noise", "tone"]))
    assert not payload.get("error"), payload.get("error")
    assert payload["metrics"], "a tool says what it measured"
    assert render_panel_payload_image(payload, width=640, height=360)[:4] == b"\x89PNG"


def test_a_tool_says_what_it_needs_instead_of_failing(frame: pd.DataFrame) -> None:
    assert "2 signals" in run(frame, "XY plot", ["tone"])["error"]
    assert "Pick a signal" in run(frame, "Peaks", [])["error"]
    flat = frame.assign(step=1.0)
    assert "does not step" in run(flat, "Step response", ["step"])["error"]


def test_the_numbers_are_the_known_ones(frame: pd.DataFrame) -> None:
    assert metric(run(frame, "Delay between two signals", ["ref", "delayed"]), "delayed is late by") == pytest.approx(0.025, abs=0.001)
    tone = run(frame, "Harmonics and distortion", ["tone"])
    assert metric(tone, "Tone") == pytest.approx(50.0, abs=0.01)
    assert metric(tone, "THD", "dBc") == pytest.approx(-40.0, abs=0.5)        # a third harmonic of one percent
    pulses = run(frame, "Pulses and edges", ["square"])
    assert metric(pulses, "Frequency") == pytest.approx(5.0, rel=1e-3) and metric(pulses, "Duty") == pytest.approx(40.5, abs=1.0)
    step = run(frame, "Step response", ["step"])
    assert metric(step, "Overshoot") == pytest.approx(30.9, abs=1.0) and metric(step, "From") == pytest.approx(1.0) and metric(step, "To") == pytest.approx(3.0, abs=0.01)
    energy = run(frame, "Charge and energy", ["current_mA"], unit="mA", voltage=3.3)
    assert metric(energy, "Mean current") == pytest.approx(0.6 * 0.02 + 0.25 * 4.0 + 0.15 * 45.0, rel=0.01)
    assert metric(run(frame, "Envelope", ["ring"]), "Decays to 1/e in") == pytest.approx(0.8, rel=0.05)
    assert metric(run(frame, "Trend and drift", ["noise"]), "Slope") == pytest.approx(0.05, abs=0.01)


def test_clustering_finds_the_states_and_the_groups(frame: pd.DataFrame) -> None:
    states = run(frame, "Cluster into states", ["current_mA"], states=3)
    shares = sorted(row[1] for row in states["table"]["rows"])
    assert shares == pytest.approx([15.0, 25.0, 60.0], abs=0.5)
    assert [offer["name"] for offer in states["offers"]] == ["state 1", "state 2", "state 3"]
    groups = run(frame, "Cluster signals", ["ref", "delayed", "inverted", "noise", "square"])
    together = next(row[2] for row in groups["table"]["rows"] if "ref" in row[2].split(", "))
    assert {"ref", "inverted"} <= set(together.split(", ")) and "noise" not in together       # a mirror image is the same shape


def test_the_catalogue_names_every_option(frame: pd.DataFrame) -> None:
    catalogue = tool_catalogue()
    assert len({tool["name"] for tool in catalogue}) == len(catalogue) >= 25
    for tool in catalogue:
        assert tool["group"] and tool["title"] and tool["help"]
        for param in tool["params"]:
            assert param["type"] in ("number", "select", "signal", "bool") and param["label"]
    cleaned = normalize_tool_params({"Filter": {"kind": "no such filter", "cutoff": "abc", "extra": 1}})["Filter"]
    assert cleaned["kind"] == "low-pass" and cleaned["cutoff"] == 10 and "extra" not in cleaned


def test_a_selection_is_a_rule(frame: pd.DataFrame) -> None:
    x = frame["Timestamp"].to_numpy()
    by_time = sel.normalize({"ranges": [[1.0, 2.0], [1.5, 2.5], [3.0, 3.2]]}, 1)
    assert by_time["ranges"] == [[1.0, 2.5], [3.0, 3.2]]                    # overlapping stretches are one
    assert int(sel.mask(by_time, frame, x).sum()) == pytest.approx(1700, abs=4)
    by_value = sel.normalize({"conditions": [{"signal": "current_mA", "op": ">", "value": 20}, {"signal": "nope", "op": "??", "value": 1}]}, 2)
    held = sel.mask(by_value, frame, x)
    assert len(by_value["conditions"]) == 1 and held.mean() == pytest.approx(0.15, abs=0.005)
    assert len(sel.spans(held, x)) == 2 and "current_mA > 20" in sel.describe(by_value)
    assert not sel.mask(sel.normalize({}, 3), frame, x).any()               # no rule selects nothing
    assert sel.subtract_ranges([[0.0, 10.0]], [4.0, 6.0]) == [[0.0, 4.0], [6.0, 10.0]]
    assert sel.intersect_ranges([[0.0, 10.0], [20.0, 30.0]], [5.0, 25.0]) == [[5.0, 10.0], [20.0, 25.0]]


def test_selections_show_in_the_plots_of_values(frame: pd.DataFrame) -> None:
    x = frame["Timestamp"].to_numpy()
    held = sel.mask(sel.normalize({"conditions": [{"signal": "current_mA", "op": ">", "value": 20}]}, 1), frame, x)
    entries = [PanelFileEntry(path="demo.csv", label="Primary", df=frame)]
    marks = [{"name": "active", "color": "#e45756", "mask": held, "spans": sel.spans(held, x)}]
    boxes = build_analysis_panel_payload("Box plot", entries, ["current_mA"], selections=marks)["boxes"]
    assert [box["label"] for box in boxes] == ["current_mA", "current_mA · active"] and boxes[1]["med"] == pytest.approx(45.0, abs=0.1)
    xy = build_analysis_panel_payload("XY plot", entries, ["ref", "delayed"], selections=marks)
    assert xy["xKind"] == "signal" and xy["series"][-1]["hex"] == "#e45756"
    over_time = build_analysis_panel_payload("Peaks", entries, ["ring"], selections=marks)
    assert over_time["xKind"] == "time" and len(over_time["spans"][0]["ranges"]) == 2
