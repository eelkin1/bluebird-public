"""The scoring logs: what the official forecast and the National Blend said, at the moment (combined plan step 0).

Two kinds of record, one line per place and source (config/officiallog.yaml):

- `call`: beside every desk call (bb.desknext runs `call` right after the guidance record), for each place
  the case's events name;
- `daily`: once a day inside the hourly watchdog, for the home places (RDU, Logan) and every live plan place.

Sources:

- `nws_grid`: the Weather Service's forecast grid at the point (api.weather.gov /gridpoints, the numbers
  behind its point forecast): each variable as its native intervals [start_utc, hours, value] in SI, never
  cut or spread across an interval; plus the 7-day point forecast's periods (what a person reads).
- `nbm_text`: the Blend's station bulletins (nbp: the 10/25/50/75/90 percentiles; nbs and nbe: the
  deterministic short and extended runs) for the nearest NWS station that has one. The bulletin text is
  kept verbatim as issued (with its elements listed); `parse_block` turns it into [valid_utc, value] rows in
  the bulletin's own units (temperatures °F; the rest as the MDL element key defines them). The scoring code
  converts to SI once each unit is checked against that key (JC-OL1).

    python -m bb.officiallog call --case CASE --run RUN
    python -m bb.officiallog daily --run RUN [--force]

Writes <out_dir>/<calls|daily>/<yyyy>/<mm>/<dd>/<run>.jsonl (run-unique; *.jsonl merges by union). A
failing source is written as a line with `error` and the rest goes on; exit 0 unless nothing could be done.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, net, nwsapi

SCHEMA = "officiallog.v1"
API = nwsapi.API


def cfg() -> dict:
    return config.load("officiallog")


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


# ----- the NWS grid -------------------------------------------------------------------------------
_DUR = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?$")
_SI = {"wmoUnit:degC": lambda v: v + 273.15, "wmoUnit:K": lambda v: v, "wmoUnit:mm": lambda v: v / 1000.0,
       "wmoUnit:m": lambda v: v, "wmoUnit:km_h-1": lambda v: v / 3.6, "wmoUnit:m_s-1": lambda v: v,
       "wmoUnit:percent": lambda v: v / 100.0}


def interval(valid: str) -> tuple[str, float]:
    """"""
    start, dur = valid.split("/")
    m = _DUR.match(dur)
    if not m:
        raise nwsapi.NwsError(f"grid: odd duration {dur!r}")
    d, h, mi = (int(x or 0) for x in m.groups())
    t = datetime.fromisoformat(start.replace("Z", "+00:00"))
    return _utc(t), d * 24 + h + mi / 60.0


def parse_grid(doc: dict, grid_vars: dict[str, str]) -> dict:
    p = doc.get("properties") or {}
    series, gaps = {}, []
    for src, name in grid_vars.items():
        v = p.get(src)
        if not isinstance(v, dict):
            gaps.append(f"{src}: not in the grid")
            continue
        conv = _SI.get(v.get("uom") or "")
        if conv is None:
            gaps.append(f"{src}: unknown unit {v.get('uom')!r}")
            continue
        rows = []
        for x in v.get("values") or []:
            start, hours = interval(x["validTime"])
            val = x.get("value")
            rows.append([start, hours, None if val is None else round(conv(float(val)), 5)])
        series[name] = rows
    return {"updated_utc": p.get("updateTime"), "grid": f"{p.get('gridId')}/{p.get('gridX')},{p.get('gridY')}",
            "series": series, "gaps": gaps}


def nws_lines(lat: float, lon: float, session: net.Session, c: dict) -> tuple[list[dict], list[str]]:
    """The grid and periods at a point, and the NWS stations nearest it (ids, nearest first)."""
    pts = nwsapi._get(f"{API}/points/{lat:.4f},{lon:.4f}", session)
    props = pts.get("properties") or {}
    grid_url, st_url = props.get("forecastGridData"), props.get("observationStations")
    if not grid_url:
        raise nwsapi.NwsError("points: no forecast grid URL")
    rec = {"source": "nws_grid", "wfo": props.get("cwa")}
    try:
        rec |= parse_grid(nwsapi._get(grid_url, session), c["nws"]["grid_vars"])
    except (nwsapi.NwsError, OSError, KeyError, ValueError) as e:
        rec["error"] = f"grid: {type(e).__name__}: {str(e)[:120]}"
    if c["nws"].get("periods") and props.get("forecast"):
        try:
            fc = nwsapi.forecast(props["forecast"], session)
            rec["periods"] = [{k: x.get(k) for k in ("name", "start", "end", "temperature_k", "pop", "short")}
                              for x in fc["periods"]]
            rec["periods_updated_utc"] = fc.get("updated")
        except (nwsapi.NwsError, OSError, ValueError) as e:
            rec.setdefault("gaps", []).append(f"periods: {type(e).__name__}")
    stations: list[str] = []
    if st_url:
        try:
            sdoc = nwsapi._get(st_url + ("&" if "?" in st_url else "?") + "limit=10", session)
            for f in sdoc.get("features") or []:
                sid = (f.get("properties") or {}).get("stationIdentifier")
                lo, la = ((f.get("geometry") or {}).get("coordinates") or [None, None])[:2]
                if sid and la is not None:
                    stations.append({"id": sid, "km": round(km(lat, lon, la, lo), 1)})
        except (nwsapi.NwsError, OSError, ValueError):
            pass
    return [rec], sorted(stations, key=lambda s: s["km"])


# ----- the Blend's text bulletins -----------------------------------------------------------------
_HEAD = re.compile(r"^\s*(\S+)\s+NBM\s+(?:V\S+\s+)?(NB[A-Z])\s+GUIDANCE\s+(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{2})00 UTC")


def blocks(text: str) -> dict[str, str]:
    """Station id -> its bulletin block, verbatim (header to the line before the next header or blank)."""
    out: dict[str, str] = {}
    cur, lines = None, []
    for ln in text.splitlines():
        if _HEAD.match(ln):
            if cur:
                out[cur] = "\n".join(lines).rstrip()
            cur, lines = _HEAD.match(ln).group(1), [ln]
        elif cur is not None:
            if not ln.strip():
                out[cur] = "\n".join(lines).rstrip()
                cur, lines = None, []
            else:
                lines.append(ln)
    if cur:
        out[cur] = "\n".join(lines).rstrip()
    return out


SKIP_ROWS = {"FHR", "UTC", "DT", "SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"}


def _tokens(line: str) -> list[tuple[int, str]]:
    """Tokens with their end column; '|' separates like a space."""
    return [(m.end(), m.group()) for m in re.finditer(r"[^\s|]+", line)]


def parse_block(block: str) -> dict:
    """A bulletin block -> station, product, cycle and rows {element: [[valid_utc, value], ...]}.

    Each value belongs to the FHR column whose last digit sits in the same text column (the bulletins
    right-align values under their forecast hour). Values stay as printed, in the bulletin's units: 999 marks
    missing in most elements, but sea-level pressure prints its last three digits (999 = 999 hPa), so nothing
    is nulled here."""
    lines = block.splitlines()
    m = _HEAD.match(lines[0])
    if not m:
        raise ValueError("not a Blend bulletin header")
    sid, prod, mo, dy, yr, hh = m.groups()
    cycle = datetime(int(yr), int(mo), int(dy), int(hh), tzinfo=timezone.utc)
    fhr_line = next((ln for ln in lines if ln.split()[:1] == ["FHR"]), None)
    if fhr_line is None:
        raise ValueError("no FHR row")
    cols = {end: int(tok) for end, tok in _tokens(fhr_line)[1:] if tok.isdigit()}
    rows: dict[str, list] = {}
    for ln in lines[1:]:
        toks = _tokens(ln)
        if not toks or toks[0][1] in SKIP_ROWS or not re.match(r"^[A-Z][A-Z0-9]{1,5}$", toks[0][1]):
            continue
        vals = []
        for end, tok in toks[1:]:
            if end not in cols or not re.match(r"^-?\d+$", tok):
                continue          # e.g. the NBE CLIMO columns, which have no forecast hour
            vals.append([_utc(cycle + timedelta(hours=cols[end])), int(tok)])
        if vals:
            rows[toks[0][1]] = vals
    return {"station": sid, "product": prod.lower(), "cycle_utc": _utc(cycle), "rows": rows}


def _listing(bucket: str, prefix: str, session: net.Session) -> list[str]:
    body = session.get(f"{bucket}/?list-type=2&prefix={prefix}", cache=False).decode("utf-8", "replace")
    return re.findall(r"<Key>([^<]+)</Key>", body)


def latest_text(product: str, now: datetime, session: net.Session, c: dict) -> tuple[str, str] | None:
    """(key, text) of the newest cycle's bulletin file for one product, looking back max_back_h hours."""
    n = c["nbm"]
    stem = n["products"][product]
    t = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    for back in range(int(n["max_back_h"]) + 1):
        cyc = t - timedelta(hours=back)
        key = f"blend.{cyc:%Y%m%d}/{cyc:%H}/text/{stem}.t{cyc:%H}z"
        if key in _listing(n["bucket"], f"blend.{cyc:%Y%m%d}/{cyc:%H}/text/", session):
            return key, session.get(f"{n['bucket']}/{key}", cache=False).decode("utf-8", "replace")
    return None


