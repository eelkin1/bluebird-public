"""KRDU history for the K-ville base rates (level 2.2): fetch, store, and cut into nights.

The IEM ASOS archive is asked twice per winter (routine reports, then specials) so every row
carries its report type; METAR-era routine reports are at :51, the 1996 SAO-era ones at :00, so
the minute alone can't say which is routine. Raw replies are stored gzipped, byte-for-byte
reproducible (no timestamp in the gzip header), with a SHA256SUMS file beside them.

Parsing reuses `bb.obs` field handling and converts to SI. A night is named by the local date
it starts on and runs from `night.start_h` to `night.end_h` the next morning, local time; the
UTC bounds come from zoneinfo, so a night across a clock change is 12 or 14 hours long.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, grib, obs, units

REPORT_TYPES = {"routine": 3, "special": 4}


def _cfg() -> dict:
    return config.load("climo")


def winter_bounds(winter: int, cfg: dict | None = None) -> tuple[datetime, datetime]:
    s = (cfg or _cfg())["krdu_history"]["season"]
    sm, sd = map(int, s["start_mmdd"].split("-"))
    em, ed = map(int, s["end_mmdd"].split("-"))
    return (datetime(winter - 1, sm, sd, tzinfo=timezone.utc),
            datetime(winter, em, ed, tzinfo=timezone.utc))


def history_url(winter: int, report_type: str, cfg: dict | None = None) -> str:
    h = (cfg or _cfg())["krdu_history"]
    start, end = winter_bounds(winter, cfg)
    q = [("station", h["station"])] + [("data", f) for f in h["fields"]] + [
        ("tz", "Etc/UTC"), ("format", "onlycomma"), ("latlon", "no"), ("elev", "no"),
        ("missing", "null"), ("trace", "T"), ("direct", "no"),
        ("report_type", str(REPORT_TYPES[report_type])),
        ("sts", start.strftime("%Y-%m-%dT%H:%MZ")), ("ets", end.strftime("%Y-%m-%dT%H:%MZ"))]
    return f"{h['url']}?{urllib.parse.urlencode(q)}"


def merge_reports(routine: str, special: str) -> str:
    """One CSV, time-ordered, with a `report_type` column. Routine wins an exact-time tie."""
    rows, header = [], None
    for kind, text in (("routine", routine), ("special", special)):
        rd = csv.reader(io.StringIO(text))
        h = next(rd, None)
        if h is None:
            continue
        if header is None:
            header = h
        elif h != header:
            raise ValueError(f"IEM columns differ between routine and special replies: {h}")
        rows += [(r[1], 0 if kind == "routine" else 1, r + [kind]) for r in rd if len(r) > 1]
    if header is None:
        raise ValueError("empty IEM replies")
    rows.sort(key=lambda x: (x[0], x[1]))
    seen, out = set(), io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(header + ["report_type"])
    for valid, _, r in rows:
        if valid in seen:
            continue
        seen.add(valid)
        w.writerow(r)
    return out.getvalue()


def data_dir(cfg: dict | None = None) -> Path:
    return config.ROOT / (cfg or _cfg())["krdu_history"]["dir"]


def winter_path(winter: int, cfg: dict | None = None) -> Path:
    h = (cfg or _cfg())["krdu_history"]
    return data_dir(cfg) / f"{h['station']}_{winter}.csv.gz"


BUSY = "Too many requests"


def _get_polite(url: str, getter, sleep, cfg: dict) -> str:
    pol = cfg["iem_politeness"]
    for attempt in range(pol["busy_retries"] + 1):
        text = getter(url, None).decode("utf-8")
        if not text.startswith(BUSY):
            if not text.startswith("station,"):
                raise ValueError(f"unexpected IEM reply: {text[:80]!r}")
            return text
        if attempt < pol["busy_retries"]:
            sleep(pol["busy_wait_s"])
    raise RuntimeError("IEM kept answering 'too many requests'")


def fetch_winter(winter: int, getter=grib.http_get, cfg: dict | None = None, sleep=time.sleep) -> str:
    cfg = cfg or _cfg()
    parts = {}
    for k in REPORT_TYPES:
        parts[k] = _get_polite(history_url(winter, k, cfg), getter, sleep, cfg)
        sleep(cfg["iem_politeness"]["pause_s"])
    text = merge_reports(parts["routine"], parts["special"])
    if text.count("\n") < 2:
        raise ValueError(f"no KRDU rows for winter {winter}")
    return text


def write_winter(winter: int, text: str, cfg: dict | None = None) -> Path:
    p = winter_path(winter, cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=9, mtime=0, filename="") as g:
        g.write(text.encode("utf-8"))
    p.write_bytes(buf.getvalue())
    return p


def write_sums(cfg: dict | None = None) -> Path:
    d = data_dir(cfg)
    lines = [f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}"
             for f in sorted(d.glob("*.csv.gz"))]
    p = d / "SHA256SUMS"
    p.write_text("\n".join(lines) + "\n")
    return p


def read_winter_text(winter: int, cfg: dict | None = None) -> str:
    return gzip.decompress(winter_path(winter, cfg).read_bytes()).decode("utf-8")


def _whole_c(tmpf: float | None) -> bool:
    """True when IEM's °F value came from a whole-°C temperature (a report without the METAR
    tenths group): non-integer °F that is an exact whole °C, e.g. 26.6 = -3 °C. Such readings
    are good to ±0.5 °C (±0.9 °F) rather than ASOS's whole °F. 32.0 (0 °C) can't be told apart
    and is treated as whole °F."""
    if tmpf is None or abs(tmpf - round(tmpf)) < 0.01:
        return False
    c = (tmpf - 32) / 1.8
    return abs(c - round(c)) < 0.02


def parse_history(text: str) -> list[dict]:
    """Rows in SI, with report type, present weather, sky base, altimeter and snow depth."""
    base = obs.parse_asos(text)
    extra = list(csv.DictReader(io.StringIO(text)))
    extra = [r for r in extra if r.get("valid")]
    if len(extra) != len(base):
        raise ValueError("row count mismatch while parsing history")
    out = []
    for b, r in zip(base, extra):
        wx = (r.get("wxcodes") or "").strip()
        b["routine"] = r.get("report_type") == "routine"
        b["t_whole_c"] = _whole_c(obs._num(r.get("tmpf")))
        b["wxcodes"] = "" if wx in ("", "null", "M") else wx
        b["sky_base_m"] = units.to_si(obs._num(r.get("skyl1")), "ft", "length")
        b["altimeter_pa"] = units.to_si(obs._num(r.get("alti")), "inHg", "pressure")
        b["snow_depth_m"] = units.to_si(obs._num(r.get("snowdepth")), "in", "length")
        out.append(b)
    return out


def load_winter(winter: int, cfg: dict | None = None) -> list[dict]:
    return parse_history(read_winter_text(winter, cfg))


def night_bounds(night: date, cfg: dict | None = None) -> tuple[datetime, datetime]:
    n = (cfg or _cfg())["night"]
    z = ZoneInfo(n["tz"])
    nxt = night + timedelta(days=1)
    a = datetime(night.year, night.month, night.day, n["start_h"], tzinfo=z)
    b = datetime(nxt.year, nxt.month, nxt.day, n["end_h"], tzinfo=z)
    return a.astimezone(timezone.utc), b.astimezone(timezone.utc)


def _t(row: dict) -> datetime:
    return datetime.strptime(row["valid_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def coverage(rows: list[dict], start: datetime, end: datetime, cfg: dict | None = None) -> dict:
    """Distinct local clock hours with a temperature, and the longest gap between them
    (window edges included). Hours are counted on UTC hour boundaries, so a repeated local
    hour in November still counts twice and the missing one in March isn't asked for."""
    n = (cfg or _cfg())["night"]
    times = [_t(r) for r in rows if r["t2m_k"] is not None]
    hours = {t.replace(minute=0, second=0) for t in times}
    pts = [start] + sorted(times) + [end]
    gap = max((b - a).total_seconds() / 3600 for a, b in zip(pts, pts[1:]))
    need = n["min_hours"]
    ok = len(hours) >= need and gap <= n["max_gap_h"]
    return {"hours": len(hours), "max_gap_h": round(gap, 2), "ok": ok}


