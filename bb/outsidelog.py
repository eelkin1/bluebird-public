"""bb outsidelog: the outside yardsticks, saved at the moment (step 1 F6; config/outsidelog.yaml).

Three logs, all because none of them can be filled in later. Logging only: nothing reads them yet, nothing reaches
the app, nothing is traded or entered anywhere.
- `kalshi`: every open Boston daily high/low temperature market, with its strike and the yes bid/ask/last price
  (a price of 0.37 is the market's 37% for that strike). Every few hours.
- `openmeteo`: Open-Meteo's default forecast for the home and live trip places, once a day.
- `wxchallenge`: before each contest deadline, what the official forecast, the Blend and Open-Meteo say at the
  contest station for the 06-06 UTC window.

    python -m bb.outsidelog kalshi --run RUN
    python -m bb.outsidelog openmeteo --run RUN [--force]
    python -m bb.outsidelog wxchallenge --run RUN [--force]
    python -m bb.outsidelog due                           # which logs the next watchdog run would write

Writes <out_dir>/<log>/<yyyy>/<mm>/<dd>/<run>.jsonl (run-unique; *.jsonl merges by union). SI units: kelvin,
metres, metres a second. Kalshi strikes stay as the contract states them (whole °F); `floor_k`/`cap_k` sit beside.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from bb import config, net, omline

SCHEMA = "outsidelog.v1"
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                       "september", "october", "november", "december"], 1)}


def cfg() -> dict:
    return config.load("outsidelog")


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _f_to_k(f: float | None) -> float | None:
    return None if f is None else round((f - 32.0) * 5.0 / 9.0 + 273.15, 3)


def _num(v) -> float | None:
    try:
        return None if v is None or v == "" else float(v)
    except (TypeError, ValueError):
        return None


# ----- Kalshi -------------------------------------------------------------------------------------
def kalshi_lines(doc: dict, series: str) -> list[dict]:
    """One line per market of a series listing (GET /markets?series_ticker=...&status=open)."""
    out = []
    for m in doc.get("markets", []):
        floor, cap = _num(m.get("floor_strike")), _num(m.get("cap_strike"))
        out.append({
            "source": "kalshi", "series": series, "ticker": m.get("ticker"), "event": m.get("event_ticker"),
            "status": m.get("status"), "strike_type": m.get("strike_type"), "floor_f": floor, "cap_f": cap,
            "floor_k": _f_to_k(floor), "cap_k": _f_to_k(cap), "label": m.get("yes_sub_title"),
            "yes_bid": _num(m.get("yes_bid_dollars")), "yes_ask": _num(m.get("yes_ask_dollars")),
            "last": _num(m.get("last_price_dollars")), "volume": _num(m.get("volume_fp")),
            "volume_24h": _num(m.get("volume_24h_fp")), "open_interest": _num(m.get("open_interest_fp")),
            "close_utc": m.get("close_time"), "updated_utc": m.get("updated_time"),
            "rules": (m.get("rules_primary") or "")[:300]})
    return out


def kalshi_fetch(session: net.Session, c: dict) -> list[dict]:
    k = c["kalshi"]
    lines = []
    for series in k["series"]:
        url = f"{k['base']}/markets?" + urllib.parse.urlencode({"series_ticker": series, "status": "open",
                                                                 "limit": 200})
        try:
            got = kalshi_lines(json.loads(session.get(url, cache=False)), series)
            lines += got or [{"source": "kalshi", "series": series, "error": "no open markets"}]
        except (OSError, ValueError) as e:
            lines.append({"source": "kalshi", "series": series, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    return lines


# ----- Open-Meteo ---------------------------------------------------------------------------------
_TO_SI = {"°C": lambda v: v + 273.15, "mm": lambda v: v / 1000.0, "cm": lambda v: v / 100.0,
          "m/s": lambda v: v, "%": lambda v: v / 100.0}
_SI_NAME = {"°C": "k", "mm": "m", "cm": "m", "m/s": "ms", "%": "frac"}


def openmeteo_url(lat: float, lon: float, c: dict) -> str:
    o = c["openmeteo"]
    return o["url"] + "?" + urllib.parse.urlencode({
        "latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "hourly": ",".join(o["hourly"]),
        "daily": ",".join(o["daily"]), "wind_speed_unit": "ms", "timezone": "GMT",
        "forecast_days": o["forecast_days"]})


def openmeteo_line(doc: dict) -> dict:
    """The whole response in SI: {hourly|daily: {var_unit: [values]}, plus their UTC times}."""
    out: dict = {"source": "openmeteo", "model": "best_match", "grid_lat": doc.get("latitude"),
                 "grid_lon": doc.get("longitude"), "elevation_m": doc.get("elevation")}
    for block in ("hourly", "daily"):
        data, units = doc.get(block) or {}, doc.get(f"{block}_units") or {}
        rows: dict = {"time_utc": [t + ("Z" if block == "hourly" else "") for t in data.get("time", [])]}
        for var, vals in data.items():
            if var == "time":
                continue
            u = units.get(var)
            if u not in _TO_SI:
                raise ValueError(f"open-meteo {var}: unit {u!r} has no SI rule")
            rows[f"{var}_{_SI_NAME[u]}"] = [None if v is None else round(_TO_SI[u](v), 6) for v in vals]
        out[block] = rows
    return out


def openmeteo_fetch(lat: float, lon: float, session: net.Session, c: dict) -> dict:
    try:
        url = openmeteo_url(lat, lon, c)
        return openmeteo_line(json.loads(omline.through(lambda: session.get(url, cache=False), url)))
    except (OSError, ValueError) as e:
        return {"source": "openmeteo", "error": f"{type(e).__name__}: {str(e)[:120]}"}


# ----- WxChallenge --------------------------------------------------------------------------------
_ROW = re.compile(r"<TR>(.*?)</TR>", re.S | re.I)
_TD = re.compile(r"<TD>(.*?)</TD>", re.S | re.I)
_MAP = re.compile(r"q=(-?\d+\.\d+),(-?\d+\.\d+)")


def _text(s: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s)).split())


def _season_start(page: str) -> int | None:
    m = re.search(r'<option selected="?[^>]*value="(\d\d)-\d\d"', page)
    return 2000 + int(m.group(1)) if m else None


def _day(text: str, season: int) -> date:
    mon, d = text.lower().split()
    month = MONTHS[mon]
    return date(season if month >= 8 else season + 1, month, int(d))


def schedule(page: str) -> list[dict]:
    """The selected season's cities: [{city, station, lat, lon, start, end}] (start/end = the period's Mondays)."""
    season = _season_start(page)
    if season is None:
        raise ValueError("wxchallenge schedule: no season selected on the page")
    out = []
    for row in _ROW.findall(page):
        cells = _TD.findall(row)
        if len(cells) < 4:
            continue
        city, station, dates = _text(cells[0]), _text(cells[1]), _text(cells[3])
        m = re.fullmatch(r"([A-Za-z]+ \d+) - ([A-Za-z]+ \d+)", dates)
        if not m or not re.fullmatch(r"[A-Z0-9]{4}", station):
            continue
        ll = _MAP.search(cells[0])
        out.append({"city": city, "station": station, "lat": float(ll.group(1)) if ll else None,
                    "lon": float(ll.group(2)) if ll else None,
                    "start": _day(m.group(1), season).isoformat(), "end": _day(m.group(2), season).isoformat()})
    return out


def next_deadline(now: datetime) -> datetime:
    """The next 00 UTC deadline: Tuesday to Friday 00 UTC (Monday to Thursday evenings)."""
    t = now.astimezone(timezone.utc)
    d = (t + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    while d.weekday() not in (1, 2, 3, 4):
        d += timedelta(days=1)
    return d


def city_for(deadline: datetime, cities: list[dict]) -> dict | None:
    """The city whose two-week period holds this deadline's submission day (the UTC day before it)."""
    sub = (deadline - timedelta(days=1)).date()
    for c in cities:
        if date.fromisoformat(c["start"]) <= sub < date.fromisoformat(c["end"]):
            return c
    return None


