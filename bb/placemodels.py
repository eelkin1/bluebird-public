"""    python -m bb.placemodels daily --run RUN     (yesterday everywhere, and the history of a new place; the watchdog runs it)
    python -m bb.placemodels show                (the table, as JSON)
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import statistics
import sys
import time
import urllib.parse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, standings, whereabouts

UTC = timezone.utc
FALLING = ("RA", "DZ", "SN", "SG", "PL", "GR", "GS", "UP")
OBS = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?"
INFO = "https://aviationweather.gov/api/data/stationinfo?"


def cfg() -> dict:
    return config.load("placemodels")


def _iso(d: date) -> str:
    return d.isoformat()


def _days(a: date, b: date) -> list[date]:
    return [a + timedelta(days=i) for i in range((b - a).days + 1)]


def was(day: date, root: Path) -> dict | None:
    """"""
    t = datetime(day.year, day.month, day.day, 17, tzinfo=UTC)
    t = datetime(day.year, day.month, day.day, 13, tzinfo=ZoneInfo(whereabouts.at(t, root=root, past=True)["tz"]))
    here = whereabouts.at(t, root=root, past=True)
    pt = whereabouts._point(here, whereabouts.home_base(t), root)
    return None if pt is None else {"place": (here.get("town") or {}).get("name") or here["place"], "lat": round(pt[0], 3), "lon": round(pt[1], 3), "tz": here["tz"]}


def _abroad(lat: float, lon: float, get) -> list[dict]:
    from bb import anyplace
    q = urllib.parse.urlencode({"bbox": f"{lat - 0.7:.2f},{lon - 1.2:.2f},{lat + 0.7:.2f},{lon + 1.2:.2f}", "format": "json"}, safe=",")
    rows = [r for r in json.loads(get(INFO + q) or b"[]") if r.get("icaoId") and {"METAR", "TAF"} <= set(r.get("siteType") or [])]
    return sorted(({"id": r["icaoId"], "lat": float(r["lat"]), "lon": float(r["lon"]), "km": anyplace.km(lat, lon, float(r["lat"]), float(r["lon"]))} for r in rows), key=lambda r: r["km"])


def station(pt: dict, get) -> dict | None:
    """{id, lat, lon, tz}: the airport this point is measured at. A home base's own airport also serves the towns around it."""
    from bb import anyplace
    c, reg = cfg(), config.load("places")["places"]
    for row in config.load("whereabouts")["home_bases"]:
        home = whereabouts.town(row)
        if row.get("stations") and home and anyplace.km(pt["lat"], pt["lon"], home["lat"], home["lon"]) <= c["same_town_km"]:
            s = reg[row["stations"][0]]
            return {"id": row["stations"][0].upper(), "lat": float(s["lat"]), "lon": float(s["lon"]), "tz": row["tz"]}
    if pt["tz"].startswith("America/"):
        near = anyplace.nearest_asos(pt["lat"], pt["lon"])
    else:
        near = next(iter(_abroad(pt["lat"], pt["lon"], get)), None)
    return None if not near or near["km"] > c["station_km"] else {"id": near["id"], "lat": round(near["lat"], 4), "lon": round(near["lon"], 4), "tz": pt["tz"]}


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.is_file() else []


def where(root: Path) -> dict[str, dict]:
    """{day: {place, lat, lon, station}} for every day written down."""
    return {r["day"]: r for r in _lines(root / cfg()["dir"] / "where.jsonl")}


def places(root: Path) -> dict[str, dict]:
    """{station id"""
    return {r["id"]: r for r in _lines(root / cfg()["dir"] / "places.jsonl")}


