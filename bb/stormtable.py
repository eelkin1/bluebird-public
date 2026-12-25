"""V7 The Storm Table, live: the coming storms near a place, the ways each could go, and what each way means there.

    python -m bb.stormtable make --lat 42.36 --lon -71.06 --tz America/New_York --out table.json

1. The American runs find the storms (bb.stormcamps.storms); the European and Canadian runs are then read around them only.
2. All three are grouped into ways with odds (bb.stormcamps.camps). A storm farther off than the odds were tested stays one group.
3. Each run's own rain, snow and gusts at the place are summed over one window that covers every way, and each way is described
   by its own runs. A way's words come from its numbers here, so they hold for any place.
The odds are model runs counted. What past storms say about them is in reports/stormcamps.json (ops/prereg/storm-camps.md).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from bb import cards, config, snowfamilies, stormcamps, stormcone, stormtrack

UTC = timezone.utc
IN = 0.0254
MPH = 0.44704
POINTS = ("north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest")


# ----- the storm ----------------------------------------------------------------------------------------------
def newest_runs(get=None) -> dict[str, datetime]:
    """The run of each centre that Open-Meteo now holds: tracks and rain have to come from one run, or a way's rain isn't its own."""
    out = {}
    for fam, f in snowfamilies.QUICK_FAMILIES.items():
        t = snowfamilies._meta(f["meta"], get or snowfamilies._get)
        if t:
            out[fam] = t
    return out


def pull(lat: float, lon: float, now: datetime, get=None, puller=None, log=lambda *_: None, inits: dict | None = None, find=None) -> dict | None:
    """Every centre's tracks around the coming storms, or None when the American runs show none in reach. `find`: which storms count (`ahead`)."""
    c = stormtrack.cfg()
    v, puller = c["live"], puller or stormtrack.pull
    got = puller(lat, lon, now, get=get, fams=(v["first"],), inits=inits, log=log)
    ss = (find or ahead)(got, now)
    if not ss:
        return None
    first, last = (start(got) + timedelta(hours=s["hour"]) for s in (ss[0], ss[-1]))
    every = int(c["steps"]["every_h"])
    for fam in (f for f in stormtrack.FAMILIES if f != v["first"]):
        run = (inits or {}).get(fam)
        h = lambda t: (t - (run or now)).total_seconds() / 3600                          # noqa: B023, E731
        more_h = 0 if run else 24                                                        # an unknown run may be a day old by now
        a, b = math.floor((h(first) - v["around_h"]) / every) * every, math.ceil((h(last) + v["around_h"] + more_h) / every) * every
        more = puller(lat, lon, now, first_h=max(0, a), last_h=b, get=get, fams=(fam,), inits=inits, log=log)
        got["families"] |= more["families"]
        got["gaps"] += more["gaps"]
    return got


def start(pulled: dict) -> datetime:
    """The clock the grouping counts from: the oldest run in hand."""
    return min(cards.parse_utc(v["init_utc"], "init") for v in pulled["families"].values())


def ahead(pulled: dict, now: datetime) -> list[dict]:
    """The coming storms, soonest first: each whose middle pass isn't behind us and is no farther off than `early_h`. A centre whose
    run stops before a storm is well past has no say in it (`fams`: those that do); the storm is then found again without it."""
    if not pulled["families"]:
        return []
    v = stormtrack.cfg()["live"]
    out: list[dict] = []
    for s in _found(pulled):
        mid = s["pass"]
        fams = {f: q for f, q in pulled["families"].items() if _until(q) >= mid + timedelta(hours=v["past_h"])}
        if fams and len(fams) < len(pulled["families"]):
            again = [q for q in _found({**pulled, "families": fams}) if abs((q["pass"] - mid).total_seconds()) <= 3600 * stormtrack.cfg()["camps"]["same_h"]]
            if not again:
                continue
            s = min(again, key=lambda q: abs(q["pass"] - mid))
        off = (s["pass"] - now).total_seconds() / 3600
        if -v["gone_h"] <= off <= v["early_h"] and not any(abs((q["pass"] - s["pass"]).total_seconds()) < 3600 * v["apart_h"] for q in out):
            alone = len(s["fams"]) < 2          # the odds were tested on two centres: one alone is a look, not odds
            out.append(s | {"early": off > v["reach_h"] or alone})
    return out[: int(v["most"])]


