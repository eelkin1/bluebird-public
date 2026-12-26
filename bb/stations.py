"""Local stations: the ones the Weather Service carries near a place, and ECONet DURH."""

from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bb import anyplace, config, net, nwsapi, output, units

ECONET_ENV = "ECONET_HASH"


class MissingKey(OSError):
    pass


def _cfg() -> dict:
    return config.load("models")["stations"]


# ----- nearby stations, from the Weather Service ------------------------------------------
BAD_QC = ("B", "Q", "X")      # the Weather Service's own marks for a reading it doubts or rejects


def _state(lat: float, lon: float, session: net.Session) -> str:
    where = json.loads(session.get(f"{nwsapi.API}/points/{lat:.4f},{lon:.4f}"))["properties"]["relativeLocation"]
    return where["properties"]["state"]


def near(place: dict, session: net.Session | None = None, cfg: dict | None = None) -> list[dict]:
    """Every station the Weather Service carries within radius_km of a place, nearest first. Its short per-place list holds
    only airports; the state's list has the personal, university and road stations too."""
    s, c = session or net.default(), (cfg or _cfg())["nearby"]
    lat, lon = place["lat"], place["lon"]
    url = f"{nwsapi.API}/stations?state={_state(lat, lon, s)}&limit={c['page']}"
    out = []
    for _ in range(int(c["max_pages"])):
        doc = json.loads(s.get(url))
        for f in doc.get("features") or []:
            p, (x, y) = f["properties"], f["geometry"]["coordinates"][:2]
            d = anyplace.km(lat, lon, y, x)
            if d <= float(c["radius_km"]):
                out.append({"stid": p["stationIdentifier"], "name": p.get("name"), "network": p.get("provider") or None, "lat": y, "lon": x,
                            "elevation_m": (p.get("elevation") or {}).get("value"), "distance_mi": round(d / 1.609344, 2)})
        url = (doc.get("pagination") or {}).get("next")
        if not url or not doc.get("features"):
            break
    return sorted(out, key=lambda r: r["distance_mi"])


def parse_reports(text: str) -> list[dict]:
    """One station's reports, oldest first, SI; a reading the Weather Service marked doubtful is None."""
    def val(p, key, unit, kind):
        q = p.get(key) or {}
        return None if q.get("value") is None or q.get("qualityControl") in BAD_QC else round(units.to_si(float(q["value"]), unit, kind), 2)
    rows = []
    for f in json.loads(text).get("features") or []:
        p = f["properties"]
        t = datetime.fromisoformat(p["timestamp"]).astimezone(timezone.utc)
        rows.append({"valid_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "t2m_k": val(p, "temperature", "degC", "temperature"),
                     "td2m_k": val(p, "dewpoint", "degC", "temperature"), "wind_ms": val(p, "windSpeed", "km/h", "speed"),
                     "gust_ms": val(p, "windGust", "km/h", "speed")})
    return sorted(rows, key=lambda r: r["valid_utc"])