def _append(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.writelines(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows)
    return path


def keep_where(root: Path, now: datetime, get) -> list[Path]:
    """"""
    c, d = cfg(), root / cfg()["dir"]
    known, spots, new, out = where(root), places(root), [], []
    by_point = {(p["lat"], p["lon"]): i for i, s in spots.items() for p in s["points"]}
    found: dict[str, dict] = {}

    def place(pt: dict) -> str | None:
        k = (pt["lat"], pt["lon"])
        if k not in by_point:
            s = station(pt, get)
            if s is None:
                return None
            by_point[k] = s["id"]
            old = found.get(s["id"]) or spots.get(s["id"]) or {**s, "name": pt["place"].split(",")[0], "points": []}
            found[s["id"]] = {**old, "points": old["points"] + [{"lat": pt["lat"], "lon": pt["lon"]}]}
        return by_point[k]
    first = datetime.fromisoformat(str(config.load("whereabouts")["home_bases"][0]["from"])[:10]).date()
    today = now.astimezone(ZoneInfo(whereabouts.tz(now, root=root))).date()
    for day in _days(first, today - timedelta(days=1)):
        if _iso(day) not in known and (pt := was(day, root)):
            new.append({"day": _iso(day), **pt, "station": place(pt)})
    ahead = [t for r, t in whereabouts.switches() if t > now]
    for t in ahead + [now + timedelta(days=i) for i in range(c["ahead_days"] + 1)]:
        day = (t + timedelta(days=1)).date() if t in ahead else t.date()
        if pt := was(day, root):
            place(pt)
    if new:
        out.append(_append(d / "where.jsonl", new))
    if found:
        out.append(_append(d / "places.jsonl", list(found.values())))
    return out


# ----- a day's forecasts and what happened ---------------------------------------------------------
def marks(day: date, tz: str) -> list[datetime]:
    """The day's four six-hourly marks in UTC, from the one nearest its local midnight."""
    m = datetime(day.year, day.month, day.day, tzinfo=ZoneInfo(tz)).astimezone(UTC)
    start = datetime(m.year, m.month, m.day, tzinfo=UTC) + timedelta(hours=6 * round((m.hour + m.minute / 60) / 6 + 1e-9))
    return [start + timedelta(hours=6 * i) for i in range(cfg()["marks"])]


def series(raw: dict) -> dict[str, dict[datetime, float]]:
    """{hourly name: {UTC hour: value}} of one Open-Meteo answer."""
    h, off = raw["hourly"], timedelta(seconds=raw.get("utc_offset_seconds") or 0)
    ts = [datetime.fromisoformat(t).replace(tzinfo=UTC) - off for t in h["time"]]
    return {k: {t: v for t, v in zip(ts, vs) if v is not None} for k, vs in h.items() if k != "time"}


def forecast(s: dict, name: dict[str, str], day: date, tz: str) -> dict | None:
    """{t1, r1, t2, r2}: temperatures at the marks and the 24 hours' rain (mm), one and two days ahead; None with nothing."""
    ms, out = marks(day, tz), {}
    for n in cfg()["leads"]:
        ts, rs = (s.get(name[v].format(n)) or {} for v in ("t", "r"))
        temps = [ts.get(m) for m in ms]
        if None not in temps:
            out[f"t{n}"] = [round(x, 1) for x in temps]
        rain = [rs.get(ms[0] + timedelta(hours=i)) for i in range(1, 25)]     # an hour's rain is the hour before it
        if None not in rain:
            out[f"r{n}"] = round(sum(rain), 2)
    return out or None


def reports(text: str) -> list[dict]:
    """Airport reports: [{t, c, mm, falling}] from IEM's CSV."""
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        num = {k: None if r.get(k) in (None, "", "M", "T") else float(r[k]) for k in ("tmpc", "p01m")}
        codes = [w for w in (r.get("wxcodes") or "").split() if w != "M" and not w.startswith("VC")]
        out.append({"t": datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC), "c": num["tmpc"], "mm": num["p01m"],
                    "falling": any(f in w for w in codes for f in FALLING)})
    return out


def measured(obs: list[dict], day: date, tz: str) -> dict:
    """{t: [at each mark, or None], wet: true, false or None}."""
    c, ms = cfg(), marks(day, tz)
    near = timedelta(minutes=c["obs_within_min"])
    temps = []
    for m in ms:
        best = min((o for o in obs if o["c"] is not None and abs(o["t"] - m) <= near), key=lambda o: abs(o["t"] - m), default=None)
        temps.append(None if best is None else round(best["c"], 1))
    by: dict[datetime, list[dict]] = defaultdict(list)
    for o in obs:
        if ms[0] <= o["t"] < ms[0] + timedelta(days=1):
            by[o["t"].replace(minute=0)].append(o)
    mm = sum(max((o["mm"] or 0 for o in os), default=0) for os in by.values())
    fell = sum(any(o["falling"] for o in os) for os in by.values())
    return {"t": temps, "wet": None if len(by) < c["hours_min"] else mm >= c["wet_mm"] - 1e-9 or fell >= c["wet_hours"]}


def _name(api: str | None = None) -> dict[str, str]:
    """The hourly variables' names; an answer for several models adds the model's name to each."""
    end = f"_{api}" if api else ""
    return {"t": "temperature_2m_previous_day{}" + end, "r": "precipitation_previous_day{}" + end}


