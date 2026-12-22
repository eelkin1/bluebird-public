"""Airport observations from the IEM ASOS archive (KRDU), converted to SI at parse time.

IEM serves METAR-derived rows as CSV: °F, knots, inches, sky cover codes. "T" is a trace of
precipitation (stored as 0 with `trace: true`); "null" is missing. Times are UTC. Every report
is kept; `routine` marks the station's hourly METAR (KRDU at :51), the others are specials.
`p01i` is precipitation since the last routine report, so it is not summed across specials.

When IEM doesn't answer, `asos_text` rebuilds the same CSV from the same METARs at aviationweather.gov
(about the last 15 days, 400 reports), so every parser of IEM's CSV works unchanged.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone

from bb import config, grib, net, units

SKY = {"CLR": 0.0, "SKC": 0.0, "NSC": 0.0, "FEW": 0.1875, "SCT": 0.4375, "BKN": 0.75, "OVC": 1.0, "VV": 1.0}


def asos_url(station: str, start: datetime, end: datetime, cfg: dict | None = None) -> str:
    cfg = cfg or config.load("models")["iem_asos"]
    q = [("station", station)] + [("data", f) for f in cfg["fields"]] + [
        ("tz", "Etc/UTC"), ("format", "onlycomma"), ("latlon", "no"), ("elev", "no"),
        ("missing", "null"), ("trace", "T"), ("direct", "no"), ("report_type", "3"),
        ("report_type", "4"), ("sts", start.strftime("%Y-%m-%dT%H:%MZ")),
        ("ets", end.strftime("%Y-%m-%dT%H:%MZ"))]
    return f"{cfg['url']}?{urllib.parse.urlencode(q)}"


def _num(v: str | None) -> float | None:
    if v in (None, "", "null", "M"):
        return None
    return float(v)


def parse_asos(text: str, routine_minute: int | None = None) -> list[dict]:
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        if not r.get("valid"):
            continue
        t = datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        p = r.get("p01i")
        trace = p == "T"
        covers = [SKY[c] for c in (r.get("skyc1"), r.get("skyc2"), r.get("skyc3")) if c in SKY]
        rows.append({
            "valid_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "routine": routine_minute is None or t.minute == routine_minute,
            "t2m_k": units.to_si(_num(r.get("tmpf")), "degF", "temperature"),
            "td2m_k": units.to_si(_num(r.get("dwpf")), "degF", "temperature"),
            "wind_ms": units.to_si(_num(r.get("sknt")), "kt", "speed"),
            "wind_dir_deg": _num(r.get("drct")),
            "gust_ms": units.to_si(_num(r.get("gust")), "kt", "speed"),
            "precip_since_routine_m": 0.0 if trace else units.to_si(_num(p), "in", "length"),
            "trace": trace,
            "sky_cover": max(covers) if covers else None,
        })
    return rows


# ----- the backup: the same METARs from aviationweather.gov ------------------------------
IEM, AWC = "IEM ASOS", "aviationweather.gov METAR"
AWC_URL = "https://aviationweather.gov/api/data/metar?format=json&ids={sid}&hours={hours}"
AWC_MAX_H = 360
AWC_SLACK = timedelta(minutes=75)      # an hourly station's first report in the window comes within this
_TGROUP = re.compile(r"\bT([01])(\d{3})([01])(\d{3})\b")
_PRECIP = re.compile(r"\bP(\d{4})\b")
_PEAK = re.compile(r"\bPK WND \d{3}(\d{2,3})/")


def _url_time(q: dict, iso: str, n: str) -> datetime:
    if iso in q:
        return datetime.fromisoformat(q[iso][0].replace("Z", "+00:00"))
    v = [int(q[f"{k}{n}"][0]) for k in ("year", "month", "day")] + [int(q.get(f"{k}{n}", ["0"])[0]) for k in ("hour", "minute")]
    return datetime(*v, tzinfo=timezone.utc)


def _awc_field(r: dict, name: str) -> str | None:
    """One IEM column from one aviationweather.gov report, as IEM writes it (None: missing)."""
    raw = r.get("rawOb") or ""
    body, _, rmk = raw.partition(" RMK ")
    if name in ("tmpf", "dwpf"):
        m = _TGROUP.search(rmk)
        if m:        # tenths of °C; IEM gives the whole °F they came from
            c = int(m.group(2 if name == "tmpf" else 4)) / 10 * (-1 if m.group(1 if name == "tmpf" else 3) == "1" else 1)
            return f"{round(c * 9 / 5 + 32):.2f}"
        c = r.get("temp" if name == "tmpf" else "dewp")
        return None if c is None else f"{c * 9 / 5 + 32:.2f}"
    if name in ("sknt", "gust", "drct"):
        v = r.get({"sknt": "wspd", "gust": "wgst", "drct": "wdir"}[name])
        return f"{v:.2f}" if isinstance(v, (int, float)) else None
    if name == "peak_wind_gust":
        m = _PEAK.search(rmk)
        return f"{int(m.group(1)):.2f}" if m else None
    if name == "p01i":
        m = _PRECIP.search(rmk)
        if m:
            return "T" if m.group(1) == "0000" else f"{int(m.group(1)) / 100:.2f}"
        # An automatic station gives no group when nothing fell (IEM writes 0.00); a broken gauge (PNO) is missing.
        return "0.00" if re.search(r"\bAO[12]A?\b", rmk) and "PNO" not in rmk else None
    if name.startswith(("skyc", "skyl")):
        i, clouds = int(name[4:]) - 1, r.get("clouds") or []
        if i >= len(clouds):        # a clear sky has no layers, only the overall cover
            return r.get("cover") if name == "skyc1" and r.get("cover") in ("CLR", "SKC") else None
        if name.startswith("skyc"):
            return {"OVX": "VV"}.get(clouds[i].get("cover"), clouds[i].get("cover"))
        return None if clouds[i].get("base") is None else f"{clouds[i]['base']:.2f}"
    if name == "metar":
        return re.sub(r"^(METAR|SPECI) ", "", raw)
    raise KeyError(name)


def awc_csv(url: str, text: str) -> str:
    """The CSV IEM's asos.py would give for `url`, from aviationweather.gov's JSON. LookupError when its reports
    don't reach back to the window's start; KeyError for a column it can't give."""
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    start, end = _url_time(q, "sts", "1"), _url_time(q, "ets", "2")
    missing, fields = q.get("missing", ["M"])[0], q["data"]
    kinds = {{"3": "METAR", "4": "SPECI"}.get(t) for t in q.get("report_type", ["3", "4"])}
    rows = sorted((r for r in json.loads(text or "[]") if r.get("obsTime")), key=lambda r: r["obsTime"])
    times = [datetime.fromtimestamp(int(r["obsTime"]), tz=timezone.utc) for r in rows]
    if not times or times[0] > start + AWC_SLACK:
        raise LookupError("aviationweather.gov doesn't reach back that far")
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["station", "valid", *fields])
    for t, r in zip(times, rows):
        if start <= t < end and r.get("metarType", "METAR") in kinds:
            vals = [_awc_field(r, f) for f in fields]
            w.writerow([q["station"][0], f"{t:%Y-%m-%d %H:%M}", *(missing if v is None else v for v in vals)])
    return out.getvalue()