# ----- records ------------------------------------------------------------------------------------
def out_dir(log: str) -> Path:
    return config.ROOT / cfg()["out_dir"] / log


def out_path(log: str, run: str, now: datetime) -> Path:
    d = now.astimezone(timezone.utc)
    return out_dir(log) / f"{d:%Y}" / f"{d:%m}" / f"{d:%d}" / f"{run}.jsonl"


def write(log: str, run: str, now: datetime, lines: list[dict], common: dict | None = None) -> tuple[Path, int, int]:
    head = {"schema": SCHEMA, "log": log, "run": run, "recorded_utc": _utc(now)} | (common or {})
    path = out_path(log, run, now)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        for ln in lines:
            f.write(json.dumps(head | ln, sort_keys=True) + "\n")
    return path, len(lines), sum(1 for ln in lines if ln.get("error"))


def _first_lines(log: str, now: datetime, days: int = 2):
    base = out_dir(log)
    for k in range(days):
        d = (now - timedelta(days=k)).astimezone(timezone.utc)
        for f in sorted((base / f"{d:%Y/%m/%d}").glob("*.jsonl")):
            try:
                yield json.loads(f.read_text().splitlines()[0])
            except (OSError, ValueError, IndexError):
                continue


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _lines(log: str, now: datetime, days: int = 2):
    base = out_dir(log)
    for k in range(days):
        d = (now - timedelta(days=k)).astimezone(timezone.utc)
        for f in sorted((base / f"{d:%Y/%m/%d}").glob("*.jsonl")):
            for ln in f.read_text().splitlines():
                try:
                    yield json.loads(ln)
                except ValueError:
                    continue