def url(spots: list[dict], models: list[str], a: date, b: date) -> str:
    v = [_name()[k].format(n) for k in ("t", "r") for n in cfg()["leads"]]
    q = {"latitude": ",".join(str(s["lat"]) for s in spots), "longitude": ",".join(str(s["lon"]) for s in spots), "hourly": ",".join(v),
         "models": ",".join(cfg()["models"][m]["api"] for m in models), "start_date": _iso(a - timedelta(days=1)), "end_date": _iso(b + timedelta(days=2)), "timezone": "GMT"}
    return cfg()["api"] + "?" + urllib.parse.urlencode(q, safe=",")


def obs_url(spot: dict, a: date, b: date) -> str:
    from bb import anyplace
    q = {"station": anyplace.iem_id(spot["id"]), "data": ["tmpc", "p01m", "wxcodes"], "sts": f"{a - timedelta(days=1)}T00:00Z", "ets": f"{b + timedelta(days=3)}T00:00Z", "tz": "Etc/UTC",
         "format": "onlycomma", "latlon": "no", "missing": "M", "trace": "0.0001", "report_type": ["3", "4"]}
    return OBS + urllib.parse.urlencode(q, doseq=True)


def rows(spot: dict, days: list[date], answers: dict[str, dict], obs: list[dict] | None) -> list[dict]:
    """The lines to store: {day, obs?, f: {model: forecast}}. `answers` {model: series with plain names}."""
    out = []
    by: dict[str, list[dict]] = defaultdict(list)
    for o in obs or []:
        by[_iso(o["t"].date())].append(o)
    for day in days:
        f = {m: x for m, s in answers.items() if (x := forecast(s, _name(), day, spot["tz"]))}
        r = {"day": _iso(day), "f": f}
        if obs is not None:
            r["obs"] = measured([o for i in (-1, 0, 1, 2) for o in by[_iso(day + timedelta(days=i))]], day, spot["tz"])
        out.append(r)
    return out


def load(root: Path) -> dict[str, dict[str, dict]]:
    """{station: {day: {obs, f}}}: every file's lines together."""
    out: dict[str, dict[str, dict]] = {}
    for st in places(root):
        days: dict[str, dict] = {}
        for p in sorted((root / cfg()["dir"] / st).glob("*.jsonl")):
            for r in _lines(p):
                x = days.setdefault(r["day"], {"f": {}})
                x["f"].update(r["f"])
                if r.get("obs"):
                    x["obs"] = r["obs"]
        out[st] = days
    return out


# ----- the daily job -------------------------------------------------------------------------------
def _get(url_: str) -> bytes:
    """Its own session, so a refusal here never closes Open-Meteo to the forecasts of the same run."""
    from bb import net
    global _session
    if _session is None:
        _session = net.Session(use_cache=False)
    return _session.get(url_, timeout=cfg()["daily"]["timeout_s"])


_session = None


def _answers(raw, spots: list[dict], models: list[str]) -> list[dict[str, dict]]:
    """[{model: series with plain names}] for each place asked about, in order."""
    out = []
    for x in raw if isinstance(raw, list) else [raw]:
        s = series(x)
        one = {}
        for m in models:
            tail = "_" + cfg()["models"][m]["api"]
            got = {k[:-len(tail)]: v for k, v in s.items() if k.endswith(tail)} if len(models) > 1 else s
            one[m] = got
        out.append(one)
    if len(out) != len(spots):
        raise ValueError(f"asked for {len(spots)} places, got {len(out)}")
    return out


def _covers(m: str, spot: dict) -> bool:
    return not cfg()["models"][m].get("us") or spot["tz"].startswith("America/")


def daily(root: Path, now: datetime, run: str, get=_get, clock=time.monotonic) -> list[Path]:
    """Yesterday at every place, then a new place's history, a few pieces a day. What fails is asked for again tomorrow."""
    c, t0 = cfg()["daily"], clock()
    d, out = root / cfg()["dir"], keep_where(root, now, get)
    have, spots = load(root), places(root)
    todo: dict[tuple, list[dict]] = defaultdict(list)
    for st, spot in spots.items():
        end = now.astimezone(ZoneInfo(spot["tz"])).date() - timedelta(days=2 if now.astimezone(ZoneInfo(spot["tz"])).hour < 6 else 1)
        done = [x for x, r in have[st].items() if r.get("obs")]
        a = max(date.fromisoformat(max(done)) + timedelta(days=1) if done else end - timedelta(days=3), end - timedelta(days=c["days_max"] - 1))
        if a <= end:
            todo[(spot["tz"].startswith("America/"), a, end)].append(spot)
    late = lambda: clock() - t0 > c["seconds_max"]     # noqa: E731
    for (_, a, b), group in todo.items():
        ms = [m for m in cfg()["models"] if _covers(m, group[0])]
        try:
            got = _answers(json.loads(get(url(group, ms, a, b))), group, ms)
        except (OSError, ValueError, KeyError):
            continue
        for spot, answers in zip(group, got):
            if late():
                break
            try:
                obs = reports(get(obs_url(spot, a, b)).decode())
            except (OSError, ValueError, KeyError):
                continue
            out.append(_append(d / spot["id"] / f"{run}.jsonl", rows(spot, _days(a, b), answers, obs)))
    out += _history(root, now, run, get, late)
    return list(dict.fromkeys(out))