def asos_text(url: str, getter=grib.http_get, now: datetime | None = None,
              backup: bool | None = None) -> tuple[str, str]:
    """(CSV, source) for an IEM asos.py URL: IEM's own answer, or the backup's when IEM doesn't answer. IEM's
    error is raised when the backup can't cover the window, or isn't on (`backup`; None: config models)."""
    if backup is None:
        backup = bool(config.load("models")["iem_asos"]["backup_default"])
    if not backup:
        return (net.insist if getter is grib.http_get else getter)(url, None).decode("utf-8"), IEM
    try:
        return getter(url, None).decode("utf-8"), IEM
    except OSError as exc:
        if isinstance(exc, urllib.error.HTTPError) and exc.code < 500:
            raise
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        sid = q["station"][0]
        now = now or datetime.now(timezone.utc)
        hours = math.ceil((now - _url_time(q, "sts", "1")).total_seconds() / 3600) + 2
        if hours > AWC_MAX_H:
            raise
        try:
            body = getter(AWC_URL.format(sid=sid if len(sid) == 4 else "K" + sid, hours=max(hours, 3)), None)
            return awc_csv(url, body.decode("utf-8")), AWC
        except (OSError, ValueError, KeyError, TypeError, LookupError):
            raise exc from None


def asos(place_key: str, start: datetime, end: datetime, getter=grib.http_get, backup: bool | None = None) -> dict:
    place = config.place(place_key)
    station = place.get("asos")
    if not station:
        from bb import anyplace
        near = anyplace.nearest_asos(float(place["lat"]), float(place["lon"]))
        if not near:
            raise LookupError(f"no airport weather station found near {place_key}")
        station = near["asos"]
    else:
        near = None
    text, source = asos_text(asos_url(station, start, end), getter, backup=backup)
    rows = parse_asos(text, place.get("routine_minute"))
    out = {"station": station, "place": place_key, "start_utc": start.strftime("%Y-%m-%dT%H:%MZ"),
           "end_utc": end.strftime("%Y-%m-%dT%H:%MZ"), "rows": rows, "source": source}
    if near:
        out["station_km"] = near.get("km")
        if near.get("full_id"):
            out["note"] = (f"{station} is a small field and may not report precipitation or its type; the nearest "
                           f"full station is {near['full_id']} ({near['full_km']} km): --place "
                           f"{near['full_lat']:.4f},{near['full_lon']:.4f}")
    return out