def nearby(place: dict, session: net.Session | None = None, start: datetime | None = None, end: datetime | None = None,
           now: datetime | None = None) -> list[dict]:
    """The nearest stations that reported a temperature, each with its reports over the last recent_min, or between start and end."""
    s, c = session or net.default(), _cfg()["nearby"]
    end = end or now or datetime.now(timezone.utc)
    start = start or end - timedelta(minutes=int(c["recent_min"]))
    q = urllib.parse.urlencode({"start": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": int(c["max_reports"])})
    out = []
    for st in near(place, s)[:int(c["max_tries"])]:
        try:
            rows = parse_reports(s.get(f"{nwsapi.API}/stations/{st['stid']}/observations?{q}", cache=False).decode("utf-8"))
        except urllib.error.HTTPError:        # one station's trouble is not the others'
            continue
        if any(r["t2m_k"] is not None for r in rows):
            out.append({**st, "rows": rows})
        if len(out) >= int(c["max_stations"]):
            break
    return out


# ----- ECONet ---------------------------------------------------------------------------
def econet_params(now: datetime, cfg: dict | None = None) -> list[tuple[str, str]]:
    """The API takes and returns station-local wall time (America/New_York)"""
    e = (cfg or _cfg())["econet"]
    zone = ZoneInfo(e["tz"])
    start = (now - timedelta(minutes=int(e["recent_min"]))).astimezone(zone).strftime("%Y-%m-%d %H:%M")
    end = now.astimezone(zone).strftime("%Y-%m-%d %H:%M")
    return [("var", ",".join(e["vars"])), ("loc", f"location={e['station']}"), ("obtype", e["obtype"]),
            ("int", e["interval"]), ("start", start), ("end", end), ("output", "json")]


def local_to_utc(text: str, tz: str) -> str:
    """"""
    t = datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo(tz))
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def scrub(data: bytes, secret: str) -> bytes:
    if not secret:
        return data
    for form in {secret, urllib.parse.quote(secret), urllib.parse.quote_plus(secret)}:
        data = data.replace(form.encode(), b"REDACTED")
    return data


def _num(v):
    try:
        return None if v in (None, "", "-", "NaN") else float(v)
    except (TypeError, ValueError):
        return None


def parse_econet(text: str, cfg: dict | None = None) -> list[dict]:
    """Rows {valid_utc, t2m_k, t9m_k} from the CLOUDS JSON. The layout is read defensively:
    any list of records carrying a datetime, a variable name and a value is accepted, so a
    change in nesting doesn't silently drop data; an error status raises."""
    e = (cfg or _cfg())["econet"]
    names = {v: n for v, n in zip(e["vars"], ("t2m_k", "t9m_k"))}
    d = json.loads(text)
    if isinstance(d, dict) and isinstance(d.get("status"), dict) and d["status"].get("status") == "ERROR":
        raise OSError("econet: " + "; ".join(d["status"].get("errors", []))[:300])
    rows: dict[str, dict] = {}

    def visit(node):
        if isinstance(node, dict):
            keys = {k.lower(): k for k in node}
            t = next((node[keys[k]] for k in ("datetime", "date_time", "obtime", "time") if k in keys), None)
            var = next((node[keys[k]] for k in ("var", "variable", "parameter") if k in keys), None)
            val = next((node[keys[k]] for k in ("value", "val") if k in keys), None)
            unit = next((node[keys[k]] for k in ("unit", "units") if k in keys), "F")
            if t and var in names:
                v = None if str(unit).upper() in ("MV", "NA", "QCF") else _num(val)
                rows.setdefault(str(t), {"valid_utc": str(t)})[names[var]] = (
                    None if v is None else round(units.to_si(v, "degC" if str(unit).upper().startswith("C") else "degF", "temperature"), 2))
                return
            for k, v in node.items():
                if k in names and t:          # wide form: {"datetime": ..., "airtemp2m": 41.2}
                    rows.setdefault(str(t), {"valid_utc": str(t)})[names[k]] = (
                        None if _num(v) is None else round(units.to_si(_num(v), "degF", "temperature"), 2))
            for v in node.values():
                visit(v)
        elif isinstance(node, list):
            for v in node:
                visit(v)

    visit(d)
    out = []
    for r in rows.values():
        try:
            r["valid_utc"] = local_to_utc(r["valid_utc"], e["tz"])
        except ValueError:
            pass
        out.append(r)
    return sorted(out, key=lambda r: r["valid_utc"])


def econet(now: datetime | None = None, session: net.Session | None = None, environ=os.environ,
           raw_sink: dict | None = None) -> dict:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    secret = environ.get(ECONET_ENV, "").strip().strip('"').strip("'").strip()
    if not secret:
        raise MissingKey(f"{ECONET_ENV} is not set in this environment")
    cfg = _cfg()
    e = cfg["econet"]
    s = session or net.default()
    url = e["url"] + "?" + urllib.parse.urlencode(econet_params(now, cfg) + [("hash", secret)])
    try:
        raw = s.get(url, cache=False)
    except (net.Throttled, net.BudgetSpent) as exc:
        raise type(exc)(str(exc).replace(secret, "REDACTED")) from None
    except urllib.error.HTTPError as exc:
        # The API answers errors with HTTP 400 and a JSON body naming the bad arguments; that
        # body echoes the URL (and the key), so it is scrubbed before any of it is kept.
        try:
            body = scrub(exc.read() or b"", secret).decode("utf-8", "replace")
            errs = json.loads(body).get("status", {}).get("errors", [])
            detail = "; ".join(str(e) for e in errs)[:300] or body[:200]
        except Exception:  # noqa: BLE001
            detail = ""
        raise OSError(f"HTTP {exc.code}" + (f": {detail}" if detail else "")) from None
    except Exception as exc:  # noqa: BLE001 - never let the URL (with the key) escape
        raise OSError(f"request failed ({type(exc).__name__})") from None
    clean = scrub(raw, secret).decode("utf-8", "replace")
    if raw_sink is not None:
        raw_sink["econet"] = clean[:20000]
    rows = parse_econet(clean, cfg)
    return {"station": e["station"], "lat": e["lat"], "lon": e["lon"], "rows": rows}


# ----- one look, on demand ----------------------------------------------------------------
def check(run: str, now: datetime | None = None, session: net.Session | None = None, root=None) -> dict:
    """Read the stations near K-ville once and keep how many answered."""
    now = now or datetime.now(timezone.utc)
    rec = {"run": run, "checked_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "ok": False}
    try:
        sts = nearby(config.place("kville"), session, now=now)
        rec.update(ok=bool(sts), stations=[st["stid"] for st in sts])
        rec["say"] = f"{len(sts)} stations near K-ville answered"
    except OSError as exc:
        rec["say"] = f"no nearby stations: {exc}"[:300]
    path = (root or config.ROOT) / "ops" / "runs" / "testfire" / f"stations-{run}.json"
    output.atomic_write(path, (json.dumps(rec, indent=1) + "\n").encode())
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.stations")
    ap.add_argument("do", choices=["check"])
    ap.add_argument("--run", required=True)
    rec = check(ap.parse_args(argv).run)
    print(rec["say"])
    return 0 if rec["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
