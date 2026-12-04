"""Deterministic SPC rules. No LLM ever decides whether something is out of control.

Rules run on subgroup means against fixed control limits:

- OOS: a subgroup mean or any single reading is outside the spec limits (USL / LSL)
- R1: one point beyond 3 sigma
- R2: 2 of 3 consecutive points beyond 2 sigma on the same side
- R3: 4 of 5 consecutive points beyond 1 sigma on the same side
- R4: 8 consecutive points on the same side of the center line
- TREND: 6 consecutive points steadily increasing or decreasing

R1 to R4 are the Western Electric rules; TREND is Nelson rule 3.
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import mean, pstdev

D2_BY_N = {2: 1.128, 3: 1.693, 4: 2.059, 5: 2.326, 6: 2.534}

# Severity floor per rule. The LLM may raise severity during triage but never lower it below this.
SEVERITY_FLOOR = {"OOS": "P1", "R1": "P2", "R2": "P3", "R3": "P3", "R4": "P3", "TREND": "P3"}
SEVERITY_ORDER = {"P1": 1, "P2": 2, "P3": 3}


@dataclass(frozen=True)
class Limits:
    center: float
    ucl: float
    lcl: float
    usl: float
    lsl: float

    @property
    def sigma(self) -> float:
        return (self.ucl - self.center) / 3


@dataclass(frozen=True)
class Point:
    lot_id: str
    mean: float
    min: float
    max: float


@dataclass(frozen=True)
class Violation:
    rule: str
    index: int  # index of the point that completed the pattern
    lot_id: str
    detail: str


def control_limits(subgroup_means: list[float], usl: float, lsl: float) -> Limits:
    center = mean(subgroup_means)
    sigma = pstdev(subgroup_means)
    return Limits(center=center, ucl=center + 3 * sigma, lcl=center - 3 * sigma, usl=usl, lsl=lsl)


def _side(value: float, lim: Limits) -> int:
    return 1 if value > lim.center else -1 if value < lim.center else 0


def evaluate(points: list[Point], lim: Limits) -> list[Violation]:
    """Return every rule violation, reported at the point that completed the pattern."""
    out: list[Violation] = []
    s = lim.sigma
    means = [p.mean for p in points]
    for i, p in enumerate(points):
        if p.mean > lim.usl or p.mean < lim.lsl or p.max > lim.usl or p.min < lim.lsl:
            out.append(Violation("OOS", i, p.lot_id, f"range {p.min:.3f}..{p.max:.3f}, spec {lim.lsl:g}..{lim.usl:g}"))
        if abs(p.mean - lim.center) > 3 * s:
            out.append(Violation("R1", i, p.lot_id, f"mean {p.mean:.3f} beyond 3 sigma ({lim.lcl:.3f}..{lim.ucl:.3f})"))
        if i >= 2 and _k_of_n_beyond(means[i - 2 : i + 1], lim, 2 * s, 2):
            out.append(Violation("R2", i, p.lot_id, "2 of 3 points beyond 2 sigma on one side"))
        if i >= 4 and _k_of_n_beyond(means[i - 4 : i + 1], lim, s, 4):
            out.append(Violation("R3", i, p.lot_id, "4 of 5 points beyond 1 sigma on one side"))
        if i >= 7:
            sides = {_side(m, lim) for m in means[i - 7 : i + 1]}
            if len(sides) == 1 and 0 not in sides:
                out.append(Violation("R4", i, p.lot_id, "8 points in a row on one side of the center line"))
        if i >= 5:
            w = means[i - 5 : i + 1]
            diffs = [b - a for a, b in zip(w, w[1:])]
            if all(d > 0 for d in diffs) or all(d < 0 for d in diffs):
                out.append(Violation("TREND", i, p.lot_id, "6 points steadily " + ("increasing" if diffs[0] > 0 else "decreasing")))
    return out


def _k_of_n_beyond(window: list[float], lim: Limits, dist: float, k: int) -> bool:
    above = sum(1 for m in window if m - lim.center > dist)
    below = sum(1 for m in window if lim.center - m > dist)
    # the last point must be one of them, otherwise the pattern was already reported earlier
    last = window[-1] - lim.center
    return (above >= k and last > dist) or (below >= k and -last > dist)


def cpk(points_readings: list[list[float]], usl: float, lsl: float) -> float | None:
    """Cpk from within-subgroup variation (R-bar / d2)."""
    if not points_readings:
        return None
    n = len(points_readings[0])
    d2 = D2_BY_N.get(n)
    if d2 is None:
        return None
    r_bar = mean(max(r) - min(r) for r in points_readings)
    if r_bar == 0:
        return None
    sigma = r_bar / d2
    x_bar = mean(mean(r) for r in points_readings)
    return min(usl - x_bar, x_bar - lsl) / (3 * sigma)


def severity_floor(rules: list[str]) -> str:
    return min((SEVERITY_FLOOR.get(r, "P3") for r in rules), key=SEVERITY_ORDER.__getitem__, default="P3")


def max_severity(a: str, b: str) -> str:
    """Return the more severe of two levels (P1 is the most severe)."""
    return a if SEVERITY_ORDER[a] <= SEVERITY_ORDER[b] else b
