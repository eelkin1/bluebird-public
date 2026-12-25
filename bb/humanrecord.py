"""- **The forecast.** The Point Forecast Matrices of the two local offices (PFMBOX, PFMRAH; the Iowa Environmental Mesonet keeps
  every one): the office's own daytime high and overnight low. The forecasters start from computer guidance, change what they
  disagree with, and sign it.
- **As of 3 pm**, like every model in the frame: the newest matrix out by 3 pm local on the issue day. The one out by 5 pm is kept
  beside it, because the offices send their main afternoon forecast around 4 pm; it is a check, never the headline.
- **Each forecast against its own hours** (bb.dayscore's rule). The offices forecast 7 am to 7 pm and 7 pm to 8 am standard time;
  the National Blend 7 am to 1 am and 7 pm to 1 pm; the raw models are read over the climate day. `own_hours` holds the airport's
  true extremes for the first two, from the six-hourly maximum and minimum in its reports. Without this a cold front at 11 pm
  counts as a miss for a forecast that never covered 11 pm.

    python -m bb.humanrecord pull       (once; about 6 minutes: data/yearround/nws, then as below)
    python -m bb.humanrecord hours      (obs/own_hours.json alone)
"""

from __future__ import annotations

import csv
import io
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from bb import config, units, yrframe

HOURS = re.compile(r"^E[SD]T [36]hrly ")
SCHEMA = "yrpull_nws.v1"


def cfg() -> dict:
    return config.load("yearround")["nws"]


# ----- the offices' matrices ----------------------------------------------------------------------
def _cols(line: str) -> list[tuple[int, str]]:
    """(end column, text) of each figure; the matrices line figures up on their right edge."""
    return [(m.end(), m.group()) for m in re.finditer(r"\S+", line)]


def block(text: str, name: str) -> str | None:
    """One point's part of a matrix: from its name to the next `$$`."""
    i = text.upper().find(name.upper())
    return None if i < 0 else text[i:].split("$$", 1)[0]


def highs_lows(part: str) -> dict[str, dict[str, float]]:
    """{day: {temp_max, temp_min}} in °F. A high stands under 7 pm standard time, a low under 7 am; days are read off the date row."""
    out: dict[str, dict[str, float]] = {}
    lines = part.splitlines()
    for i, ln in enumerate(lines):
        if not HOURS.match(ln) or not i:
            continue
        dates = [datetime.strptime(x, "%m/%d/%y").date() for x in re.findall(r"\d\d/\d\d/\d\d", lines[i - 1])]
        hours = [(end - 0, int(t)) for end, t in _cols(ln)[2:]]
        temps = next((x for x in lines[i:i + 6] if x.startswith(("Max/Min", "Min/Max"))), None)
        if not dates or not hours or not temps:
            continue
        day, prev, at = dates[0], -1, {}
        for end, h in hours:
            if h < prev:
                day += timedelta(days=1)
            prev = h
            at[end] = (day, h)
        evening = 19 if ln.startswith("EST") else 20
        for end, t in _cols(temps)[1:]:
            hit = next((at[e] for e in (end, end - 1, end + 1) if e in at), None)
            if hit is None or not re.fullmatch(r"-?\d+", t):
                continue
            d, h = hit
            kind = "temp_max" if h == evening else "temp_min" if h == evening - 12 else None
            if kind:
                out.setdefault(d.isoformat(), {}).setdefault(kind, float(t))
    return out


def issued(product: str, near: date) -> datetime | None:
    """The product's own time from its header line (ddhhmm UTC), on or beside `near`."""
    m = re.search(r"^FOUS\d\d K[A-Z]{3} (\d\d)(\d\d)(\d\d)", product, re.M)
    if not m:
        return None
    dd, hh, mm = map(int, m.groups())
    d = next((near + timedelta(days=k) for k in (0, 1, -1) if (near + timedelta(days=k)).day == dd), None)
    return d and datetime(d.year, d.month, d.day, hh, mm, tzinfo=timezone.utc)


def products(text: str) -> list[str]:
    parts = re.split(r"(?=^FOUS\d\d K[A-Z]{3} \d{6})", text, flags=re.M)
    return [p for p in parts if p.startswith("FOUS")]


def newest(text: str, day: date, name: str, by: datetime) -> dict | None:
    """The newest matrix out by `by` that has the point."""
    got = [(t, p) for p in products(text) if (t := issued(p, day)) and t <= by and (b := block(p, name)) and highs_lows(b)]
    if not got:
        return None
    t, p = max(got, key=lambda x: x[0])
    return {"issued_utc": t.strftime("%Y-%m-%dT%H:%MZ"), "days": highs_lows(block(p, name))}


def _pull_day(st: str, d: date, getter) -> dict:
    c = cfg()
    s, tz = c["stations"][st], ZoneInfo(config.load("yearround")["tz"][st])
    at = {k: datetime(d.year, d.month, d.day, h, tzinfo=tz).astimezone(timezone.utc) for k, h in c["by_local"].items()}
    start = datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(timezone.utc)
    q = urlencode({"pil": s["product"], "sdate": f"{start:%Y-%m-%dT%H:%MZ}", "edate": f"{max(at.values()):%Y-%m-%dT%H:%MZ}", "limit": c["limit"], "fmt": "text"})
    rec = {"schema": SCHEMA, "station": st, "issue_day": d.isoformat()}
    try:
        text = getter(f"{c['url']}?{q}", None).decode("utf-8", "replace")
    except OSError as e:
        return rec | {"status": "error", "error": f"{type(e).__name__}: {str(e)[:120]}"}
    want = [(d + timedelta(days=k)).isoformat() for k in config.load("yearround")["leads_days"]]
    out = {}
    for k, by in at.items():
        n = newest(text, d, s["point"], by)
        out[k] = n and {"issued_utc": n["issued_utc"], "days": {w: n["days"][w] for w in want if w in n["days"]}}
    return rec | {"status": "ok" if out.get("main") else "none", "by": out}


