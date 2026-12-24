"""V7 The Storm Table, live: the next storm near a place, the ways it could go, and what each way means there.

    python -m bb.stormtable make --lat 42.36 --lon -71.06 --tz America/New_York --out table.json

1. The American runs find the storm (bb.stormcamps.storms); the European and Canadian runs are then read around it only.
2. All three are grouped into ways with odds (bb.stormcamps.camps).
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

from bb import cards, config, snowfamilies, stormcamps, stormtrack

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


def pull(lat: float, lon: float, now: datetime, get=None, puller=None, log=lambda *_: None, inits: dict | None = None) -> dict | None:
    """Every centre's tracks around the next storm, or None when the American runs show none in reach."""
    c = stormtrack.cfg()
    v, puller = c["live"], puller or stormtrack.pull
    got = puller(lat, lon, now, get=get, fams=(v["first"],), inits=inits, log=log)
    s = coming(got, now)
    if s is None:
        return None
    mid = start(got) + timedelta(hours=s["hour"])
    every = int(c["steps"]["every_h"])
    for fam in (f for f in stormtrack.FAMILIES if f != v["first"]):
        run = (inits or {}).get(fam)
        h, more_h = (mid - (run or now)).total_seconds() / 3600, 0 if run else 24        # an unknown run may be a day old by now
        a, b = math.floor((h - v["around_h"]) / every) * every, math.ceil((h + v["around_h"] + more_h) / every) * every
        more = puller(lat, lon, now, first_h=max(0, a), last_h=b, get=get, fams=(fam,), inits=inits, log=log)
        got["families"] |= more["families"]
        got["gaps"] += more["gaps"]
    return got


def start(pulled: dict) -> datetime:
    """The clock the grouping counts from: the oldest run in hand."""
    return min(cards.parse_utc(v["init_utc"], "init") for v in pulled["families"].values())


def coming(pulled: dict, now: datetime) -> dict | None:
    """The next storm: the soonest whose middle pass isn't behind us and is within reach."""
    if not pulled["families"]:
        return None
    v, since = stormtrack.cfg()["live"], (now - start(pulled)).total_seconds() / 3600
    return next((s for s in stormcamps.storms(pulled) if -v["gone_h"] <= s["hour"] - since <= v["reach_h"]), None)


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


def weather(lat: float, lon: float, a: datetime, b: datetime, now: datetime, runs: dict[str, str], get=None) -> tuple[dict, list[str]]:
    """{"rain"|"snow"|"gust": {(centre, member): SI value}, "six": [the same of "rain" for each six hours of the window]}: each run's
    own water, snow (10:1) and top gust.
    `runs`: {centre: init_utc of its tracks}; a centre whose weather is from another run is left out, and said so."""
    ends = blocks(a, b)
    out, gaps = {"rain": {}, "snow": {}, "gust": {}, "six": [{} for _ in ends]}, []
    for what, var in (("rain", "precipitation"), ("snow", "snowfall")):
        wins = [("s", a, b)] + ([(str(i), e - timedelta(hours=6), e) for i, e in enumerate(ends)] if what == "rain" else [])
        got, g = snowfamilies.windows(lat, lon, wins, {}, now, get, snowfamilies.QUICK_FAMILIES, var=var)
        gaps += g
        for fam, e in (got.get("s") or {}).items():
            if e["init_utc"] != runs.get(fam):
                gaps.append(f"{fam} {what}: the {e['init_utc'][:13]}Z run, not the tracks' own")
                continue
            out[what] |= {(fam, k): v for k, v in e["members"].items()}
            for i in range(len(ends) if what == "rain" else 0):
                out["six"][i] |= {(fam, k): v for k, v in ((got.get(str(i)) or {}).get(fam) or {}).get("members", {}).items()}
    for fam in snowfamilies.GUST_FAMILIES:
        try:
            out["gust"] |= {(fam, k): v for k, v in gusts(fam, lat, lon, a, b, now, runs.get(fam), get).items()}
        except Exception as x:  # noqa: BLE001 - gusts missing never stop the table
            gaps.append(f"{fam} gusts: {type(x).__name__}: {x}"[:140])
    return out, gaps


