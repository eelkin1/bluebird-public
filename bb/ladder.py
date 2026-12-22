"""The evening ladder's rules, as pure code (level 4.1 segment 3).

Everything here is pure: no I/O except `load_cdf`. Times are aware datetimes; storage is UTC.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from bb import config, grace


def settings() -> dict:
    return config.load("ladder")


def _tz(cfg: dict) -> ZoneInfo:
    return ZoneInfo(cfg["tz"])


def _hm(text: str) -> time:
    h, m = text.split(":")
    return time(int(h), int(m))


def _weeknight(night: date) -> str:
    """Nights beginning Fri or Sat start their shift at 02:30; Sun-Thu at 01:00."""
    return "fri_sat" if night.weekday() in (4, 5) else "sun_thu"


# ---- slots and shift start ----------------------------------------------------------------------

def shift_start(night: date, cfg: dict | None = None, kv: dict | None = None) -> datetime:
    """S for the night that begins on `night`: the next local date at 01:00 or 02:30."""
    cfg = cfg or settings()
    kv = kv or config.load("kville")
    s = _hm(kv["grace"]["shift_start"][_weeknight(night)])
    return datetime.combine(night + timedelta(days=1), s, tzinfo=_tz(cfg))


def slots(night: date, cfg: dict | None = None) -> list[tuple[str, datetime]]:
    """[(slot id, local start)] for the night's ladder, in order. Ids: `ld-<night>-<HHMM>`."""
    cfg = cfg or settings()
    tz = _tz(cfg)
    out = [datetime.combine(night, _hm(t), tzinfo=tz) for t in cfg["refresh_local"]]
    out.append(datetime.combine(night + timedelta(days=1), _hm(cfg["pre_shift_local"][_weeknight(night)]), tzinfo=tz))
    return [(f"ld-{night:%Y%m%d}-{t:%H%M}", t) for t in out]


def night_of(now: datetime, cfg: dict | None = None) -> date:
    """The K-ville night a ladder time belongs to: before noon local, the previous evening's night."""
    cfg = cfg or settings()
    local = now.astimezone(_tz(cfg))
    return local.date() - timedelta(days=1) if local.hour < 12 else local.date()


def is_shift_night(appstate: dict, night: date) -> bool:
    return appstate.get("shifts", {}).get(night.isoformat()) == "night"


def is_rehearsal_night(night: date, cfg: dict | None = None) -> bool:
    """A level 4.2 dry-run evening (config/ladder.yaml `rehearsal`): the ladder runs as on a shift
    night, its pushes labelled. Outside the window, or with no window configured, False."""
    cfg = cfg or settings()
    r = cfg.get("rehearsal") or {}
    if not r.get("from") or not r.get("until"):
        return False
    return date.fromisoformat(str(r["from"])) <= night <= date.fromisoformat(str(r["until"]))


def reading_reminder(night: date, now: datetime, kv: dict | None = None) -> str | None:
    """The app-reading reminder a ladder card shows at `now` (Product Document section 19 "Logging
    protocol": reminders inside the app, never extra pushes): the next prompt (kville.yaml
    readings.prompts_local) whose tolerance window has not closed. None after the last one."""
    kv = kv or config.load("kville")
    rc = kv["readings"]
    if not rc.get("card_reminders", True):
        return None
    tz = _tz(settings())
    tol = timedelta(minutes=int(rc["tolerance_min"]))
    for hm in rc["prompts_local"]:
        t = _hm(hm)
        when = datetime.combine(night + timedelta(days=1 if t.hour < 12 else 0), t, tzinfo=tz)
        if now <= when + tol:
            clock = when.strftime("%-I:%M %p").lower()
            return (f"Reading: at about {clock}, open The Weather Channel app set to Durham (27708) "
                    "and log its temperature in the App reading box.")
    return None


# ---- "if nothing has been announced yet" ---------------------------------------------------------

def load_cdf(cfg: dict | None = None) -> list[tuple[float, float]]:
    cfg = cfg or settings()
    d = json.loads((config.ROOT / cfg["announce_cdf"]).read_text())
    return [(float(h), float(f)) for h, f in d["announcement_cdf"]["table"]]


def hours_after_noon(night: date, now: datetime, cfg: dict | None = None) -> float:
    cfg = cfg or settings()
    noon = datetime.combine(night, time(12, 0), tzinfo=_tz(cfg))
    return (now - noon).total_seconds() / 3600


def shown(p: float, night: date, now: datetime, cdf: list[tuple[float, float]], cfg: dict | None = None) -> float:
    """Tonight's odds as a refresh shows them: conditioned on nothing announced by `now`."""
    return grace.p_not_yet(p, grace.f_announced(hours_after_noon(night, now, cfg), cdf))


# ---- the flip ------------------------------------------------------------------------------------

@dataclass
class Ref:
    """"""
    pct: int
    crossed: dict[int, str] = field(default_factory=dict)    # {30: "up"|"down"}
    p_raw: float | None = None    # the raw (unconditioned) number behind `pct`, if known