def nights(rows: list[dict], cfg: dict | None = None) -> dict[date, dict]:
    """Cut time-ordered rows into nights; each value has the rows, UTC bounds and coverage.
    Every night whose start lies inside the data's span is listed, even with no rows."""
    cfg = cfg or _cfg()
    if not rows:
        return {}
    z = ZoneInfo(cfg["night"]["tz"])
    times = [_t(r) for r in rows]
    first = times[0].astimezone(z).date() - timedelta(days=1)
    last = times[-1].astimezone(z).date()
    out: dict[date, dict] = {}
    d, i = first, 0
    while d <= last:
        a, b = night_bounds(d, cfg)
        if a >= times[0] and b <= times[-1] + timedelta(hours=1):
            sel = [r for r, t in zip(rows, times) if a <= t < b]
            out[d] = {"start_utc": a, "end_utc": b, "rows": sel, "coverage": coverage(sel, a, b, cfg)}
        d += timedelta(days=1)
    return out


def cli_url(year: int, cfg: dict | None = None) -> str:
    c = (cfg or _cfg())["krdu_cli"]
    return f"{c['url']}?{urllib.parse.urlencode({'station': c['station'], 'year': year})}"


def parse_cli(text: str, cfg: dict | None = None) -> list[dict]:
    """Daily CLI rows for the configured months; 'T' (trace) -> 0 with trace flag, 'M' -> None.
    Values stay as IEM serves them (°F, inches) in the stored file; readers convert."""
    import json
    c = (cfg or _cfg())["krdu_cli"]
    out = []
    for r in json.loads(text)["results"]:
        if int(r["valid"][5:7]) not in c["months"]:
            continue
        out.append({k: r.get(k) for k in c["fields"]})
    return out


def cli_path(year: int, cfg: dict | None = None) -> Path:
    return data_dir(cfg) / f"cli_KRDU_{year}.json"


def fetch_cli(year: int, getter=grib.http_get, cfg: dict | None = None) -> Path:
    import json
    rows = parse_cli(getter(cli_url(year, cfg), None).decode("utf-8"), cfg)
    p = cli_path(year, cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rows, indent=0) + "\n")
    return p


def load_cli(year: int, cfg: dict | None = None) -> dict[str, dict]:
    """date -> {snow_m, snow_trace, snowdepth_m, low_k} in SI."""
    import json
    out = {}
    for r in json.loads(cli_path(year, cfg).read_text()):
        def num(v):
            return None if v in (None, "M", "") else (0.0 if v == "T" else float(v))
        out[r["valid"]] = {"snow_m": units.to_si(num(r["snow"]), "in", "length"),
                           "snow_trace": r["snow"] == "T",
                           "snowdepth_m": units.to_si(num(r["snowdepth"]), "in", "length"),
                           "low_k": units.to_si(num(r["low"]), "degF", "temperature")}
    return out
