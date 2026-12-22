"""NWS watches, warnings and advisories for a zone or county, from the IEM VTEC archive.

Winter products (Winter Storm, Ice Storm, Winter Weather, Cold Weather, Wind) are issued for
forecast zones (Durham = NCZ025); convective warnings (Severe Thunderstorm, Tornado) for
counties (Durham = NCC063). Times are UTC as IEM gives them.

When IEM doesn't answer, `events` reads the same products from the Weather Service itself
(api.weather.gov, which keeps about seven days) and rebuilds IEM's one row per event.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
from datetime import date, datetime, timedelta, timezone

from bb import config, grib, net

URL = "https://mesonet.agron.iastate.edu/json/vtec_events_byugc.php"

# Phenomena that matter for K-ville grace (policy triggers: snow, ice, wind, severe, cold).
KVILLE_PHENOMENA = {"WS", "WW", "IS", "BZ", "ZR", "CW", "EC", "WC", "WI", "HW", "SV", "TO", "LE", "FR", "FZ"}


def _ts(s: str | None) -> datetime | None:
    return None if not s else datetime.fromisoformat(s.replace("Z", "+00:00"))


# ----- the backup: the Weather Service's own alerts --------------------------------------
NWS_URL = "https://api.weather.gov/alerts"
NWS_DAYS = 6             # it keeps about 7 days; an older window needs IEM
_VTEC = re.compile(r"/([OTEX])\.([A-Z]{3})\.([A-Z]{4})\.([A-Z]{2})\.([A-Z])\.(\d{4})\.(\d{6}T\d{4}Z)-(\d{6}T\d{4}Z)/")


def _vtime(s: str) -> datetime | None:
    return None if s.startswith("000000") else datetime.strptime(s, "%y%m%dT%H%MZ").replace(tzinfo=timezone.utc)


def nws_events(ugc: str, start: date, end: date, doc: dict) -> list[dict]:
    """IEM's event rows from the Weather Service's alert messages: one row per event (office, product, number),
    known from its first message, with the start and end its latest message gives. Actual messages only."""
    msgs = []
    for f in doc["features"]:
        p = f.get("properties") or {}
        if p.get("status", "Actual") != "Actual" or ugc not in ((p.get("geocode") or {}).get("UGC") or [ugc]):
            continue
        sent = datetime.fromisoformat(p["sent"]).astimezone(timezone.utc)
        for v in (p.get("parameters") or {}).get("VTEC") or []:
            m = _VTEC.search(v)
            if m and m.group(1) == "O":
                msgs.append((sent, m.groups()[1:], p))
    out: dict[tuple, dict] = {}
    for sent, (action, office, phen, sig, num, begin, finish), p in sorted(msgs, key=lambda x: x[0]):
        key = (office, phen, sig, num)
        b, e = _vtime(begin), _vtime(finish)
        ev = out.setdefault(key, {
            "ugc": ugc, "wfo": office[1:], "phenomena": phen, "significance": sig, "name": p.get("event"),
            "eventid": int(num), "issue_utc": b or sent, "expire_utc": e, "product_id": None,
            "product_utc": sent, "source": "api.weather.gov"})
        if action in ("CAN", "UPG"):          # ended early, or replaced by a higher product, at this message
            ev["expire_utc"] = sent
        else:
            ev["issue_utc"] = b or ev["issue_utc"]
            ev["expire_utc"] = e or ev["expire_utc"]
    lo = datetime(start.year, start.month, start.day, tzinfo=timezone.utc)
    hi = datetime(end.year, end.month, end.day, tzinfo=timezone.utc)
    return [ev for ev in out.values() if ev["product_utc"] < hi and (ev["expire_utc"] is None or ev["expire_utc"] > lo)]


def events(ugc: str, start: date, end: date, getter=grib.http_get, today: date | None = None,
           notes: list[str] | None = None, backup: bool | None = None) -> list[dict]:
    """Events for a zone or county, from IEM. `backup` lets api.weather.gov answer when IEM doesn't (None: config
    models vtec.backup_default); `notes`, when given, gets a line if it did."""
    if backup is None:
        backup = bool(config.load("models")["vtec"]["backup_default"])
    if not backup:
        return iem_events(ugc, start, end, net.insist if getter is grib.http_get else getter)
    try:
        return iem_events(ugc, start, end, getter)
    except OSError as exc:
        if isinstance(exc, urllib.error.HTTPError) and exc.code < 500:
            raise
        if start < (today or datetime.now(timezone.utc).date()) - timedelta(days=NWS_DAYS):
            raise
        try:
            doc = json.loads(getter(f"{NWS_URL}?zone={ugc}&limit=500", None))
            evts = nws_events(ugc, start, end, doc)
        except (OSError, ValueError, KeyError, TypeError):
            raise exc from None
        if notes is not None:
            notes.append(f"nothing from Iowa State: {ugc} warnings are from api.weather.gov")
        return evts


def iem_events(ugc: str, start: date, end: date, getter=grib.http_get) -> list[dict]:
    """IEM cuts its list at the event's start, so it is asked `ahead_days` further, and `end` is held against when
    each was issued"""
    until = end + timedelta(days=int(config.load("models")["vtec"]["ahead_days"]))
    hi = datetime(end.year, end.month, end.day, tzinfo=timezone.utc)
    q = urllib.parse.urlencode({"ugc": ugc, "sdate": start.isoformat(), "edate": until.isoformat()})
    data = json.loads(getter(f"{URL}?{q}", None))
    out = []
    for e in data.get("events", []):
        out.append({
            "ugc": e["ugc"], "wfo": e["wfo"], "phenomena": e["phenomena"],
            "significance": e["significance"], "name": e["name"], "eventid": e["eventid"],
            "issue_utc": _ts(e.get("issue")), "expire_utc": _ts(e.get("expire")),
            "product_id": e.get("product_id"),
            # IEM's `issue` is when the event starts; the product was issued at the time in
            # the first 12 digits of product_id (UTC). That is when the warning became known.
            "product_utc": _product_utc(e.get("product_id")),
        })
    return [e for e in out if (e["product_utc"] or e["issue_utc"] or hi) < hi]


def _product_utc(pid):
    from datetime import datetime, timezone
    if not pid or len(pid) < 12 or not pid[:12].isdigit():
        return None
    return datetime.strptime(pid[:12], "%Y%m%d%H%M").replace(tzinfo=timezone.utc)


def kville_relevant(evts: list[dict]) -> list[dict]:
    return [e for e in evts if e["phenomena"] in KVILLE_PHENOMENA]