def nbm_lines(stations: list[dict], files: dict[str, tuple[str, dict[str, str]] | None], c: dict) -> list[dict]:
    """One line per product for the nearest listed station that has that product's bulletin."""
    out = []
    near = [s for s in stations if s["km"] <= float(c["nbm"]["station_max_km"])]
    for prod in c["nbm"]["products"]:
        got = files.get(prod)
        if not got:
            out.append({"source": "nbm_text", "product": prod, "error": "no bulletin file in the look-back"})
            continue
        key, bl = got
        st = next((s for s in near if s["id"] in bl), None)
        if st is None:
            out.append({"source": "nbm_text", "product": prod, "file": key,
                        "error": f"no Blend station within {c['nbm']['station_max_km']} km"})
            continue
        try:
            parsed = parse_block(bl[st["id"]])
        except ValueError as e:
            out.append({"source": "nbm_text", "product": prod, "file": key, "station": st["id"], "error": str(e)})
            continue
        out.append({"source": "nbm_text", "file": key, "station_km": st["km"], "text": bl[st["id"]],
                    "station": parsed["station"], "product": prod, "cycle_utc": parsed["cycle_utc"],
                    "elements": sorted(parsed["rows"])})
    return out


class Blend:
    """The Blend's bulletin files for one run, fetched once and split into station blocks."""

    def __init__(self, now: datetime, session: net.Session, c: dict):
        self.now, self.session, self.c = now, session, c
        self._files: dict[str, tuple[str, dict[str, str]] | None] | None = None

    def files(self) -> dict[str, tuple[str, dict[str, str]] | None]:
        if self._files is None:
            self._files = {}
            for prod in self.c["nbm"]["products"]:
                try:
                    got = latest_text(prod, self.now, self.session, self.c)
                except (OSError, ValueError) as e:      # urllib errors are OSErrors; a refused host is a ValueError
                    got = None
                    print(f"bb.officiallog: blend {prod}: {type(e).__name__}", file=sys.stderr)
                self._files[prod] = (got[0], blocks(got[1])) if got else None
        return self._files


