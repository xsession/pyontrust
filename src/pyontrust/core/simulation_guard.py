"""Simulated devices: only when they are asked for by name, never in place of a missing one.

Every tool, API, FlowLab block and profile uses the real driver unless the user names the simulated one, and a missing
device is reported as missing: it is never silently replaced by synthetic data. What a simulated device gave is marked
``simulated`` in the results, in the report and on the pages.

A station that must not take a simulated value at all (production, acceptance tests) sets
``PYONTRUST_ALLOW_SIMULATION=0``: then constructing a simulated device raises :class:`SimulationDisabled` with a
"connect the real device" message, whoever asks for it.
"""
from __future__ import annotations

import os

ENV = "PYONTRUST_ALLOW_SIMULATION"


class SimulationDisabled(RuntimeError):
    """A simulated device was requested on a station that takes real hardware only."""


def allowed() -> bool:
    return os.environ.get(ENV, "1").strip().lower() not in {"0", "false", "no", "off"}


def require(what: str) -> None:
    """Raise unless this station allows simulated devices."""
    if not allowed():
        raise SimulationDisabled(
            f"{what} is a simulated device, and this station works with real hardware only ({ENV}=0). "
            "Connect the real device and select it.")