def gusts(fam: str, lat: float, lon: float, a: datetime, b: datetime, now: datetime, init: str | None, get=None) -> dict[str, float]:
    """{member: its strongest gust (m/s) at the model's own steps in the window}. The free Canadian copy carries none."""
    f, get = snowfamilies.GUST_FAMILIES[fam], get or snowfamilies._get
    run = snowfamilies._meta(f["meta"], get)
    ends = run and cards.utc_text(run) == init and snowfamilies.window_ends(run, a, b, f["native"])
    if not ends:
        return {}
    q = {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "models": f["model"], "hourly": "wind_gusts_10m", "timezone": "UTC",
         "wind_speed_unit": "ms", "past_days": snowfamilies._past_days(ends[0][0] - timedelta(hours=ends[0][1]), now),
         "forecast_days": max(1, min(16, (ends[-1][0].date() - now.date()).days + 1))}
    got = snowfamilies.member_max(json.loads(get(f"{snowfamilies.URL}?{urlencode(q)}").decode()).get("hourly") or {}, ends, "wind_gusts_10m")
    return got if snowfamilies._meta(f["meta"], get) == run else {}


def same(fam: str, m: str) -> tuple[str, str]:
    """A track's member as Open-Meteo numbers it"""
    return fam, "_control" if m in ("gec00", "cf00") else "_member" + m[-2:]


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
def table(pulled: dict, now: datetime, tz: str, wx: dict | None, sea=lambda x, y: False, last: dict | None = None) -> dict | None:
    """The page's document: the ways in words and numbers, and every run's track. `sea(east km, north km)`: is that point at sea?
    `last`: what the record kept of the table before this one."""
    s = coming(pulled, now)
    if s is None:
        return None
    t0, w, c = start(pulled), s["w"], stormtrack.cfg()["camps"]
    clock = lambda text: (cards.parse_utc(text, "time") - t0).total_seconds() / 3600        # noqa: E731
    again = last is not None and abs(clock(last["storm"]["pass_utc"]) - s["hour"]) <= c["same_h"]
    got = stormcamps.camps(s, [[a, clock(b)] for a, b in last.get("groups") or []] if again else None)
    ways, runs = [], []
    for i, q in enumerate(got["camps"]):
        d = {"pct": q["pct"], "runs": len(q["members"]), "away": bool(q.get("away"))}
        if not d["away"]:
            ps = [s["members"][m] for m in q["members"]]
            ww = [w[m] for m in q["members"]]
            x, y = (stormcamps.wmedian([p[k] for p in ps], ww) for k in ("x", "y"))
            d |= {"km": round(q["km"]), "hour": q["hour"], "toward": toward(x, y), "pass_utc": cards.utc_text(t0 + timedelta(hours=q["hour"]))}
            d["sea"] = bool(sea(x, y))
            d["middle"] = list(q["middle"])
        d["name"] = name(d, t0, tz, d.get("sea", False))
        d["short"] = short(d, t0, tz)
        d["here"] = here(q, w, wx) if wx else {}
        d["means"] = means(d["here"])
        ways.append(d)
        for m in q["members"]:
            p = s["members"].get(m)
            runs.append({"way": i, "centre": m[0], "member": m[1], "middle": m == q.get("middle"),
                         "t": [[h, la, lo, round(pa / 100)] for h, la, lo, pa in p["track"]] if p else []})
    _tell_apart(ways)
    return {"kind": "stormtable", "v": 1, "lat": pulled["lat"], "lon": pulled["lon"], "tz": tz, "start_utc": cards.utc_text(t0),
            "storm": {"pass_utc": cards.utc_text(t0 + timedelta(hours=s["hour"])), "share": round(s["share"], 3)},
            "ways": ways, "runs": runs, "gaps": pulled["gaps"],
            "far": got["far"] and {"pct": got["far"]["pct"], "runs": len(got["far"]["members"])}, "matters": matters(w, wx),
            "was": len(last["ways"]) if again and len(last["ways"]) != len(ways) else None,
            "groups": [[round(q["centre"][0] * c["side_scale_km"], 1), cards.utc_text(t0 + timedelta(hours=q["centre"][1] * c["hour_scale"]))] for q in got["camps"] if "centre" in q],
            "model_runs": [{"model": f, "cycle_utc": v["init_utc"]} for f, v in pulled["families"].items()]}