# ----- what the airport measured over each forecast's own hours -----------------------------------
def extremes(rows: list[dict], a: datetime, b: datetime, kind: str, share: float) -> float | None:
    """The true high or low (°F) between two times: the six-hourly extremes that lie inside, and every report's temperature."""
    pick, six = (max, "max6") if kind == "temp_max" else (min, "min6")
    inside = [r for r in rows if a <= r["t"] <= b]
    if len({r["t"].replace(minute=0) for r in inside if r["f"] is not None}) < share * (b - a).total_seconds() / 3600:
        return None
    slack = timedelta(minutes=10)             # the 11:54 report's six hours began at 5:54, not 6:00
    vals = [r["f"] for r in inside if r["f"] is not None]
    vals += [r[six] for r in rows if r[six] is not None and a - slack <= r["t"] - timedelta(hours=6) and r["t"] <= b]
    return pick(vals) if vals else None


def windows(d: date) -> dict[str, dict[str, tuple[datetime, datetime]]]:
    z = lambda dd, h: datetime(dd.year, dd.month, dd.day, h, tzinfo=timezone.utc)  # noqa: E731
    n = d + timedelta(days=1)
    return {"nws": {"temp_max": (z(d, 12), z(n, 0)), "temp_min": (z(d, 0), z(d, 13))},
            "nbm": {"temp_max": (z(d, 12), z(n, 6)), "temp_min": (z(d, 0), z(d, 18))}}


def six(metar: str) -> dict[str, float | None]:
    """The six-hourly maximum and minimum in a report's remarks (groups 1sTTT and 2sTTT, tenths of °C), in °F."""
    rmk = (metar or "").partition(" RMK ")[2]
    out = {}
    for name, k in (("max6", "1"), ("min6", "2")):
        m = re.search(rf"(?<!\S){k}([01])(\d{{3}})(?!\S)", rmk)
        out[name] = None if not m else int(m.group(2)) / 10 * (-1 if m.group(1) == "1" else 1) * 1.8 + 32
    return out


def _reports(st: str, getter) -> list[dict]:
    c, y = cfg(), config.load("yearround")
    out = []
    for yr in y["years"]:
        q = urlencode([("station", y["obs"]["asos"][st][0]), *[("data", x) for x in ("tmpf", "metar")], ("sts", f"{yr}-01-01T00:00Z"),
                       ("ets", f"{yr + 1}-01-05T00:00Z"), ("tz", "Etc/UTC"), ("format", "onlycomma"), ("missing", "M"), ("trace", "T"), ("report_type", "3"), ("report_type", "4")])
        num = lambda v: None if v in (None, "", "M", "T") else float(v)  # noqa: E731
        for r in csv.DictReader(io.StringIO(getter(f"{c['asos_url']}?{q}", None).decode())):
            out.append({"t": datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc), "f": num(r["tmpf"]), **six(r["metar"])})
    return sorted({r["t"]: r for r in out}.values(), key=lambda r: r["t"])


def own_hours(rows: list[dict], days: list[date]) -> dict:
    share = cfg()["min_hour_share"]
    out = {}
    for d in days:
        near = [r for r in rows if abs((r["t"] - datetime(d.year, d.month, d.day, 12, tzinfo=timezone.utc)).total_seconds()) < 36 * 3600]
        out[d.isoformat()] = {who: {k: extremes(near, a, b, k, share) for k, (a, b) in w.items()} for who, w in windows(d).items()}
    return out


# ----- reading it back ----------------------------------------------------------------------------
def load(root: Path | None = None) -> tuple[dict, dict]:
    """({(station, issue_day): record}, {station: {day: {nws, nbm: {kind: °F}}}})"""
    root = root or config.ROOT
    recs = {}
    for p in sorted((root / cfg()["dir"]).glob("*.jsonl")):
        for ln in p.read_text().splitlines():
            r = json.loads(ln)
            if r.get("schema") == SCHEMA and r["status"] == "ok":
                recs[(r["station"], r["issue_day"])] = r
    return recs, json.loads((root / cfg()["own_hours"]).read_text())


def said(recs: dict, st: str, issue: str, day: str, kind: str, by: str = "main") -> float | None:
    """The forecasters' number in kelvin."""
    f = ((((recs.get((st, issue)) or {}).get("by") or {}).get(by) or {}).get("days", {}).get(day) or {}).get(kind)
    return None if f is None else units.f_to_k(f)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args not in (["pull"], ["hours"]):
        print(__doc__)
        return 2
    from bb import grib
    y, c, root = config.load("yearround"), cfg(), config.ROOT
    issues = yrframe.days(thin=y["pull"]["thin"])
    if args == ["pull"]:
        jobs = [(st, d) for st in c["stations"] for d in issues]
        with ThreadPoolExecutor(2) as ex:
            recs = list(ex.map(lambda j: _pull_day(*j, grib.http_get), jobs))
        out = root / c["dir"] / f"y{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.jsonl"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in recs))
        print(json.dumps({s: sum(r["status"] == s for r in recs) for s in ("ok", "none", "error")}), out.relative_to(root))
    valid = sorted({d + timedelta(days=k) for d in issues for k in y["leads_days"]})
    (root / c["own_hours"]).write_text(json.dumps({st: own_hours(_reports(st, grib.http_get), valid) for st in c["stations"]}, sort_keys=True, indent=0) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
