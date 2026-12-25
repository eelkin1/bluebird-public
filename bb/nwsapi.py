"""The NWS's own words for a place, from api.weather.gov (level 3.3).

Three products the quick take cites as "official" (Product Document section 17, Chief charter
step 3): the point forecast (7-day periods), active alerts at the point, and the key messages of
the local Area Forecast Discussion. The API has no key; it asks for a User-Agent, which
`bb.net` sends from `config/http.yaml`.

Parsers are pure functions over the API's JSON, so tests run offline on recorded fixtures.
Temperatures are stored in kelvin and precipitation chances as fractions; the NWS's wording
(short and detailed forecasts, headlines, key messages) is kept verbatim as official text.
"""

from __future__ import annotations

import json
import re

from bb import net, units

API = "https://api.weather.gov"


class NwsError(ValueError):
    pass


def _get(url: str, session: net.Session | None = None) -> dict:
    s = session or net.default()
    try:
        return json.loads(s.get(url, cache=False))
    except json.JSONDecodeError as e:
        raise NwsError(f"not JSON from {url[:80]}") from e


# ----- parsers --------------------------------------------------------------------------
def parse_points(doc: dict) -> dict:
    """The /points answer: forecast URL, WFO and zone for one lat/lon."""
    p = doc.get("properties") or {}
    if not p.get("forecast") or not p.get("cwa"):
        raise NwsError("points: no forecast URL or WFO in the answer")
    return {"wfo": p["cwa"], "forecast_url": p["forecast"], "grid": f"{p.get('gridId')}/{p.get('gridX')},{p.get('gridY')}",
            "zone": (p.get("forecastZone") or "").rsplit("/", 1)[-1] or None}


def parse_forecast(doc: dict) -> dict:
    """The 7-day forecast's periods; temperature to kelvin, chance of precipitation to a fraction."""
    p = doc.get("properties") or {}
    periods = []
    for x in p.get("periods") or []:
        t = x.get("temperature")
        unit = {"F": "degF", "C": "degC"}.get(x.get("temperatureUnit") or "F")
        pop = (x.get("probabilityOfPrecipitation") or {}).get("value")
        periods.append({
            "name": x.get("name"), "start": x.get("startTime"), "end": x.get("endTime"),
            "daytime": bool(x.get("isDaytime")),
            "temperature_k": None if t is None else round(units.to_si(float(t), unit, "temperature"), 2),
            "pop": None if pop is None else round(float(pop) / 100.0, 2),
            "wind": " ".join(v for v in (x.get("windDirection"), x.get("windSpeed")) if v),
            "short": x.get("shortForecast"), "detailed": x.get("detailedForecast"),
        })
    if not periods:
        raise NwsError("forecast: no periods")
    return {"updated": p.get("updateTime"), "generated": p.get("generatedAt"), "periods": periods}


ALERT_FIELDS = ("event", "severity", "urgency", "certainty", "onset", "ends", "expires", "sent",
                "headline", "messageType", "senderName")


def parse_alerts(doc: dict, text: bool = False) -> list[dict]:
    """Active alerts at a point, newest first, with only the fields a card needs; `text` adds the office's own words."""
    if not isinstance(doc.get("features"), list):       # an empty list says "no alerts"; a reply without one says nothing
        raise NwsError("alerts: the reply has no list of alerts")
    out = []
    for f in doc["features"]:
        p = f.get("properties") or {}
        out.append({k: p.get(k) for k in ALERT_FIELDS + (("description", "instruction") if text else ())} | {"id": p.get("id")})
    return sorted(out, key=lambda a: a.get("sent") or "", reverse=True)


_SECTION = re.compile(r"^\.KEY MESSAGES\.\.\.\s*$(.*?)^&&", re.M | re.S)
_ITEM = re.compile(r"^\s*(?:\d+\)|\d\.|[-*])\s+")
_ASOF = re.compile(r"^\s*As of .*\.\.\.\s*$", re.I)


def key_messages(text: str) -> list[str]:
    """The numbered or bulleted items under `.KEY MESSAGES...`, wrapped lines joined.
    Offices differ: Raleigh writes `1) ...`, Boston `- ...`, Gray `1. ...`. No section gives an empty list."""
    m = _SECTION.search(text or "")
    if not m:
        return []
    items: list[str] = []
    for line in m.group(1).splitlines():
        if _ASOF.match(line) or not line.strip():
            continue
        if _ITEM.match(line):
            items.append(_ITEM.sub("", line).strip())
        elif items:
            items[-1] += " " + line.strip()
        else:
            items.append(line.strip())   # an office that writes one paragraph, no markers
    return [re.sub(r"\s+", " ", i).strip() for i in items if i.strip()]


_SECTION_HEAD = re.compile(r"^\.([A-Z][A-Z0-9 /&-]*?)\.\.\.(.*)$", re.M)


def sections(text: str) -> dict[str, str]:
    """The AFD's dot-headed sections (`.SYNOPSIS...`, `.NEAR TERM /THROUGH TONIGHT/...`), each up
    to its `&&` or the next heading, wrapped lines kept. Level 3.4: `bb official --afd`."""
    out: dict[str, str] = {}
    heads = list(_SECTION_HEAD.finditer(text or ""))
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        body = (m.group(2) + text[m.end():end]).split("\n&&", 1)[0]
        name = re.sub(r"\s+", " ", m.group(1)).strip()
        if name not in out:
            out[name] = body.strip()
    return out


def parse_afd(doc: dict, keep_sections: bool = False) -> dict:
    text = doc.get("productText") or ""
    if not text:
        raise NwsError("AFD: empty product")
    out = {"issued": doc.get("issuanceTime"), "office": doc.get("issuingOffice"),
           "key_messages": key_messages(text)}
    if keep_sections:
        out["sections"] = sections(text)
    return out


# ----- fetchers -------------------------------------------------------------------------
def points(lat: float, lon: float, session: net.Session | None = None) -> dict:
    return parse_points(_get(f"{API}/points/{lat:.4f},{lon:.4f}", session))


def forecast(url: str, session: net.Session | None = None) -> dict:
    if not url.startswith(API + "/"):
        raise NwsError("forecast URL is not on api.weather.gov")
    return parse_forecast(_get(url, session))


def alerts(lat: float, lon: float, session: net.Session | None = None, text: bool = False) -> list[dict]:
    return parse_alerts(_get(f"{API}/alerts/active?point={lat:.4f},{lon:.4f}", session), text)


def afd(wfo: str, session: net.Session | None = None, keep_sections: bool = False) -> dict:
    if not re.fullmatch(r"[A-Z]{3}", wfo or ""):
        raise NwsError(f"bad WFO {wfo!r}")
    listing = _get(f"{API}/products/types/AFD/locations/{wfo}", session)
    graph = listing.get("@graph") or []
    if not graph:
        raise NwsError(f"no AFD listed for {wfo}")
    pid = graph[0].get("id") or ""
    if not re.fullmatch(r"[0-9a-f-]{36}", pid):
        raise NwsError("AFD listing: bad product id")
    return parse_afd(_get(f"{API}/products/{pid}", session), keep_sections)
