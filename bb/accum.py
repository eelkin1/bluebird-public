"""De-accumulation: turn every source's accumulation windows into amounts per native step.

Sources publish precipitation (and snow and ice) in different shapes:

- running totals from the model start (HRRR `0-1`, `0-2`, `0-3 hour acc`);
- totals that reset every 6 hours (GFS and GEFS `0-3`, `0-6`, then `6-9`, `6-12`);
- separate period amounts, sometimes two lengths for the same hours (NBM `1 hour` and
  `6 hour` windows);
- amounts for the preceding hour (Open-Meteo `precipitation`, already de-accumulated).

`deaccumulate` takes `(start_h, end_h, amount)` windows in hours from the cycle start, in SI
metres, and returns non-overlapping intervals on the source's own steps. It never splits a
window into hours it does not have: a 3-hour amount stays one 3-hour interval (no
interpolation across a model's native time step). Rounding can make a difference slightly
negative; it is set to 0 within `tol`, and a real negative difference is an error.
"""

from __future__ import annotations

from dataclasses import dataclass

TOL_M = 0.0002  # 0.2 mm: GRIB packing rounds accumulations by about 0.1 mm


class AccumError(ValueError):
    pass


@dataclass(frozen=True)
class Interval:
    start_h: float
    end_h: float
    amount_m: float

    @property
    def step_h(self) -> float:
        return self.end_h - self.start_h


def _key(x: float) -> float:
    return round(float(x), 6)


def deaccumulate(windows: list[tuple[float, float, float]], tol: float = TOL_M) -> list[Interval]:
    """Windows -> sorted, non-overlapping intervals on the source's native steps."""
    by_start: dict[float, dict[float, float]] = {}
    for s, e, v in windows:
        s, e = _key(s), _key(e)
        if e <= s:
            raise AccumError(f"window {s}-{e} h has no length")
        if v is None:
            continue
        seen = by_start.setdefault(s, {})
        if e in seen and abs(seen[e] - v) > tol:
            raise AccumError(f"window {s}-{e} h given twice: {seen[e]} and {v}")
        seen[e] = float(v)

    pieces: dict[tuple[float, float], float] = {}
    for s, ends in by_start.items():
        prev_e, prev_v = s, 0.0
        for e in sorted(ends):
            amount = ends[e] - prev_v
            if amount < 0:
                if amount < -tol:
                    raise AccumError(f"total from {s} h falls from {prev_v} at {prev_e} h to {ends[e]} at {e} h")
                amount = 0.0
            _add(pieces, (prev_e, e), amount, tol)
            prev_e, prev_v = e, ends[e]

    return _finest(pieces, tol)


def _add(pieces: dict, span: tuple[float, float], amount: float, tol: float) -> None:
    if span in pieces and abs(pieces[span] - amount) > tol:
        raise AccumError(f"interval {span[0]}-{span[1]} h disagrees: {pieces[span]} and {amount}")
    pieces.setdefault(span, amount)


def _finest(pieces: dict[tuple[float, float], float], tol: float) -> list[Interval]:
    """Keep the finest tiling. A coarse interval exactly covered by finer ones is checked
    against their sum and dropped; any other overlap is an error."""
    spans = sorted(pieces, key=lambda p: (p[1] - p[0], p[0]))
    kept: list[tuple[float, float]] = []
    for s, e in spans:
        inside = sorted(k for k in kept if k[0] >= s and k[1] <= e)
        if not inside:
            if any(k[0] < e and s < k[1] for k in kept):
                raise AccumError(f"interval {s}-{e} h partly overlaps another")
            kept.append((s, e))
            continue
        covered = inside[0][0] == s and inside[-1][1] == e and all(
            a[1] == b[0] for a, b in zip(inside, inside[1:]))
        if not covered:
            raise AccumError(f"interval {s}-{e} h is only partly covered by finer intervals")
        total = sum(pieces[k] for k in inside)
        if abs(total - pieces[(s, e)]) > tol * max(1, len(inside)):
            raise AccumError(f"interval {s}-{e} h is {pieces[(s, e)]} but its parts sum to {total}")
    return [Interval(s, e, max(0.0, pieces[(s, e)])) for s, e in sorted(kept)]


def from_preceding(values: list[tuple[float, float]], step_h: float) -> list[Interval]:
    """Amounts already per step, labelled by the step's end hour (Open-Meteo style)."""
    return [Interval(_key(t - step_h), _key(t), float(v)) for t, v in sorted(values) if v is not None]


def total(intervals: list[Interval], start_h: float, end_h: float) -> float:
    """Sum over [start_h, end_h]. Refuses a window that cuts through an interval, because
    that would need the amount split across a native step."""
    out = 0.0
    for iv in intervals:
        if iv.end_h <= start_h or iv.start_h >= end_h:
            continue
        if iv.start_h < start_h or iv.end_h > end_h:
            raise AccumError(f"window {start_h}-{end_h} h cuts the native interval {iv.start_h}-{iv.end_h} h")
        out += iv.amount_m
    return out