# ----- records ------------------------------------------------------------------------------------
def place_lines(place: dict, blend: Blend, session: net.Session, c: dict) -> list[dict]:
    try:
        nws, stations = nws_lines(place["lat"], place["lon"], session, c)
    except (nwsapi.NwsError, OSError, ValueError, KeyError) as e:
        nws, stations = [{"source": "nws_grid", "error": f"{type(e).__name__}: {str(e)[:120]}"}], []
    if place.get("nbm_station"):
        stations = [{"id": place["nbm_station"], "km": 0.0}] + stations
    return nws + nbm_lines(stations, blend.files(), c)


def out_path(kind: str, run: str, now: datetime) -> Path:
    d = now.astimezone(timezone.utc)
    return config.ROOT / cfg()["out_dir"] / kind / f"{d:%Y}" / f"{d:%m}" / f"{d:%d}" / f"{run}.jsonl"


def write(kind: str, run: str, now: datetime, places: list[dict], session: net.Session | None = None,
          common: dict | None = None) -> tuple[Path, int, int]:
    """Log every place; returns (path, lines, lines with an error)."""
    c = cfg()
    s = session or net.default()
    blend = Blend(now, s, c)
    lines = []
    for pl in places:
        head = {"schema": SCHEMA, "kind": kind, "run": run, "recorded_utc": _utc(now),
                "place": {k: pl[k] for k in ("id", "name", "lat", "lon", "code", "events") if pl.get(k) is not None}}
        for rec in place_lines(pl, blend, s, c):
            lines.append(head | (common or {}) | rec)
    path = out_path("calls" if kind == "call" else kind, run, now)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        for ln in lines:
            f.write(json.dumps(ln, sort_keys=True) + "\n")
    return path, len(lines), sum(1 for ln in lines if ln.get("error"))


