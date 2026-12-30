"""When a minute alert is worth a buzz. One small memory per place (`State`), one decision per scan.

"Told" means one thing: the push was delivered. `decide` proposes, the caller pushes, and `delivered` marks. Whatever was
held or failed stays owed, so the next scan looks again and sends it if it is still true.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass, field
from zoneinfo import ZoneInfo

from bb.minute import words

UTC = dt.timezone.utc


@dataclass
class Look:
    """Everything one scan says about the spot. Odds are the calibrated ones."""
    at: dt.datetime
    seen: bool = True                       # radar covers the spot and the picture is fresh
    dry: bool = True                        # no wet scan in the last dry_min
    wet: bool = False
    kind: str = "rain"                      # what falls now, or what would fall at the start
    radar_kind: str = "rain"                # the radar's own flag: snow or rain. `kind` differs when the model names ice
    p_start: dict[int, float] = field(default_factory=dict)      # {30, 60, 120: chance}
    start: tuple[float, float, float] | None = None              # minutes from now: 10%, middle, 90%
    rates: tuple[float, float] | None = None                     # mm/h at the start, and the highest within the hour after
    peak_min: float | None = None                                # when that highest first comes
    p_stop: dict[int, float] = field(default_factory=dict)
    stop: tuple[float, float, float] | None = None
    dry_after_min: float | None = None                           # after the end, dry this long at least in most members
    strike: dict | None = None                                   # bb.minute.lightning.nearest, with "at"
    strike_chance: float | None = None
    warnings: list[dict] = field(default_factory=list)           # {id, event, until}


@dataclass
class State:
    spell_told: float | None = None         # when this spell's start was told (epoch seconds)
    spell_kind: str | None = None
    wet_since: float | None = None
    last_wet: float | None = None
    stop_told: bool = False
    kinds_told: list[str] = field(default_factory=list)
    kind_now: str | None = None             # what falls, and since when it has been that
    kind_since: float | None = None
    storm_told: float | None = None
    storm_since: float | None = None        # the first strike after a quiet hour
    last_strike: float | None = None
    warned: list[str] = field(default_factory=list)
    sent: list[dict] = field(default_factory=list)               # {at, what} of the last two days, delivered only
    looked: dict[str, float] = field(default_factory=dict)       # sky events told (bb/minute/lookup.py): id -> when
    noted: dict[str, float] = field(default_factory=dict)        # held or failed alerts already in the log, so each is logged once

    def dump(self) -> dict:
        return asdict(self)


def quiet(now: dt.datetime, tz: str, hours: dict) -> bool:
    t = now.astimezone(ZoneInfo(tz)).strftime("%H:%M")
    a, b = hours["start"], hours["end"]
    return a <= t < b if a <= b else t >= a or t < b


def sent_today(st: State, now: dt.datetime, tz: str) -> int:
    d = now.astimezone(ZoneInfo(tz)).date()
    return sum(1 for s in st.sent if dt.datetime.fromtimestamp(s["at"], ZoneInfo(tz)).date() == d)


def candidates(st: State, k: Look, place: str, tz: str, c: dict) -> list[dict]:
    """"""
    a, now, out = c["alerts"], k.at.timestamp(), []

    def mins(m: float) -> dt.datetime:
        return k.at + dt.timedelta(minutes=m)
    for w in k.warnings:
        if w["event"] in a["warnings"] and w["id"] not in st.warned:
            out.append({"what": "warning", "event": w["event"], "id": w["id"],
                        "text": words.warning(w["event"], place, tz, w["until"])})
    lc = c["lightning"]
    if k.strike and k.strike["km"] <= lc["watch_km"]:
        if st.storm_since is None or (st.last_strike or 0) < now - 60 * lc["quiet_min"]:
            st.storm_since = now
        st.last_strike = now
        if st.storm_told is None or st.storm_told < st.storm_since:
            if k.strike["km"] <= lc["close_km"] or (k.strike_chance or 0) >= lc["chance"]:
                out.append({"what": "lightning", "text": words.lightning(place, tz, k.strike["km"], k.strike["toward"],
                                                                         k.strike["at"], k.strike_chance)})
    if not k.seen:
        return out
    if k.wet:
        if st.wet_since is None or (st.last_wet or 0) < now - 60 * a["again_after_dry_min"]:
            st.wet_since, st.stop_told = now, False
        st.last_wet = now
        if k.kind != st.kind_now:
            st.kind_now, st.kind_since = k.kind, now
    dry_for = (now - st.last_wet) / 60 if st.last_wet else 1e9
    if st.spell_told is not None:
        came = st.last_wet is not None and st.last_wet > st.spell_told
        if (came and dry_for >= a["again_after_dry_min"]) or (not came and now - st.spell_told > 60 * a["give_up_min"]):
            st.spell_told = st.spell_kind = None
            st.kinds_told = []
    s = a["start"]
    if (k.dry and st.spell_told is None and k.start and k.rates and dry_for >= a["again_after_dry_min"]
            and k.p_start.get(60, 0) >= s["min_p60"] and k.start[1] <= s["max_mid_min"]
            and k.rates[1] >= s["min_mid_rate_mm_h"]):
        first, top = (words.level(r, k.kind, a["level_mm_h"]) for r in k.rates)
        later = (top, mins(k.peak_min)) if top != first and k.rates[1] > k.rates[0] and k.peak_min is not None else None
        out.append({"what": "start", "kind": k.kind, "text": words.start(
            k.kind, place, tz, k.at, mins(k.start[0]), mins(k.start[2]), k.p_start[60], first,
            later, a["round_min"], k.kind != k.radar_kind), "trial": k.radar_kind in a["trial_starts"]})
    if (k.wet and st.spell_told is not None and k.kind not in st.kinds_told
            and st.kind_since is not None and now - st.kind_since >= 60 * a["turning_hold_min"]):
        out.append({"what": "turning", "kind": k.kind, "text": words.turning(k.kind, place, tz, k.at, k.kind != k.radar_kind)})
    e = a["stop"]
    if (k.wet and k.stop and not st.stop_told and st.wet_since is not None and now - st.wet_since >= 60 * e["wet_min"]
            and k.p_stop.get(30, 0) >= e["min_p30"] and (st.spell_told is not None or not e["only_if_told"])):
        dry = mins(k.stop[1] + k.dry_after_min) if k.dry_after_min and k.dry_after_min >= 60 else None
        out.append({"what": "stop", "text": words.stop(k.kind, place, tz, k.at, mins(k.stop[0]), mins(k.stop[2]), k.p_stop[30], dry,
                                                       a["round_min"])})
    return out


def storm(g: dict) -> bool:
    """"""
    return g["what"] in ("warning", "lightning") or g.get("kind") in ("snow", "sleet", "freezing rain")


def decide(st: State, k: Look, where: dict, c: dict) -> list[dict]:
    """"""
    return gate(st, candidates(st, k, where["place"], where["tz"], c), k.at, where, c)


def gate(st: State, got: list[dict], at: dt.datetime, where: dict, c: dict) -> list[dict]:
    """where: {place, tz, daily_limit, others_today, quiet: {start, end}, paused}. Returns the candidates, each with
    `send` and, when held, `why`. Nothing here counts as told: call `delivered` for each one that reached the phone."""
    now, tz, a = at.timestamp(), where["tz"], c["alerts"]
    st.sent = [s for s in st.sent if s["at"] > now - 2 * 86400]
    st.noted = {n: t for n, t in st.noted.items() if t > now - 86400}
    night, used = quiet(at, tz, where["quiet"]), sent_today(st, at, tz) + where.get("others_today", 0)
    for g in got:
        if where.get("paused"):
            why = "paused"
        elif g.get("trial"):
            why = "snow starts are only logged for now"
        elif night and g.get("event") not in a["night_ok"]:
            why = "quiet hours"
        elif g["what"] != "warning" and used >= where["daily_limit"] - (0 if storm(g) else where.get("reserve", 0)):
            why = "the day's limit"
        else:
            why, used = None, used + 1
        g["send"], g["why"] = why is None, why
    return got


def delivered(st: State, g: dict, at: dt.datetime) -> None:
    """The push for `g` was accepted: now, and only now, it is told and counts in the day."""
    now, w = at.timestamp(), g["what"]
    if w == "warning":
        st.warned = (st.warned + [g["id"]])[-50:]
    elif w == "lightning":
        st.storm_told = now
    elif w == "start":
        st.spell_told, st.spell_kind, st.kinds_told, st.stop_told = now, g["kind"], [g["kind"]], False
    elif w == "turning":
        st.spell_kind = g["kind"]
        st.kinds_told = st.kinds_told + [g["kind"]]
    elif w == "stop":
        st.stop_told = True
    elif w == "lookup":
        st.looked = {i: t for i, t in st.looked.items() if t > now - 300 * 86400} | {g["id"]: now}
    st.sent.append({"at": now, "what": w})


def worth_logging(st: State, g: dict, at: dt.datetime, c: dict, state: str) -> bool:
    """A held or failed alert comes back every scan while it is true; it is logged once per warning, else once a spell."""
    key = f"{g['what']}:{g.get('id') or g.get('kind') or ''}:{state}"
    gap = 86400 if g["what"] in ("warning", "lookup") else 60 * c["alerts"]["again_after_dry_min"]
    new = at.timestamp() - st.noted.get(key, -1e12) >= gap
    st.noted[key] = st.noted[key] if not new and g["what"] == "warning" else at.timestamp()
    return new
