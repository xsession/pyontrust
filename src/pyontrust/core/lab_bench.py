"""Lab bench configuration and hardware inventory.

A lab bench is the persistent description of a physical test setup:
which instruments are connected, how they're wired, and their calibration data.
"""

from __future__ import annotations

import json
import logging
import pathlib
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("pyontrust.lab_bench")


@dataclass
class CalibrationData:
    """Calibration offsets and metadata for an instrument."""

    current_offset_a: float = 0.0
    voltage_offset_v: float = 0.0
    gain_correction: float = 1.0
    last_cal_date: str | None = None
    notes: str = ""

    def corrects(self) -> bool:
        return (self.current_offset_a, self.voltage_offset_v, self.gain_correction) != (0.0, 0.0, 1.0)


@dataclass
class InstrumentConfig:
    """Configuration for a single instrument in the bench."""

    name: str
    type: str
    params: dict[str, Any] = field(default_factory=dict)
    calibration: CalibrationData = field(default_factory=CalibrationData)
    enabled: bool = True

    def get(self, key: str, default: Any = None) -> Any:
        return self.params.get(key, default)


#: The names the actions of a profile look for, for a bench file that lists its instruments without names.
USUAL_NAMES = {
    "simulated": "power_meter", "ad3_dwf": "power_meter", "ad3_cluster": "power_meter", "ppk2": "power_meter",
    "csv_file": "power_meter", "csv_process": "power_meter", "csv_replay": "power_meter", "sk120_psu": "psu", "sk120": "psu",
}


def _named(instruments: Any) -> dict[str, Any]:
    if isinstance(instruments, dict):
        return instruments
    if not isinstance(instruments, list):
        raise ValueError("instruments: expected an object or a list")
    named: dict[str, Any] = {}
    for item in instruments:
        if not isinstance(item, dict) or not item.get("type"):
            raise ValueError(f"instruments: each needs a 'type', not {item!r}")
        base = str(item.get("name") or USUAL_NAMES.get(item["type"], item["type"]))
        name, number = base, 2
        while name in named:
            name, number = f"{base}_{number}", number + 1
        named[name] = {k: v for k, v in item.items() if k != "name"}
    return named


@dataclass
class LabBench:
    """Complete description of a physical test bench.

    Load from JSON, pass to TestSession to instantiate
    all instruments and recorders automatically.
    """

    name: str
    instruments: dict[str, InstrumentConfig] = field(default_factory=dict)
    calibration: dict[str, CalibrationData] = field(default_factory=dict)
    wiring: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    # --------------- serialization ----------------------------------------

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name}
        if self.instruments:
            out["instruments"] = {}
            for k, inst in self.instruments.items():
                d = {"type": inst.type, "enabled": inst.enabled, **inst.params}
                out["instruments"][k] = d
        if self.calibration:
            out["calibration"] = {
                k: {
                    "current_offset_a": c.current_offset_a,
                    "voltage_offset_v": c.voltage_offset_v,
                    "gain_correction": c.gain_correction,
                    "last_cal_date": c.last_cal_date,
                    "notes": c.notes,
                }
                for k, c in self.calibration.items()
            }
        if self.wiring:
            out["wiring"] = self.wiring
        if self.metadata:
            out["metadata"] = self.metadata
        return out

    def save(self, path: str | pathlib.Path) -> None:
        p = pathlib.Path(path)
        p.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        logger.info("Saved bench config to %s", p)

    @classmethod
    def load(cls, path: str | pathlib.Path) -> LabBench:
        """Load a bench configuration from a JSON file."""
        p = pathlib.Path(path)
        raw = json.loads(p.read_text(encoding="utf-8"))
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> LabBench:
        """Build a LabBench from a plain dict (e.g. parsed JSON)."""
        name = str(raw.get("name", "unnamed_bench"))

        # --- instruments ---
        calibration: dict[str, CalibrationData] = {}
        instruments: dict[str, InstrumentConfig] = {}
        for inst_name, inst_cfg in _named(raw.get("instruments") or {}).items():
            if not isinstance(inst_cfg, dict):
                continue
            inst_type = str(inst_cfg.get("type", "unknown"))
            enabled = inst_cfg.get("enabled", True)
            if not isinstance(enabled, bool):
                raise ValueError(f"{inst_name}: enabled is true or false, not {enabled!r}")
            own = inst_cfg.get("calibration") or {}
            params = {**(inst_cfg.get("params") or {}),
                      **{k: v for k, v in inst_cfg.items() if k not in ("type", "enabled", "params", "calibration")}}
            instruments[inst_name] = InstrumentConfig(
                name=inst_name,
                type=inst_type,
                params=params,
                enabled=enabled,
            )
            if own:
                calibration[inst_name] = CalibrationData(
                    current_offset_a=float(own.get("current_offset_a", own.get("offset_a", 0.0))),
                    voltage_offset_v=float(own.get("voltage_offset_v", own.get("offset_v", 0.0))),
                    gain_correction=float(own.get("gain_correction", own.get("gain", 1.0))),
                    last_cal_date=own.get("last_cal_date", own.get("date")),
                    notes=str(own.get("notes", "")),
                )

        # --- calibration ---
        for cal_name, cal_cfg in (raw.get("calibration") or {}).items():
            if not isinstance(cal_cfg, dict):
                continue
            calibration[cal_name] = CalibrationData(
                current_offset_a=float(cal_cfg.get("current_offset_a", 0.0)),
                voltage_offset_v=float(cal_cfg.get("voltage_offset_v", 0.0)),
                gain_correction=float(cal_cfg.get("gain_correction", 1.0)),
                last_cal_date=cal_cfg.get("last_cal_date"),
                notes=str(cal_cfg.get("notes", "")),
            )

        # --- apply calibration to matching instruments ---
        for cal_key, cal in calibration.items():
            if cal_key in instruments:
                instruments[cal_key].calibration = cal

        return cls(
            name=name,
            instruments=instruments,
            calibration=calibration,
            wiring=raw.get("wiring") or {},
            metadata=raw.get("metadata") or {},
        )

    # --------------- helpers ----------------------------------------------

    def get_instrument(self, name: str) -> InstrumentConfig:
        if name not in self.instruments:
            raise KeyError(
                f"Instrument '{name}' not found in bench '{self.name}'. "
                f"Available: {sorted(self.instruments.keys())}"
            )
        return self.instruments[name]

    def enabled_instruments(self) -> dict[str, InstrumentConfig]:
        return {k: v for k, v in self.instruments.items() if v.enabled}

    def list_types(self) -> dict[str, str]:
        """Return {name: type} for all instruments."""
        return {k: v.type for k, v in self.instruments.items()}
