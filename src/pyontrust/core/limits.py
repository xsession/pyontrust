"""Pass/fail criteria and test verdicts.

A TestSpec defines measurable expectations for a test run.
After capture, the evaluate() function compares actual measurements
against the spec and returns a TestVerdict.
"""

from __future__ import annotations

import enum
import logging
import math
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger("pyontrust.limits")


class Verdict(enum.Enum):
    """Outcome of a limit check."""

    PASS = "PASS"
    FAIL = "FAIL"
    WARN = "WARN"
    SKIP = "SKIP"
    ERROR = "ERROR"


@dataclass(frozen=True)
class Limit:
    """A single numeric boundary."""

    min: float | None = None
    max: float | None = None
    warn_min: float | None = None
    warn_max: float | None = None
    unit: str = ""

    def check(self, value: float) -> Verdict:
        if not math.isfinite(value):
            return Verdict.ERROR                               # not measured is not passed
        if self.min is not None and value < self.min:
            return Verdict.FAIL
        if self.max is not None and value > self.max:
            return Verdict.FAIL
        if self.warn_min is not None and value < self.warn_min:
            return Verdict.WARN
        if self.warn_max is not None and value > self.warn_max:
            return Verdict.WARN
        return Verdict.PASS

    def describe(self) -> str:
        parts: list[str] = []
        if self.min is not None:
            parts.append(f"min={self.min}")
        if self.max is not None:
            parts.append(f"max={self.max}")
        if self.unit:
            parts.append(f"[{self.unit}]")
        return " ".join(parts)


@dataclass(frozen=True)
class LimitResult:
    """Result of checking one metric against one limit."""

    metric: str
    value: float
    limit: Limit
    verdict: Verdict
    step_name: str | None = None

    def __str__(self) -> str:
        tag = "✓" if self.verdict == Verdict.PASS else "✗" if self.verdict == Verdict.FAIL else "⚠"
        prefix = f"[{self.step_name}] " if self.step_name else ""
        return f"  {tag} {prefix}{self.metric} = {self.value:.6g}  ({self.limit.describe()})  → {self.verdict.value}"


@dataclass
class StepLimits:
    """Limits for a single test step."""

    limits: dict[str, Limit] = field(default_factory=dict)

    def check(self, step_name: str, measurements: dict[str, float]) -> list[LimitResult]:
        results: list[LimitResult] = []
        for metric, limit in self.limits.items():
            if metric not in measurements:
                results.append(
                    LimitResult(
                        metric=metric,
                        value=float("nan"),
                        limit=limit,
                        verdict=Verdict.ERROR,
                        step_name=step_name,
                    )
                )
                continue
            val = measurements[metric]
            verdict = limit.check(val)
            results.append(
                LimitResult(
                    metric=metric,
                    value=val,
                    limit=limit,
                    verdict=verdict,
                    step_name=step_name,
                )
            )
        return results


@dataclass
class TestSpec:
    """Complete pass/fail specification for a test."""

    step_limits: dict[str, StepLimits] = field(default_factory=dict)
    overall_limits: StepLimits = field(default_factory=StepLimits)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TestSpec:
        step_limits: dict[str, StepLimits] = {}
        for step_name, step_cfg in (raw.get("steps") or {}).items():
            step_limits[step_name] = StepLimits(limits=_parse_limits(step_cfg, f"step {step_name!r}"))

        overall = StepLimits(limits=_parse_limits(raw.get("overall") or {}, "overall"))
        if not overall.limits and not any(s.limits for s in step_limits.values()):
            raise ValueError("these limits name nothing to check: they need 'steps' or 'overall'")

        return cls(step_limits=step_limits, overall_limits=overall)


@dataclass
class TestVerdict:
    """Aggregated verdict for an entire test run."""

    overall: Verdict
    results: list[LimitResult] = field(default_factory=list)
    summary: str = ""

    @property
    def passed(self) -> bool:
        return self.overall == Verdict.PASS

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.overall.value,
            "passed": self.passed,
            "results": [
                {
                    "step": r.step_name,
                    "metric": r.metric,
                    "value": r.value,
                    "verdict": r.verdict.value,
                    "limit": r.limit.describe(),
                }
                for r in self.results
            ],
            "summary": self.summary,
        }


def evaluate(
    spec: TestSpec,
    overall_summary: dict[str, float],
    step_summaries: dict[str, dict[str, float]] | None = None,
) -> TestVerdict:
    """Evaluate measurements against a TestSpec. A limit whose value was not measured is an ERROR."""
    all_results: list[LimitResult] = []

    # Per-step limits
    for step_name, step_lim in spec.step_limits.items():
        step_data = (step_summaries or {}).get(step_name, {})
        all_results.extend(step_lim.check(step_name, step_data))

    # Overall limits
    all_results.extend(spec.overall_limits.check("overall", overall_summary))

    # Aggregate
    verdicts = [r.verdict for r in all_results]
    if Verdict.FAIL in verdicts:
        overall = Verdict.FAIL
    elif Verdict.ERROR in verdicts:
        overall = Verdict.ERROR
    elif Verdict.WARN in verdicts:
        overall = Verdict.WARN
    elif not verdicts:
        overall = Verdict.SKIP
    else:
        overall = Verdict.PASS

    lines = [str(r) for r in all_results]
    summary_text = f"Test verdict: {overall.value}\n" + "\n".join(lines)
    logger.info(summary_text)

    return TestVerdict(overall=overall, results=all_results, summary=summary_text)


_BOUNDS = ("min", "max", "warn_min", "warn_max")
_OPERATORS = {"<=": "max", "<": "max", ">=": "min", ">": "min"}


def _parse_limits(raw: Any, where: str) -> dict[str, Limit]:
    """``{metric: {"max": 1e-6}}``, or the list form ``{"limits": [{"metric": …, "op": "<=", "value": …}]}``."""
    if isinstance(raw, dict) and isinstance(raw.get("limits"), list):
        raw = raw["limits"]
    if isinstance(raw, dict):
        return {metric: _parse_limit(bound, f"{where}, {metric}") for metric, bound in raw.items()}
    found: dict[str, dict[str, Any]] = {}
    for item in raw if isinstance(raw, list) else [raw]:
        if not isinstance(item, dict) or "metric" not in item or item.get("op") not in _OPERATORS or "value" not in item:
            raise ValueError(f"{where}: a limit needs 'metric', 'op' ({', '.join(_OPERATORS)}) and 'value', not {item!r}")
        found.setdefault(str(item["metric"]), {})[_OPERATORS[item["op"]]] = item["value"]
    return {metric: _parse_limit(bound, f"{where}, {metric}") for metric, bound in found.items()}


def _parse_limit(raw: Any, where: str = "limit") -> Limit:
    """A limit that cannot fail is a mistake in the file: say so instead of passing everything."""
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: expected bounds such as {{'max': 1e-6}}, not {raw!r}")
    unknown = set(raw) - {*_BOUNDS, "unit", "description"}
    if unknown:
        raise ValueError(f"{where}: unknown {', '.join(sorted(unknown))}; use {', '.join(_BOUNDS)}")
    bounds = {name: float(raw[name]) for name in _BOUNDS if raw.get(name) is not None}
    if not bounds or not all(math.isfinite(v) for v in bounds.values()):
        raise ValueError(f"{where}: needs at least one of {', '.join(_BOUNDS)}, each a number")
    return Limit(**bounds, unit=str(raw.get("unit", "")))
