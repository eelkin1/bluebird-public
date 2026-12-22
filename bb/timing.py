"""An hours move ("the clouds arrive 2 hours later than the models think") moves one feature, not
the whole night. For each member, code finds the argued feature in the member's own native
series and turns "h hours later or earlier" into a temperature change at each native time:

- the feature is a native step t_k where the trend changes: with s_b the slope over the native
  step before t_k and s_a the slope over the step after,
    fall_ends   (clouds arrive, the fall stops):     s_b <= -thr and s_a - s_b >= thr
    rise_starts (the cold layer erodes, warming):    s_a >= thr  and s_a - s_b >= thr
    fall_starts (precipitation onset, evaporation):  s_a <= -thr and s_b - s_a >= thr
  thr is rules.timing_min_slope_change_k_per_s; the first such step near the event window counts;
- moving the feature by h (seconds, positive later) extends or cuts the before-regime, so the
  change at a native time t is  (s_b - s_a) * (min(t, t_k + h) - min(t, t_k)).
  Later clouds: colder after t_k; earlier clouds: warmer. Later erosion: colder. Later onset:
  warmer. The sign each mechanism declares in config (`timing.later`) is checked against this;
- only native values are read and only native times are written: the slopes are differences
  of real native values, never an interpolated crossing (CLAUDE.md);
- a member with no such feature near the window is unchanged (counted, not guessed);
- a period extreme (GEFS 6-hour minimum) moves by the change at its period end.

The caller (bb.assemble) clips each member's event-statistic change to the mechanism's cap.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from bb import events

# Which way "later" moves the temperature, by feature (follows from the formula above).
LATER = {"fall_ends": "colder", "rise_starts": "colder", "fall_starts": "warmer"}


class TimingError(ValueError):
    pass


def check_config(mcfg: dict) -> None:
    """Every mechanism's declared timing must name a known feature and the sign it implies."""
    for code, row in mcfg["mechanisms"].items():
        t = row.get("timing")
        if not t:
            continue
        if t.get("feature") not in LATER:
            raise TimingError(f"{code}: unknown timing feature {t.get('feature')!r}")
        if t.get("later") != LATER[t["feature"]]:
            raise TimingError(f"{code}: {t['feature']} later is {LATER[t['feature']]}, "
                              f"config says {t.get('later')}")
        if "hours_shift" not in row.get("forms", []):
            raise TimingError(f"{code}: has timing but no hours_shift form")


def find_feature(path: events.MemberPath, feature: str, lo: datetime, hi: datetime,
                 thr: float) -> dict | None:
    """The first native step in [lo, hi] showing the feature: {t, s_b, s_a} (K/s), or None."""
    if feature not in LATER:
        raise TimingError(f"unknown timing feature {feature!r}")
    step = timedelta(hours=path.native_step_h)
    dt = step.total_seconds()
    ts = sorted(path.values)
    for t in ts:
        if not (lo <= t <= hi):
            continue
        a, b = t - step, t + step
        if a not in path.values or b not in path.values:
            continue                      # a gap: no slope across it
        s_b = (path.values[t] - path.values[a]) / dt
        s_a = (path.values[b] - path.values[t]) / dt
        ok = {"fall_ends": s_b <= -thr and s_a - s_b >= thr,
              "rise_starts": s_a >= thr and s_a - s_b >= thr,
              "fall_starts": s_a <= -thr and s_b - s_a >= thr}[feature]
        if ok:
            return {"t": t, "s_b": s_b, "s_a": s_a}
    return None


def change_at(t: datetime, feat: dict, h_s: float) -> float:
    """Temperature change (K) at time t when the feature moves by h_s seconds."""
    tk = feat["t"]
    new_end = tk + timedelta(seconds=h_s)
    dur = (min(t, new_end) - min(t, tk)).total_seconds()
    return (feat["s_b"] - feat["s_a"]) * dur


def moved_path(path: events.MemberPath, ev: events.Event, feature: str, h_s: float,
               thr: float) -> tuple[events.MemberPath, dict | None]:
    """The member with its feature moved by h_s; same native times. (path, feature or None)."""
    reach = timedelta(seconds=abs(h_s))
    feat = find_feature(path, feature, ev.start - reach, ev.end + reach, thr)
    if feat is None or h_s == 0:
        return path, feat
    vals = {t: v + change_at(t, feat, h_s) for t, v in path.values.items()}
    pers = [replace(p, value=p.value + change_at(p.end, feat, h_s)) for p in path.periods]
    return replace(path, values=vals, periods=pers), feat


def member_change(path: events.MemberPath, ev: events.Event, feature: str, h_s: float,
                  thr: float) -> float | None:
    """Change in the member's event statistic (K) from the move; None if no native value."""
    base = events.member_value(path, ev)
    if base is None:
        return None
    moved, _ = moved_path(path, ev, feature, h_s, thr)
    after = events.member_value(moved, ev)
    return None if after is None else after - base