def last_written(log: str, now: datetime) -> datetime | None:
    ts = [datetime.fromisoformat(d["recorded_utc"].replace("Z", "+00:00")) for d in _first_lines(log, now)
          if d.get("recorded_utc")]
    return max(ts) if ts else None


def kalshi_due(now: datetime) -> bool:
    c = cfg()["kalshi"]
    last = last_written("kalshi", now)
    return bool(c.get("enabled")) and (last is None or now - last >= timedelta(hours=c["every_h"], minutes=-10))


def openmeteo_due(now: datetime) -> bool:
    if not cfg()["openmeteo"].get("enabled"):
        return False
    from bb import officiallog
    c = officiallog.cfg()["daily"]
    from zoneinfo import ZoneInfo
    loc = now.astimezone(ZoneInfo(c["tz"]))
    hh, mm = (int(x) for x in c["after_local"].split(":"))
    if (loc.hour, loc.minute) < (hh, mm):
        return False
    start = loc.replace(hour=0, minute=0, second=0, microsecond=0)
    # a log with no forecast in it (Open-Meteo refused every place) is tried again each hour until one gets through
    return not any(d.get("recorded_utc") and _t(d["recorded_utc"]) >= start and not d.get("error")
                   for d in _lines("openmeteo", now))


def wxchallenge_due(now: datetime) -> datetime | None:
    """The deadline to log for now, or None (off, not yet in the window, or already logged)."""
    c = cfg()["wxchallenge"]
    if not c.get("enabled"):
        return None
    dl = next_deadline(now)
    if dl - now > timedelta(hours=c["log_from_h"]):
        return None
    if any(d.get("deadline_utc") == _utc(dl) for d in _first_lines("wxchallenge", now)):
        return None
    return dl


def run_kalshi(run: str, now: datetime, session: net.Session | None = None) -> dict:
    path, n, bad = write("kalshi", run, now, kalshi_fetch(session or net.default(), cfg()))
    return {"ok": True, "path": str(path.relative_to(config.ROOT)), "lines": n, "errors": bad}