def call_places(q: dict) -> list[dict]:
    """The distinct points a case's events name (0.01° apart), with the events at each."""
    from bb import events
    by: dict[str, dict] = {}
    for ej in q.get("events", []):
        try:
            ev = events.parse(ej)
        except events.EventError:
            continue
        k = f"{ev.lat:.2f},{ev.lon:.2f}"
        pl = by.setdefault(k, {"id": k, "name": ev.place, "lat": round(ev.lat, 4), "lon": round(ev.lon, 4), "events": []})
        pl["events"].append({"id": ev.id, "kind": ev.kind, "start_utc": _utc(ev.start), "end_utc": _utc(ev.end)})
    return list(by.values())


def daily_places(now: datetime) -> list[dict]:
    c = cfg()["daily"]
    known = config.load("places")["places"]
    out, seen = [], set()
    for key in c.get("places", []):
        p = known[key]
        out.append({"id": key, "name": p["name"], "lat": p["lat"], "lon": p["lon"], "code": key,
                    **({"nbm_station": "K" + p["asos"]} if p.get("asos") else {})})
        seen.add(f"{p['lat']:.2f},{p['lon']:.2f}")
    if c.get("trips"):
        from bb import plans
        for w in plans.watch_places(now):
            k = f"{w['lat']:.2f},{w['lon']:.2f}"
            if w.get("horizon") != "forecast" or k in seen or (w.get("code") and w["code"] in c.get("places", [])):
                continue
            seen.add(k)
            out.append({"id": w["id"], "name": w["name"], "lat": w["lat"], "lon": w["lon"], "code": w.get("code")})
    return out


def logged_places(now: datetime) -> list[dict]:
    """Every place in the daily log: the home and trip places, then the forecasters' standing questions' places. Both the
    hourly watchdog and the command use this one list (the watchdog once had its own and left the standing ones out)."""
    from bb import skillq
    places = daily_places(now)
    return places + skillq.standing_places(places)


def daily_due(now: datetime, root: Path | None = None) -> bool:
    """True when today's (local) daily log is not written yet and it is past after_local."""
    c = cfg()["daily"]
    if not c.get("enabled"):
        return False
    tz = ZoneInfo(c["tz"])
    loc = now.astimezone(tz)
    hh, mm = (int(x) for x in c["after_local"].split(":"))
    if (loc.hour, loc.minute) < (hh, mm):
        return False
    start = loc.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    base = (root or config.ROOT) / cfg()["out_dir"] / "daily"
    for d in {start.date(), now.astimezone(timezone.utc).date()}:
        for f in (base / f"{d:%Y/%m/%d}").glob("*.jsonl"):
            try:
                t = datetime.fromisoformat(json.loads(f.read_text().splitlines()[0])["recorded_utc"].replace("Z", "+00:00"))
            except (OSError, ValueError, IndexError, KeyError):
                continue
            if t >= start:
                return False
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.officiallog")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("call")
    s.add_argument("--case", required=True)
    s.add_argument("--run", required=True)
    d = sub.add_parser("daily")
    d.add_argument("--run", required=True)
    d.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    try:
        if a.cmd == "call":
            if not cfg()["calls"].get("enabled"):
                print(json.dumps({"ok": True, "skipped": "off"}))
                return 0
            from bb import case as bbcase
            q = json.loads((bbcase.case_path(a.case) / "question.json").read_text())
            places = call_places(q)
            if not places:
                print(json.dumps({"ok": True, "skipped": "no point events"}))
                return 0
            path, n, bad = write("call", a.run, now, places, common={"case": a.case})
        else:
            if not a.force and not daily_due(now):
                print(json.dumps({"ok": True, "skipped": "not due"}))
                return 0
            path, n, bad = write("daily", a.run, now, logged_places(now))
    except (OSError, ValueError, KeyError) as e:
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}))
        return 2
    print(json.dumps({"ok": True, "path": str(path.relative_to(config.ROOT)), "lines": n, "errors": bad}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