def crossings(ref: Ref, new_pct: float, cfg: dict | None = None) -> list[tuple[int, str]]:
    """Lines crossed from ref.pct to new_pct."""
    cfg = cfg or settings()
    h = cfg["flip"]["hysteresis_pts"]
    out = []
    for t in cfg["flip"]["thresholds_pct"]:
        last = ref.crossed.get(t)
        below = (last == "down") if last else ref.pct < t
        if below:
            need = t + (h if last == "down" else 0)
            if new_pct >= need:
                out.append((t, "up"))
        else:
            need = t - (h if last == "up" else 0)
            if new_pct < need:
                out.append((t, "down"))
    return out


@dataclass
class Decision:
    push: bool
    reason: str
    kind: str | None = None                  # flip | soon
    pct: int | None = None                   # the number the push carries (the card's)
    crossed: list[tuple[int, str]] = field(default_factory=list)
    soon_pct: int | None = None
    ref_now: int | None = None               # the reference as compared (conditioned to now)


def decide(*, night: date, now: datetime, p_raw: float | None, ref: Ref, pushes_tonight: int,
           appstate: dict, cdf: list[tuple[float, float]], prev: tuple[datetime, float] | None = None,
           paused: bool = False, cfg: dict | None = None, kv: dict | None = None,
           alert_cfg: dict | None = None) -> Decision:
    """Whether this refresh pushes. `p_raw` is tonight's unconditioned Number A (0-1) from the
    newest guidance; `prev` is the previous refresh's (time, p_raw) for the trend; `ref` is the
    last number pushed (or the outlook card's)."""
    cfg = cfg or settings()
    kv = kv or config.load("kville")
    alert_cfg = alert_cfg or config.load("alerts")
    if not is_shift_night(appstate, night):
        return Decision(False, "not a shift night: the ladder doesn't run")
    if grace_tapped(appstate, night):
        return Decision(False, "grace tapped for tonight: the ladder has stopped")
    if p_raw is None:
        return Decision(False, "no number this refresh (guidance gap); the card says so")
    pct = round(100 * shown(p_raw, night, now, cdf, cfg))
    if now >= shift_start(night, cfg, kv):
        return Decision(False, "quiet hours (the shift has started)", pct=pct)
    if paused or appstate.get("pushes_paused"):
        return Decision(False, "pushes paused", pct=pct)
    if pushes_tonight >= alert_cfg["kville"]["daily_cap"]:
        return Decision(False, f"K-ville cap reached ({pushes_tonight} tonight)", pct=pct)
    if ref.p_raw is not None:
        ref = Ref(round(100 * shown(ref.p_raw, night, now, cdf, cfg)), ref.crossed, ref.p_raw)
    big = abs(pct - ref.pct) >= cfg["flip"]["min_change_pts"]
    crossed = crossings(ref, pct, cfg)
    if crossed and big:
        return Decision(True, "flip", "flip", pct, crossed, ref_now=ref.pct)
    soon = estimate(night, now, p_raw, prev, cdf, cfg)
    if soon is not None:
        sc = crossings(ref, soon, cfg)
        if sc and abs(soon - ref.pct) >= cfg["flip"]["min_change_pts"]:
            return Decision(True, "crossing within the hour", "soon", pct, sc, soon_pct=round(soon), ref_now=ref.pct)
    why = "no line crossed" if not crossed else f"crossed but moved only {abs(pct - ref.pct)} points"
    return Decision(False, why, pct=pct, crossed=crossed, ref_now=ref.pct)


def estimate(night: date, now: datetime, p_raw: float, prev: tuple[datetime, float] | None,
             cdf: list[tuple[float, float]], cfg: dict) -> float | None:
    """Shown odds (percent) `soon_minutes` from now from the GUIDANCE trend only: the change in
    p_raw since the previous refresh carried forward in a straight line (clipped to 0-1), shown
    with F at `now`. The "nothing announced" fall is predictable every evening, so it moves the
    number at each refresh but never makes a "soon" push by itself (JC-100). None without a
    previous refresh."""
    if prev is None or now <= prev[0]:
        return None
    ahead = timedelta(minutes=cfg["flip"]["soon_minutes"])
    rate = (p_raw - prev[1]) / (now - prev[0]).total_seconds()
    p = min(1.0, max(0.0, p_raw + rate * ahead.total_seconds()))
    return 100 * shown(p, night, now, cdf, cfg)


def grace_tapped(appstate: dict, night: date) -> bool:
    """"""
    return night.isoformat() in set(appstate.get("grace_nights", []))


def main(argv: list[str] | None = None) -> int:
    """`python -m bb.ladder next ...`: the ladder's driver (bb/laddernext.py)."""
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "next":
        from bb import laddernext
        return laddernext.main(argv[1:])
    if argv and argv[0] == "rehearse":
        from bb import rehearse_ladder
        return rehearse_ladder.main(argv[1:])
    print("usage: python -m bb.ladder next --run RUN [...]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
