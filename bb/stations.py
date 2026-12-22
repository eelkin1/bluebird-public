"""Local stations near Cameron: Synoptic (public and CWOP stations) and ECONet DURH."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bb import config, net, units

ECONET_ENV = "ECONET_HASH"


class MissingKey(OSError):
    pass


def _cfg() -> dict:
    return config.load("models")["stations"]


# ----- Synoptic -------------------------------------------------------------------------
def synoptic_fields(place: dict, cfg: dict | None = None) -> dict:
    s = (cfg or _cfg())["synoptic"]
    return {"radius": f"{place['lat']},{place['lon']},{s['radius_mi']}", "recent": str(s["recent_min"]),
            "vars": ",".join(s["vars"]), "units": "metric", "obtimezone": "UTC", "output": "json",
            "limit": str(s["max_stations"])}


VAR_KIND = {"air_temp": ("temperature", "degC"), "dew_point_temperature": ("temperature", "degC"),
            "wind_speed": ("speed", "m/s"), "wind_gust": ("speed", "m/s")}


def parse_synoptic(text: str) -> list[dict]:
    d = json.loads(text)
    summary = d.get("SUMMARY", {})
    if int(summary.get("RESPONSE_CODE", 1)) != 1:
        raise OSError(f"synoptic: {summary.get('RESPONSE_MESSAGE', 'error')}"[:200])
    out = []
    for st in d.get("STATION", []):
        obs = st.get("OBSERVATIONS", {})
        times = obs.get("date_time", [])
        series = {}
        for key, vals in obs.items():
            base = key.split("_set_")[0]
            if base not in VAR_KIND or not isinstance(vals, list):
                continue
            kind, unit = VAR_KIND[base]
            name = {"air_temp": "t2m_k", "dew_point_temperature": "td2m_k",
                    "wind_speed": "wind_ms", "wind_gust": "gust_ms"}[base]
            if name in series:   # keep the first sensor set only
                continue
            series[name] = [units.to_si(v, unit, kind) for v in vals]
        rows = []
        for i, t in enumerate(times):
            row = {"valid_utc": t.replace("+0000", "Z") if t.endswith("+0000") else t}
            row.update({k: (None if v[i] is None else round(v[i], 2)) for k, v in series.items() if i < len(v)})
            rows.append(row)
        out.append({"stid": st.get("STID"), "name": st.get("NAME"), "network": st.get("MNET_ID"),
                    "lat": float(st["LATITUDE"]), "lon": float(st["LONGITUDE"]),
                    "elevation_m": units.to_si(float(st["ELEVATION"]), "ft", "length") if st.get("ELEVATION") else None,
                    "distance_mi": st.get("DISTANCE"), "rows": rows})
    return out


def drop_tokens(node):
    """Remove any key that mentions a token before a reply is kept (belt and braces: Synoptic
    replies carry none, but the environment adds one to every request)."""
    if isinstance(node, dict):
        return {k: drop_tokens(v) for k, v in node.items() if "token" not in str(k).lower()}
    if isinstance(node, list):
        return [drop_tokens(v) for v in node]
    return node


def synoptic(place: dict, session: net.Session | None = None, raw_sink: dict | None = None,
             start: datetime | None = None, end: datetime | None = None) -> list[dict]:
    """Recent reports (config recent_min), or the reports between start and end (UTC) when given."""
    s = session or net.default()
    fields = synoptic_fields(place)
    if start is not None and end is not None:
        fields.pop("recent")
        fields.update(start=start.strftime("%Y%m%d%H%M"), end=end.strftime("%Y%m%d%H%M"))
    text = s.post_form(_cfg()["synoptic"]["url"], fields).decode("utf-8")
    if raw_sink is not None:
        raw_sink["synoptic"] = drop_tokens(json.loads(text))
    return parse_synoptic(text)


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