def matters(w: dict, wx: dict | None) -> bool | None:
    """Is it worth a line on Today"""
    c, wx = stormtrack.cfg()["note"], wx or {}
    rain, gust = wx.get("rain") or {}, wx.get("gust") or {}
    got = [(k, rain.get(same(*m), 0) >= c["wet_m"] or gust.get(same(*m), 0) >= c["gust_ms"]) for m, k in w.items() if same(*m) in rain or same(*m) in gust]
    return sum(k for k, y in got if y) >= c["share"] * sum(k for k, _ in got) if got else None


def _tell_apart(ways: list[dict]) -> None:
    """Two ways with one name each get their distance, so no two read the same."""
    names = [q["name"] for q in ways]
    for q in ways:
        if names.count(q["name"]) > 1 and not q["away"]:
            mi = 10 * round(q["km"] / 16.09344)
            q["name"] += f", {mi} miles off"
            q["short"] = f"{mi} mi, {q.get('short', '').split(', ')[-1]}"


def finish(pulled: dict, now: datetime, tz: str, get=None, wx=None, sea=None, last: dict | None = None) -> dict:
    """The table from tracks in hand: the weather at the place, the words and the window. `wx`, `sea`: tests' own."""
    from bb import stormland
    lat, lon = pulled["lat"], pulled["lon"]
    a, b = window(coming(pulled, now), start(pulled))
    got, gaps = (wx or weather)(lat, lon, a, b, now, {f: v["init_utc"] for f, v in pulled["families"].items()}, get)
    pulled["gaps"] += gaps
    if sea is None:
        try:
            sea = stormland.at_sea(lat, lon, get)
        except (OSError, ValueError):
            sea = lambda x, y: False      # noqa: E731 - no map: say which way instead
    return table(pulled, now, tz, got, sea, last) | {"window_utc": [cards.utc_text(a), cards.utc_text(b)], "tested": tested()}


def tested(root: Path | None = None) -> dict | None:
    """What the test on past storms found (bb/stormbt.py), for the page's own words: how often the likeliest ways, the least
    likely and the ones between came true, in whole percents, and what it covered. None when there is no report."""
    from bb import stormbt
    try:
        d = json.loads(((root or config.ROOT) / "reports" / "stormcamps.json").read_text())["all"]
        low, *mid, high = d["bands"]
        n = sum(b["n"] for b in mid)
        pct = lambda b: {"said": round(100 * b["said"]), "happened": round(100 * b["happened"])}     # noqa: E731
        return {"storms": d["storms"], "likely": pct(high), "unlikely": pct(low), "places": list(stormbt.PLACES),
                "middle": {"from": round(100 * low["band"][1]), "to": round(100 * high["band"][0]), "happened": round(100 * sum(b["n"] * b["happened"] for b in mid) / n),
                           "flat": max(b["happened"] for b in mid) - min(b["happened"] for b in mid) < 0.05}}
    except (OSError, ValueError, KeyError, ZeroDivisionError):
        return None


def make(lat: float, lon: float, tz: str, now: datetime, get=None, log=lambda *_: None) -> dict | None:
    pulled = pull(lat, lon, now, get, log=log, inits=newest_runs(get))
    return None if pulled is None else finish(pulled, now, tz, get)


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
    print("no storm in reach" if got is None else "\n".join(f"{q['pct']}% {q['name']}: {q['means']}" for q in got["ways"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