def _found(pulled: dict) -> list[dict]:
    t0 = start(pulled)
    return [s | {"pass": t0 + timedelta(hours=s["hour"]), "fams": pulled["families"]} for s in stormcamps.storms(pulled)]


def _until(fam: dict) -> datetime:
    """The last hour a centre's tracks reach."""
    last = max((q[0] for ts in fam["members"].values() for t in ts for q in t), default=0)
    return cards.parse_utc(fam["init_utc"], "init") + timedelta(hours=last)


def coming(pulled: dict, now: datetime) -> dict | None:
    """The next storm, near enough in time for tested odds."""
    return next((s for s in ahead(pulled, now) if not s["early"]), None)


# ----- what it does here ---------------------------------------------------------------------------------------
def window(storm: dict, t0: datetime) -> tuple[datetime, datetime]:
    """One window for every way, so their totals compare: around the earliest and latest tenth of the passes, on 6-hour marks."""
    h, w = zip(*[(p["h"], storm["w"][m]) for m, p in storm["members"].items()])
    pad = stormtrack.cfg()["live"]["weather_h"]
    a, b = t0 + timedelta(hours=quantile(h, w, 0.1) - pad), t0 + timedelta(hours=quantile(h, w, 0.9) + pad)
    a = a.replace(minute=0, second=0, microsecond=0, hour=a.hour // 6 * 6)
    b = b.replace(minute=0, second=0, microsecond=0)
    return a, b + timedelta(hours=-b.hour % 6)


def blocks(a: datetime, b: datetime) -> list[datetime]:
    """The ends of the window's six-hour pieces: the coarsest model's own steps."""
    return [a + timedelta(hours=h) for h in range(6, round((b - a).total_seconds() / 3600) + 1, 6)]


def quantile(v, w, q: float) -> float:
    o = sorted(zip(v, w))
    tot, run = sum(w), 0.0
    for x, k in o:
        run += k
        if run >= q * tot - 1e-12:
            return float(x)
    return float(o[-1][0])


def weather(lat: float, lon: float, a: datetime, b: datetime, now: datetime, runs: dict[str, str], get=None, agrees=None) -> tuple[dict, list[str]]:
    """{"rain"|"snow"|"gust": {(centre, member): SI value}, "six": [the same of "rain" for each six hours of the window],
    "stale": [what was still an older run's]}: each run's own water, snow (10:1) and top gust.
    `runs`: {centre: init_utc of its tracks}; a centre whose weather is from another run is left out, and said so. Open-Meteo's own word for
    the run isn't enough: a few members are compared with the centre's files (bb/stormfresh.py, `agrees` in tests), and an older run's rain
    is replaced by the centre's own."""
    from bb import stormfresh as fresh
    agrees, get_, ends = agrees or fresh.agrees, get or snowfamilies._get, blocks(a, b)
    inits = {f: cards.parse_utc(t, "init") for f, t in runs.items()}
    out, gaps = {"rain": {}, "snow": {}, "gust": {}, "six": [{} for _ in ends], "stale": []}, []
    tag = lambda fam, e: {(fam, k): v for k, v in e["members"].items()}                      # noqa: E731

    def ask(what: str, wins: list, fits) -> dict:
        """{centre: {window: entry}}, asked again while a centre's members aren't its tracks' own."""
        left, good = {f: v for f, v in snowfamilies.QUICK_FAMILIES.items() if f in runs}, {}
        for n in range(fresh.cfg()["asks"]):
            if not left:
                break
            got, g = snowfamilies.windows(lat, lon, wins, {}, now, fresh.ask_again(get_, n), left, var="snowfall" if what == "snow" else "precipitation")
            gaps.extend(g)
            for fam in list(left):
                by = {k: q[fam] for k, q in got.items() if fam in q}
                if "s" not in by:
                    left.pop(fam)
                elif by["s"]["init_utc"] != runs[fam]:
                    gaps.append(f"{fam} {what}: the {by['s']['init_utc'][:13]}Z run, not the tracks' own")
                    left.pop(fam)
                elif (ok := fits(fam, by)) is not False:
                    if ok is None:
                        gaps.append(f"{fam} {what}: not compared with the centre's own files")
                    good[fam] = by
                    left.pop(fam)
        out["stale"] += [f"{fam} {what}" for fam in left]
        return good

    sixes = [(str(i), e - timedelta(hours=6), e) for i, e in enumerate(ends)]
    rain = ask("rain", [("s", a, b)] + sixes, lambda fam, by: agrees(fam, inits[fam], "precip_total", [(x, y, by[k]["members"]) for k, x, y in sixes if k in by], lat, lon, now))
    for fam, by in rain.items():
        out["rain"] |= tag(fam, by["s"])
        for i in range(len(ends)):
            out["six"][i] |= tag(fam, by[str(i)]) if str(i) in by else {}
    for fam in [q.split()[0] for q in out["stale"]]:
        try:
            out["rain"] |= {(fam, k): v for k, v in fresh.own(fam, inits[fam], "precip_total", a, b, lat, lon, now, limit_s=fresh.cfg()["own_s"]).items()}
            gaps.append(f"{fam} rain: Open-Meteo still gave an older run's, so read from the centre's own files")
        except Exception as x:  # noqa: BLE001 - then nothing is said of it
            gaps.append(f"{fam} rain: Open-Meteo still gave an older run's; the centre's own files: {type(x).__name__}: {x}"[:160])
    mine = lambda fam: {k[1]: v for k, v in out["rain"].items() if k[0] == fam}                # noqa: E731
    for fam, by in ask("snow", [("s", a, b)], lambda fam, by: fresh.snow_fits(by["s"]["members"], mine(fam))).items():
        out["snow"] |= tag(fam, by["s"])
    for fam in [f for f in snowfamilies.GUST_FAMILIES if f in runs]:
        try:
            got, six = gusts(fam, lat, lon, a, b, now, runs[fam], get_)
            if got and agrees(fam, inits[fam], "gust_max", six, lat, lon, now) is False:       # not asked again: it is days before these come right
                gaps.append(f"{fam} gusts: Open-Meteo's aren't this run's, so left out")
            else:
                out["gust"] |= {(fam, k): v for k, v in got.items()}
        except Exception as x:  # noqa: BLE001 - gusts missing never stop the table
            gaps.append(f"{fam} gusts: {type(x).__name__}: {x}"[:140])
    return out, gaps + [f"{q}: Open-Meteo still gave an older run's" for q in out["stale"] if q.endswith("snow")]


def gusts(fam: str, lat: float, lon: float, a: datetime, b: datetime, now: datetime, init: str | None, get=None) -> tuple[dict[str, float], list]:
    """({member: its strongest gust (m/s) at the model's own steps in the window}, the same for each six hours as (from, to, members)).
    The free Canadian copy carries none."""
    f, get = snowfamilies.GUST_FAMILIES[fam], get or snowfamilies._get
    run = snowfamilies._meta(f["meta"], get)
    ends = run and cards.utc_text(run) == init and snowfamilies.window_ends(run, a, b, f["native"])
    if not ends:
        return {}, []
    q = {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "models": f["model"], "hourly": "wind_gusts_10m", "timezone": "UTC",
         "wind_speed_unit": "ms", "past_days": snowfamilies._past_days(ends[0][0] - timedelta(hours=ends[0][1]), now),
         "forecast_days": max(1, min(16, (ends[-1][0].date() - now.date()).days + 1))}
    hourly = json.loads(get(f"{snowfamilies.URL}?{urlencode(q)}").decode()).get("hourly") or {}
    if snowfamilies._meta(f["meta"], get) != run:
        return {}, []
    of = lambda es: snowfamilies.member_max(hourly, es, "wind_gusts_10m")                      # noqa: E731
    parts = [(e - timedelta(hours=6), e, snowfamilies.window_ends(run, e - timedelta(hours=6), e, f["native"])) for e in blocks(a, b)]
    return of(ends), [(x, y, of(es)) for x, y, es in parts if es]


def same(fam: str, m: str) -> tuple[str, str]:
    """A track's member as Open-Meteo numbers it."""
    from bb.stormfresh import number
    return fam, number(m)


def here(way: dict, w: dict, wx: dict) -> dict:
    """What a way's own runs do at the place: middle and outer tenths of water, snow and gusts, and the shares that matter."""
    c, out = stormtrack.cfg()["means"], {}
    for what in ("rain", "snow", "gust"):
        got = [(wx[what][k], w[m]) for m in way["members"] if (k := same(*m)) in wx[what]]
        if not got or sum(x[1] for x in got) < 0.5 * way["share"]:
            continue                       # half a way's runs unread: say nothing of it
        v, ww = zip(*got)
        out[what] = {"p10": round(quantile(v, ww, 0.1), 5), "p50": round(quantile(v, ww, 0.5), 5), "p90": round(quantile(v, ww, 0.9), 5)}
        if what != "gust":
            at = c["wet_m"] if what == "rain" else c["snow_m"]
            out[what]["share"] = round(sum(k for x, k in got if x >= at - 1e-9) / sum(ww), 3)
    six = []
    for by in wx.get("six") or []:
        got = [(by[k], w[m]) for m in way["members"] if (k := same(*m)) in by]
        if not got or sum(x[1] for x in got) < 0.5 * way["share"]:
            return out                     # a chart with a hole in it would read as a dry spell
        six.append([round(quantile(*zip(*got), x), 5) for x in (0.1, 0.5, 0.9)])
    if six:
        out["six"] = six                   # metres of water in each six hours: nine in ten runs above, the middle, one in ten above
    return out


# ----- the words -----------------------------------------------------------------------------------------------
def when(t: datetime, tz: str) -> str:
    """'Monday evening' in the place's own time; the small hours belong to the night before."""
    x = t.astimezone(ZoneInfo(tz))
    if x.hour < 5:
        return f"{x - timedelta(hours=6):%A} night"
    return f"{x:%A} " + ("morning" if x.hour < 12 else "afternoon" if x.hour < 17 else "evening" if x.hour < 21 else "night")


def on(t: datetime, tz: str) -> str:
    """'Wednesday, Dec 30' in the place's own time."""
    x = t.astimezone(ZoneInfo(tz))
    return f"{x:%A}, {x:%b} {x.day}"


def toward(x: float, y: float) -> str:
    return POINTS[int(round(math.degrees(math.atan2(x, y)) / 45)) % 8]


def name(way: dict, t0: datetime, tz: str, at_sea: bool) -> str:
    c = stormtrack.cfg()["names"]
    if way.get("away"):
        return "Never comes near"
    k = way["km"]
    where = "Right over you" if k < c["over_km"] else "Close by" if k < c["close_km"] else "Out to sea" if at_sea else f"Well to the {way['toward']}"
    return f"{where}, {when(t0 + timedelta(hours=way['hour']), tz)}"


def short(way: dict, t0: datetime, tz: str) -> str:
    """The same in a few words, for a narrow button."""
    c = stormtrack.cfg()["names"]
    if way.get("away"):
        return "Never near"
    k, day = way["km"], when(t0 + timedelta(hours=way["hour"]), tz).split()
    where = "Over you" if k < c["over_km"] else "Close" if k < c["close_km"] else "Out to sea" if way.get("sea") else f"To the {way['toward']}"
    return f"{where}, {day[0][:3]} {day[1]}"


def inches(m: float) -> str:
    x = m / IN
    if x < 0.4:
        return "About a quarter inch" if x >= 0.18 else "About a tenth of an inch"
    h = round(2 * x) / 2
    n = int(h)
    return "About half an inch" if h == 0.5 else "About 1 inch" if h == 1 else f"About {n} inches" if h == n else f"About {n}½ inches"


def means(q: dict) -> str:
    """One line: the middle run's rain, then the chance of an inch of snow, then gusts worth a mention."""
    c, r = stormtrack.cfg()["means"], q.get("rain")
    if not r:
        return ""
    s, g = q.get("snow") or {}, q.get("gust") or {}
    say = "Little or no rain" if r["p50"] < c["wet_m"] else inches(r["p50"]) + " of rain"
    if s.get("p50", 0) >= c["snow_m"]:
        say = inches(s["p50"]) + " of snow"
    elif s.get("share", 0) >= c["snow_say"]:
        say += f", {5 * round(20 * s['share'])}% chance of an inch of snow"
    if g.get("p50", 0) >= c["gust_ms"]:
        say += f", gusts near {5 * round(g['p50'] / MPH / 5)} mph"
    return say


# ----- the table ------------------------------------------------------------------------------------------------
def table(pulled: dict, now: datetime, tz: str, wx: dict | None, sea=lambda x, y: False, last: dict | None = None, storm: dict | None = None) -> dict | None:
    """The page's document: the ways in words and numbers, and every run's track. `sea(east km, north km)`: is that point at sea?
    `storm`: one of `ahead`'s; the next one when none is given. One too far off for tested odds stays a single group, with no odds.
    `last`: what the record kept of this storm's table before this one."""
    s = storm or coming(pulled, now)
    if s is None:
        return None
    t0, w, c, early = start({"families": s["fams"]}), s["w"], stormtrack.cfg()["camps"], bool(s.get("early"))
    clock = lambda text: (cards.parse_utc(text, "time") - t0).total_seconds() / 3600        # noqa: E731
    again = not early and last is not None and not last.get("early") and abs(clock(last["storm"]["pass_utc"]) - s["hour"]) <= c["same_h"]
    got = stormcamps.camps(s, [[a, clock(b)] for a, b in last.get("groups") or []] if again else None, most=1 if early else None)
    a, b = ((x - t0).total_seconds() / 3600 for x in window(s, t0))
    drawn = lambda ms: stormcone.way(s["members"], w, ms, a, b, pulled["lat"], pulled["lon"])       # noqa: E731
    ways, runs = [], []
    for i, q in enumerate(got["camps"]):
        d = {"pct": q["pct"], "runs": len(q["members"]), "away": bool(q.get("away"))}
        if not d["away"]:
            ps = [s["members"][m] for m in q["members"]]
            ww = [w[m] for m in q["members"]]
            x, y = (stormcamps.wmedian([p[k] for p in ps], ww) for k in ("x", "y"))
            d |= {"km": round(q["km"]), "hour": q["hour"], "toward": toward(x, y), "pass_utc": cards.utc_text(t0 + timedelta(hours=q["hour"]))}
            d["sea"] = bool(sea(x, y))
            mid, d["cone"] = drawn(q["members"])
            d |= {"middle": list(mid), "middle_h": s["members"][mid]["h"]}      # and the hour that run passes: its cone's hours count from there
            d["mb"] = depth(ps, ww)
        d["name"] = f"Around {on(s['pass'], tz)}" if early else name(d, t0, tz, d.get("sea", False))
        d["short"] = short(d, t0, tz)
        d["here"] = here(q, w, wx) if wx else {}
        d["means"] = means(d["here"])
        if len(s["fams"]) > 1:
            d["by"] = {f: _one_centre(f, q, d, s, wx, drawn, (pulled["lat"], pulled["lon"])) for f in s["fams"]}
        ways.append(d)
        for m in q["members"]:
            p = s["members"].get(m)
            runs.append({"way": i, "centre": m[0], "member": m[1], "middle": list(m) == d.get("middle"),
                         "t": [[h, la, lo, round(pa / 100)] for h, la, lo, pa in p["track"]] if p else []})
    _tell_apart(ways)
    return {"kind": "stormtable", "v": 1, "lat": pulled["lat"], "lon": pulled["lon"], "tz": tz, "start_utc": cards.utc_text(t0),
            "storm": {"pass_utc": cards.utc_text(t0 + timedelta(hours=s["hour"])), "share": round(s["share"], 3), "side_km": round(s["side_km"], 1)},
            "ways": ways, "runs": runs, "gaps": pulled["gaps"],
            "far": got["far"] and {"pct": got["far"]["pct"], "runs": len(got["far"]["members"])}, "matters": matters(w, wx), "early": early,
            "was": len(last["ways"]) if again and len(last["ways"]) != len(ways) else None,
            "groups": [[round(q["centre"][0] * c["side_scale_km"], 1), cards.utc_text(t0 + timedelta(hours=q["centre"][1] * c["hour_scale"]))] for q in got["camps"] if "centre" in q],
            "model_runs": [{"model": f, "cycle_utc": v["init_utc"]} for f, v in s["fams"].items()], "models": says(s["fams"], ways, got["far"])}


def _one_centre(fam: str, q: dict, d: dict, s: dict, wx: dict | None, drawn, at: tuple) -> dict:
    """"""
    ms = [m for m in q["members"] if m[0] == fam]
    out: dict = {"runs": len(ms)}
    if d["away"] or not ms:
        return out
    mid, out["cone"] = drawn(ms)
    p = s["members"][tuple(d["middle"])]
    if out["cone"] and d["middle"][0] == fam and stormcone.strays(out["cone"], p["track"], p["h"], *at) <= 0.5:
        mid = d["middle"]                  # the way's own run will do for its centre too: the picture then stays as it is
    out |= {"middle": list(mid), "middle_h": s["members"][tuple(mid)]["h"]}
    if wx and len(ms) >= stormcone.cfg()["least_runs"]:
        out["here"] = here({"members": ms, "share": sum(s["w"][m] for m in ms)}, s["w"], wx)
    return out


def says(fams: dict, ways: list[dict], far: dict | None) -> list[dict]:
    """What each centre says by itself: its runs in all, those in which the storm never comes near, and the way (its index) that most of
    them go, "far" for none, or None when they are split."""
    out = []
    for f, v in sorted(fams.items(), key=lambda q: list(stormtrack.FAMILIES).index(q[0])):
        never = sum(m[0] == f for m in far["members"]) if far else 0
        n = [q["by"][f]["runs"] if "by" in q else q["runs"] for q in ways]
        k = max(range(len(n)), key=lambda i: n[i])
        most = "far" if never > n[k] else k
        out.append({"model": f, "runs": len(v["members"]), "never": never,
                    "most": most if max(never, n[k]) >= stormcone.cfg()["most_of_them"] * len(v["members"]) else None})
    return out


def depth(ps: list[dict], ww: list[float]) -> dict:
    """The middle central pressure of a way's runs, in whole millibars: as the storm passes, and a day before where half of them have it."""
    out = {"pass": round(stormcamps.wmedian([p["pa"] for p in ps], ww) / 100)}
    then = [(q[3], k) for p, k in zip(ps, ww) for q in p["track"] if q[0] == p["h"] - 24]
    if sum(k for _, k in then) >= 0.5 * sum(ww):
        out["day_before"] = round(stormcamps.wmedian(*map(list, zip(*then))) / 100)
    return out


def matters(w: dict, wx: dict | None) -> bool | None:
    """Is it worth a line on Today"""
    c, wx = stormtrack.cfg()["note"], wx or {}
    rain, gust = wx.get("rain") or {}, wx.get("gust") or {}
    got = [(k, rain.get(same(*m), 0) >= c["wet_m"] or gust.get(same(*m), 0) >= c["gust_ms"]) for m, k in w.items() if same(*m) in rain or same(*m) in gust]
    return sum(k for k, y in got if y) >= c["share"] * sum(k for k, _ in got) if got else None


def _tell_apart(ways: list[dict]) -> None:
    """"""
    c = stormtrack.cfg()
    path = lambda q: q["name"].split(", ")[0]                                                # noqa: E731
    brings = lambda q: "" if not (h := q.get("here") or {}).get("rain") else "snow" if (h.get("snow") or {}).get("p50", 0) >= c["means"]["snow_m"] else \
        "rain" if h["rain"]["p50"] >= c["means"]["wet_m"] else "dry"                       # noqa: E731
    near = [q for q in ways if not q["away"]]
    alike = {id(q): [x for x in near if x is not q and path(x) == path(q) and abs(x.get("hour", 0) - q.get("hour", 0)) <= c["names"]["alike_h"]] for q in near}
    said = {id(q): brings(q) for q in near}
    for q in near:
        others, mine, when_ = alike[id(q)], said[id(q)], q.get("short", "").split(", ")[-1]
        if not others:
            continue
        if mine and all(said[id(x)] not in ("", mine) for x in others):
            q["name"] += {"dry": ", mostly dry"}.get(mine, f", with {mine}")
            q["short"] = f"{'Mostly dry' if mine == 'dry' else 'With ' + mine}, {when_}"
        else:
            mi = 10 * round(q["km"] / 16.09344)
            q["name"] += f", {mi} miles off"
            q["short"] = f"{mi} mi, {when_}"


def finish(pulled: dict, now: datetime, tz: str, get=None, wx=None, sea=None, last: dict | None = None, storm: dict | None = None) -> dict:
    """The table from tracks in hand: the weather at the place, the words and the window. `wx`, `sea`: tests' own."""
    from bb import stormland
    lat, lon = pulled["lat"], pulled["lon"]
    storm = storm or coming(pulled, now)
    a, b = window(storm, start({"families": storm["fams"]}))
    got, gaps = (wx or weather)(lat, lon, a, b, now, {f: v["init_utc"] for f, v in storm["fams"].items()}, get)
    if sea is None:
        try:
            sea = stormland.at_sea(lat, lon, get)
        except (OSError, ValueError):
            sea = lambda x, y: False      # noqa: E731 - no map: say which way instead
    out = table(pulled, now, tz, got, sea, last, storm)
    return out | {"gaps": out["gaps"] + gaps, "window_utc": [cards.utc_text(a), cards.utc_text(b)], "tested": tested(), "stale": got.get("stale") or []}


def _alike(bands: list[dict]) -> bool:
    """The test can't tell these bands apart: they came true about equally often, or their 90% ranges overlap."""
    r = [b.get("range") for b in bands]
    return max(b["happened"] for b in bands) - min(b["happened"] for b in bands) < 0.05 or (all(r) and max(x[0] for x in r) <= min(x[1] for x in r))


def tested(root: Path | None = None) -> dict | None:
    """What the test on past storms found (bb/stormbt.py), for the page's own words: how often the likeliest ways, the least
    likely and the ones between came true, in whole percents, and what it covered. None when there is no report."""
    from bb import stormbt
    try:
        got = json.loads(((root or config.ROOT) / "reports" / "stormcamps.json").read_text())
        d, band = got["all"], (got.get("band") or {}).get("all")
        low, *mid, high = d["bands"]
        n = sum(b["n"] for b in mid)
        pct = lambda b: {"said": round(100 * b["said"]), "happened": round(100 * b["happened"])}     # noqa: E731
        return ({"band": {"storms": band["storms"], "stayed": round(100 * band["stayed"]), "inside": round(100 * band["inside"])}} if band else {}) | {"storms": d["storms"], "likely": pct(high), "unlikely": pct(low), "places": list(stormbt.PLACES),
                "middle": {"from": round(100 * low["band"][1]), "to": round(100 * high["band"][0]), "happened": round(100 * sum(b["n"] * b["happened"] for b in mid) / n),
                           "flat": _alike(mid)}}
    except (OSError, ValueError, KeyError, ZeroDivisionError):
        return None


def make(lat: float, lon: float, tz: str, now: datetime, get=None, log=lambda *_: None) -> list[dict]:
    pulled = pull(lat, lon, now, get, log=log, inits=newest_runs(get))
    return [] if pulled is None else [finish(pulled, now, tz, get, storm=s) for s in ahead(pulled, now)]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.stormtable")
    ap.add_argument("cmd", choices=["make"])
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--tz", default="America/New_York")
    ap.add_argument("--now")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    now = cards.parse_utc(a.now, "--now") if a.now else datetime.now(UTC)
    got = make(a.lat, a.lon, a.tz, now, log=lambda *x: print(*x, file=sys.stderr, flush=True))
    Path(a.out).write_text(json.dumps(got, separators=(",", ":")))
    print("\n\n".join("\n".join(f"{q['pct']}% {q['name']}: {q['means']}" for q in t["ways"]) for t in got) or "no storm in reach")
    return 0


if __name__ == "__main__":
    sys.exit(main())