def run_openmeteo(run: str, now: datetime, session: net.Session | None = None) -> dict:
    from bb import officiallog
    s, c = session or net.default(), cfg()
    lines = []
    for pl in officiallog.daily_places(now):
        place = {k: pl[k] for k in ("id", "name", "lat", "lon", "code") if pl.get(k) is not None}
        lines.append({"place": place} | openmeteo_fetch(pl["lat"], pl["lon"], s, c))
    path, n, bad = write("openmeteo", run, now, lines)
    return {"ok": True, "path": str(path.relative_to(config.ROOT)), "lines": n, "errors": bad}


def run_wxchallenge(run: str, now: datetime, deadline: datetime, session: net.Session | None = None) -> dict:
    from bb import officiallog
    s, c = session or net.default(), cfg()
    common = {"deadline_utc": _utc(deadline), "window_utc": [_utc(deadline + timedelta(hours=6)),
                                                            _utc(deadline + timedelta(hours=30))]}
    try:
        city = city_for(deadline, schedule(s.get(c["wxchallenge"]["schedule_url"], cache=False).decode("utf-8",
                                                                                                        "replace")))
    except (OSError, ValueError) as e:
        path, n, bad = write("wxchallenge", run, now, [{"source": "schedule", "error": f"{type(e).__name__}: "
                                                         f"{str(e)[:120]}"}], common)
        return {"ok": True, "path": str(path.relative_to(config.ROOT)), "lines": n, "errors": bad}
    if city is None or city.get("lat") is None:
        path, n, bad = write("wxchallenge", run, now, [{"source": "schedule", "note": "no contest city"}], common)
        return {"ok": True, "path": str(path.relative_to(config.ROOT)), "lines": n, "errors": bad}
    place = {"id": city["station"].lower(), "name": city["city"], "lat": city["lat"], "lon": city["lon"],
             "nbm_station": city["station"]}
    oc = officiallog.cfg()
    lines = officiallog.place_lines(place, officiallog.Blend(now, s, oc), s, oc)
    lines.append(openmeteo_fetch(city["lat"], city["lon"], s, c))
    path, n, bad = write("wxchallenge", run, now, lines, common | {"city": city})
    return {"ok": True, "path": str(path.relative_to(config.ROOT)), "lines": n, "errors": bad}


def due_now(now: datetime, run: str, session: net.Session | None = None) -> dict:
    """The watchdog's one call: write whatever is due; {log: result} for the logs written."""
    out = {}
    if kalshi_due(now):
        out["kalshi"] = run_kalshi(run, now, session)
    if openmeteo_due(now):
        out["openmeteo"] = run_openmeteo(run, now, session)
    dl = wxchallenge_due(now)
    if dl is not None:
        out["wxchallenge"] = run_wxchallenge(run, now, dl, session)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.outsidelog")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("kalshi", "openmeteo", "wxchallenge"):
        p = sub.add_parser(name)
        p.add_argument("--run", required=True)
        p.add_argument("--force", action="store_true")
    sub.add_parser("due")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    try:
        if a.cmd == "due":
            print(json.dumps({"kalshi": kalshi_due(now), "openmeteo": openmeteo_due(now),
                              "wxchallenge": (lambda d: _utc(d) if d else None)(wxchallenge_due(now))}))
            return 0
        if a.cmd == "kalshi":
            res = run_kalshi(a.run, now)
        elif a.cmd == "openmeteo":
            if not a.force and not openmeteo_due(now):
                print(json.dumps({"ok": True, "skipped": "not due"}))
                return 0
            res = run_openmeteo(a.run, now)
        else:
            dl = wxchallenge_due(now) or (next_deadline(now) if a.force else None)
            if dl is None:
                print(json.dumps({"ok": True, "skipped": "not due"}))
                return 0
            res = run_wxchallenge(a.run, now, dl)
    except (OSError, ValueError, KeyError) as e:
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}))
        return 2
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