def _quarters(first: date, last: date) -> list[tuple[date, date]]:
    """The archive in quarters of a year, newest first."""
    out = []
    for y in range(last.year, first.year - 1, -1):
        for m in (10, 7, 4, 1):
            a, b = date(y, m, 1), (date(y + m // 10, (m + 3) % 12, 1) - timedelta(days=1))
            if a <= last and b >= first:
                out.append((max(a, first), min(b, last)))
    return out


def _history(root: Path, now: datetime, run: str, get, late) -> list[Path]:
    """The archive back to its first day for places that lack it, a quarter of a year at a time, newest first: the airport's reports,
    then one model at a time. What failed goes behind the rest, so one slow archive can't hold the others up."""
    c, d, out = cfg(), root / cfg()["dir"], []
    got, failed = set(), defaultdict(int)
    for r in _lines(d / "history.jsonl"):
        k = (r["id"], r["what"], r["from"])
        failed[k] += 1 if r.get("failed") else 0
        if not r.get("failed"):
            got.add(k)
    pieces = [(st, what, a, b) for a, b in _quarters(date.fromisoformat(c["first_day"]), now.date() - timedelta(days=3))
              for st, spot in places(root).items() for what in ["obs", *(m for m in c["models"] if _covers(m, spot))] if (st, what, _iso(a)) not in got]
    for st, what, a, b in sorted(pieces, key=lambda p: failed[(p[0], p[1], _iso(p[2]))])[:c["daily"]["history_max"]]:
        if late():
            break
        spot, mark = places(root)[st], {"id": st, "what": what, "from": _iso(a)}
        try:
            if what == "obs":
                lines = rows(spot, _days(a, b), {}, reports(get(obs_url(spot, a, b)).decode()))
            else:
                lines = [r for r in rows(spot, _days(a, b), _answers(json.loads(get(url([spot], [what], a, b))), [spot], [what])[0], None) if r["f"]]
        except (OSError, ValueError, KeyError):
            out.append(_append(d / "history.jsonl", [mark | {"failed": True}]))
            continue
        if lines:
            out.append(_append(d / st / f"{run}-{what}.jsonl", lines))
        out.append(_append(d / "history.jsonl", [mark]))
    return out


# ----- the scores ----------------------------------------------------------------------------------
def _one(row: dict, m: str) -> dict | None:
    """One model's day at one place: {off, lean, right, missed, false} over both leads; None without all four marks at each lead."""
    f, obs = row["f"].get(m) or {}, row["obs"]
    errs = [x - y for n in cfg()["leads"] for x, y in zip(f.get(f"t{n}") or [], obs["t"]) if y is not None]
    if any(f"t{n}" not in f for n in cfg()["leads"]) or not errs:
        return None
    out = {"off": statistics.fmean(map(abs, errs)), "lean": statistics.fmean(errs)}
    wet = [f[f"r{n}"] >= cfg()["wet_mm"] for n in cfg()["leads"] if f"r{n}" in f]
    if obs["wet"] is not None and len(wet) == len(cfg()["leads"]):
        out |= {"right": sum(w == obs["wet"] for w in wet) / len(wet), "missed": sum(obs["wet"] and not w for w in wet), "false": sum(w and not obs["wet"] for w in wet)}
    return out


def _lead(rows: list[dict], scored: list[tuple[str, dict]], key: str, sign: int) -> list[str]:
    """The best model, then every one that can't be told from it on the days both forecast (whole weeks; bb.standings.spread)."""
    best, out = rows[0]["id"], [rows[0]["id"]]
    for r in rows[1:]:
        both = [(d, sign * (x[r["id"]][key] - x[best][key])) for d, x in scored if key in x.get(r["id"], {}) and key in x.get(best, {})]
        gap = standings.spread(both) if both else None
        if gap is None or gap[0] <= 0:
            out.append(r["id"])
    return out


def _level(scored: list[tuple[str, dict]], full: list[str], m: str, key: str) -> tuple[float, int] | None:
    """(a model's average, on how many days) put on the scale of the whole record: a model with fewer days is set against the average
    of the models that ran throughout, on the days it shares with them, so a run of easy days can't flatter it."""
    whole = [(x, statistics.fmean(x[f][key] for f in full)) for _, x in scored if all(key in x.get(f, {}) for f in full)]
    own = [x[m][key] - ref for x, ref in whole if key in x.get(m, {})]
    return (statistics.fmean(ref for _, ref in whole) + statistics.fmean(own), len(own)) if own else None


def used(m: str) -> bool:
    """Whether Bluebird's own forecasts read this model."""
    return cfg()["models"][m].get("used", True)


def cell(days: list[tuple[str, dict]]) -> dict | None:
    """[(date, stored line)] at one place or many -> every model's record, closest first; `unused` are the ones Bluebird's forecasts don't
    read, on the same scale and never compared for the lead."""
    c = cfg()
    days = [(d, r) for d, r in days if r.get("obs") and r["obs"]["t"].count(None) < c["marks"]]
    scored = [(d, x) for d, r in days if (x := {m: s for m in c["models"] if (s := _one(r, m))})]
    if not scored:
        return None
    n = {k: {m: sum(k in x.get(m, {}) for _, x in scored) for m in c["models"]} for k in ("off", "right")}
    full = {k: [m for m in v if v[m] >= c["share_min"] * max(1, *v.values())] for k, v in n.items()}      # ran throughout
    enough = lambda k, m: m in full[k] or n[k][m] >= min(c["short_min"], c["share_min"] * max(n[k].values()))     # noqa: E731
    ranked, apart, unused = [], [], []
    for m in (m for m in c["models"] if n["off"][m]):
        own = [(d, x[m]) for d, x in scored if m in x]
        off, rain = _level(scored, full["off"], m, "off"), _level(scored, full["right"], m, "right") if enough("right", m) and n["right"][m] else None
        if off is None:
            continue
        wet = [x for _, x in own if "right" in x]
        r = {"id": m, "off_k": round(off[0], 3), "lean_k": round(statistics.fmean(x["lean"] for _, x in own), 3), "days": n["off"][m], "since": own[0][0], "short": m not in full["off"],
             **({"rain": round(rain[0], 3), "rain_days": len(wet), "missed": sum(x["missed"] for x in wet), "false": sum(x["false"] for x in wet)} if rain else {})}
        (unused if not used(m) else ranked if enough("off", m) else apart).append(r)
    if not ranked:
        return None
    ranked.sort(key=lambda r: (r["off_k"], r["id"]))
    wet = sorted((r for r in ranked if "rain" in r), key=lambda r: (-r["rain"], r["id"]))
    return {"days": len(scored), "from": scored[0][0], "models": ranked, "apart": apart, "unused": sorted(unused, key=lambda r: (r["off_k"], r["id"])), "close": _lead(ranked, scored, "off", 1), "rain": _lead(wet, scored, "right", -1) if wet else []}


def table(root: Path) -> dict | None:
    """{places"""
    have, spots, he = load(root), places(root), where(root)
    if not spots:
        return None
    all_ = {st: sorted(have[st].items()) for st in spots}
    mine: dict[str, list] = defaultdict(list)
    for day, w in sorted(he.items()):
        if (r := have.get(w["station"] or "", {}).get(day)):
            mine[w["station"]].append((day, r))
    ever = lambda by: cell(sorted((x for xs in by.values() for x in xs), key=lambda x: x[0]))     # noqa: E731
    cells = {"mine": {"every": ever(mine), **{st: cell(x) for st, x in mine.items()}}, "all": {"every": ever(all_), **{st: cell(x) for st, x in all_.items()}}}
    been = [w["station"] for _, w in sorted(he.items(), reverse=True) if w["station"]]
    order = sorted(spots, key=lambda st: been.index(st) if st in been else len(been))
    return {"places": [{"id": st, "name": spots[st]["name"], "days": sum(w["station"] == st for w in he.values())} for st in order if cells["all"].get(st)],
            **{k: {p: x for p, x in v.items() if x} for k, v in cells.items()}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="which model has been closest where he is")
    ap.add_argument("cmd", choices=["daily", "show"])
    ap.add_argument("--run", default=f"manual-{datetime.now(UTC):%Y%m%dT%H%M%SZ}")
    a = ap.parse_args(argv)
    if a.cmd == "daily":
        for p in daily(config.ROOT, datetime.now(UTC), a.run):
            print(p.relative_to(config.ROOT))
    else:
        print(json.dumps(table(config.ROOT), indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
