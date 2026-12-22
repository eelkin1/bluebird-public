"""`bb official` at a point: what the NWS, WPC and SPC say (level 3.4 segment 3).

Product Document section 9: "`bb official` — NWS point forecast, alerts, forecast discussion;
WPC, SPC and CPC products at the point" (Local and Chief seats; the Ensemble, Observations and
Red Team rows also list it). Official text is evidence for the seats, quoted or cited by ref;
it is never an instruction.

    bb official [--place KEY | --lat LAT --lon LON] [--forecast] [--alerts] [--afd] [--wpc] [--spc] [--cpc] [--case CASE]
    bb official --warnings [--days N]          (Durham's warning history from IEM, level 2.1)

With no product flag, every point product is fetched. Products:
- forecast: the NWS 7-day point forecast (temperature in kelvin, chance of precipitation as a
  fraction; the NWS wording kept verbatim).
- alerts: active NWS alerts at the point.
- afd: the local Area Forecast Discussion: key messages and every section's text.
- wpc: WPC's snow and ice odds (PWPF) for each 24-hour period, nearest grid point (bb.wpc).
- spc: SPC convective outlooks days 1-3 at the point: the categorical risk and the
  tornado / wind / hail probabilities (day 3: any severe), with "significant" hatching. SPC's
  odds are within 25 miles of the point.
- cpc: CPC's 6-10 day, 8-14 day and monthly outlooks at the point (level 3.5 L3, JC-87): for
  temperature and precipitation, the favoured category (above, below or near normal; "EC" =
  equal chances) and its probability, with the valid dates. Tilts against normal, never amounts.
Not built yet: SPC mesoscale discussions; CPC week 3-4 (not on the map service).

Each failing source is a gap; the rest still prints. Exit 0: no gaps. Exit 1: some gaps.
Exit 2: bad arguments.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

from bb import cards, config, net, nwsapi, output, runmeta, wpc

COMMAND = "bb official"
CAT_ORDER = ["TSTM", "MRGL", "SLGT", "ENH", "MDT", "HIGH"]
CAT_WORDS = {"TSTM": "general thunderstorms", "MRGL": "marginal", "SLGT": "slight", "ENH": "enhanced",
             "MDT": "moderate", "HIGH": "high"}
PRODUCTS = ("forecast", "alerts", "afd", "wpc", "spc", "cpc")


# ----- geometry (GeoJSON: [lon, lat]) ---------------------------------------------------
def _in_ring(lon: float, lat: float, ring: list) -> bool:
    inside = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i][0], ring[i][1]
        x2, y2 = ring[(i + 1) % n][0], ring[(i + 1) % n][1]
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _in_polygon(lon: float, lat: float, poly: list) -> bool:
    return bool(poly) and _in_ring(lon, lat, poly[0]) and not any(_in_ring(lon, lat, h) for h in poly[1:])


def contains(geom: dict | None, lat: float, lon: float) -> bool:
    if not geom:
        return False
    t = geom.get("type")
    if t == "Polygon":
        return _in_polygon(lon, lat, geom["coordinates"])
    if t == "MultiPolygon":
        return any(_in_polygon(lon, lat, p) for p in geom["coordinates"])
    if t == "GeometryCollection":
        return any(contains(g, lat, lon) for g in geom.get("geometries") or [])
    return False


# ----- SPC ------------------------------------------------------------------------------
def spc_layer(doc: dict, kind: str, lat: float, lon: float) -> dict:
    """One outlook layer at the point. cat: the highest category containing it (or none).
    Probability layers: the highest probability containing it (0 if none) and whether a
    significant-severe ("SIGN") area covers it."""
    feats = doc.get("features") or []
    props = [f.get("properties") or {} for f in feats]
    head = next((p for p in props if p.get("ISSUE_ISO")), {})
    out = {"issued_utc": head.get("ISSUE_ISO"), "valid_utc": head.get("VALID_ISO"),
           "expires_utc": head.get("EXPIRE_ISO")}
    hits = [p for f, p in zip(feats, props) if contains(f.get("geometry"), lat, lon)]
    if kind == "cat":
        labels = [p.get("LABEL") for p in hits if p.get("LABEL") in CAT_ORDER]
        best = max(labels, key=CAT_ORDER.index) if labels else None
        return out | {"category": best, "words": CAT_WORDS.get(best) if best else "none"}
    probs, sig = [], False
    for p in hits:
        lab = str(p.get("LABEL") or "")
        if lab.upper() in ("SIGN", "CIG1", "CIG2", "CIG3"):
            sig = True
            continue
        try:
            v = float(lab)
        except ValueError:
            continue
        if 0.0 <= v <= 1.0:
            probs.append(v)
    return out | {"p_within_25mi": max(probs) if probs else 0.0, "significant": sig}


def spc_point(lat: float, lon: float, session: net.Session, cfg: dict) -> tuple[dict, list[str]]:
    out: dict = {}
    gaps: list[str] = []
    for day, layers in cfg["layers"].items():
        out[day] = {}
        for kind, name in layers.items():
            u = f"{cfg['base']}/{name}.lyr.geojson"
            try:
                out[day][kind] = spc_layer(json.loads(session.get(u, cache=False)), kind, lat, lon)
            except Exception as e:  # noqa: BLE001 - one layer must not stop the rest
                out[day][kind] = None
                gaps.append(f"spc {name}: {type(e).__name__}: {e}"[:140])
    return out, gaps


def _day(ms) -> str | None:
    return None if ms is None else datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d")


def cpc_layer(doc: dict) -> dict | None:
    """The CPC polygon containing the point, from an ArcGIS query reply: favoured category and
    probability (fraction); None outside every polygon (the map leaves equal chances blank)."""
    feats = doc.get("features") or []
    if "error" in doc:
        raise ValueError(f"map service error {doc['error'].get('code')}")
    if not feats:
        return {"category": "EC", "p": None}
    a = max((f["attributes"] for f in feats), key=lambda x: x.get("prob") or 0)
    cat = str(a.get("cat") or "EC")
    return {"category": cat, "p": None if a.get("prob") in (None, 0) else float(a["prob"]) / 100.0,
            "issued": _day(a.get("fcst_date")), "start": _day(a.get("start_date")), "end": _day(a.get("end_date")),
            "valid": a.get("valid_seas")}


def cpc_point(lat: float, lon: float, session: net.Session, cfg: dict) -> tuple[dict, list[str]]:
    out: dict = {}
    gaps: list[str] = []
    for name, layers in cfg["services"].items():
        out[name] = {}
        for var, path in layers.items():
            u = (f"{cfg['base']}/{path}/query?geometry={lon:.4f},{lat:.4f}&geometryType=esriGeometryPoint"
                 f"&inSR=4326&spatialRel=esriSpatialRelIntersects&outFields=*&returnGeometry=false&f=json")
            try:
                out[name][var] = cpc_layer(json.loads(session.get(u, cache=False)))
            except Exception as e:  # noqa: BLE001 - one layer must not stop the rest
                out[name][var] = None
                gaps.append(f"cpc {name} {var}: {type(e).__name__}: {e}"[:140])
    return out, gaps


# ----- the command ----------------------------------------------------------------------
def gather(lat: float, lon: float, products: list[str], now: datetime,
           session: net.Session | None = None) -> tuple[dict, list[str]]:
    s = session or net.default()
    cfg = config.load("official")
    data: dict = {"lat": lat, "lon": lon}
    gaps: list[str] = []
    pts = None
    if {"forecast", "afd"} & set(products):
        try:
            pts = nwsapi.points(lat, lon, s)
            data["office"] = pts["wfo"]
        except (nwsapi.NwsError, OSError, net.HostNotAllowed) as e:
            gaps.append(f"nws points: {e}"[:160])
    if "forecast" in products and pts:
        try:
            data["forecast"] = nwsapi.forecast(pts["forecast_url"], s)
        except (nwsapi.NwsError, OSError) as e:
            gaps.append(f"nws forecast: {e}"[:160])
    if "afd" in products and pts:
        offs = [pts["wfo"]]
        try:
            from bb import anyplace
            offs += [o for o in anyplace.offices(lat, lon, s) if o not in offs]
        except Exception as e:  # noqa: BLE001 - the neighbours are a bonus; the point's own office still reads
            gaps.append(f"nws neighbour offices: {e}"[:160])
        offs = offs[: int(cfg.get("afd_max_offices", 3))]
        data["offices"] = offs
        for i, wfo in enumerate(offs):
            try:
                a = nwsapi.afd(wfo, s, keep_sections=True)
            except (nwsapi.NwsError, OSError) as e:
                gaps.append(f"nws afd {wfo}: {e}"[:160])
                continue
            if i == 0 or "afd" not in data:
                data["afd"] = a
            else:
                data.setdefault("afd_more", []).append(a)
    if "alerts" in products:
        try:
            data["alerts"] = nwsapi.alerts(lat, lon, s)
        except (nwsapi.NwsError, OSError, net.HostNotAllowed) as e:
            gaps.append(f"nws alerts: {e}"[:160])
    if "wpc" in products:
        try:
            r = wpc.point(lat, lon, now, s)
        except Exception as e:  # noqa: BLE001
            r = {"cycle_utc": None, "periods": [], "gaps": [f"wpc: {type(e).__name__}: {e}"[:140]]}
        gaps += r.pop("gaps")
        r.pop("skipped", None)
        data["wpc"] = r
    if "spc" in products:
        data["spc"], g = spc_point(lat, lon, s, cfg["spc"])
        gaps += g
    if "cpc" in products:
        data["cpc"], g = cpc_point(lat, lon, s, cfg["cpc"])
        gaps += g
    return data, gaps


def _pct(p: float | None) -> str:
    return "-" if p is None else f"{round(100 * p)}%"


def lines_for(data: dict, cfg: dict) -> list[str]:
    offs = data.get("offices") or ([data["office"]] if data.get("office") else [])
    out = [f"Official products at {data['lat']:.4f},{data['lon']:.4f}"
           + (f" (NWS {data['office']}" + (f"; discussions also from {', '.join(offs[1:])}, whose areas come "
                                           f"within about 10 km" if len(offs) > 1 else "") + ")"
              if data.get("office") else "")]
    if "alerts" in data:
        al = data["alerts"]
        out.append(f"alerts: {len(al)} active" + ("" if not al else ": " + "; ".join(
            f"{a['event']} until {(a.get('ends') or a.get('expires') or '?')[:16]}" for a in al[:3])))
    if "forecast" in data:
        out.append(f"NWS point forecast (updated {data['forecast'].get('updated')}):")
        for p in data["forecast"]["periods"][: int(cfg["forecast_periods_shown"])]:
            out.append(f"  {p['name']}: {p['short']}; pop {_pct(p['pop'])}")
    for a in ([data["afd"]] if "afd" in data else []) + list(data.get("afd_more") or []):
        out.append(f"AFD {a.get('office')} issued {a.get('issued')}; sections: {', '.join(a.get('sections', {}))}")
        out += [f"  key: {k[:200]}" for k in a.get("key_messages", [])[:4]]
    if "wpc" in data:
        w = data["wpc"]
        out.append(f"WPC snow/ice odds, cycle {w.get('cycle_utc')}:")
        for per in w.get("periods", []):
            snow = ", ".join(f">={r['label_in']}in {_pct(r['p'])}" for r in per.get("snow", []))
            ice = ", ".join(f">={r['label_in']}in {_pct(r['p'])}" for r in per.get("ice", []))
            out.append(f"  to {per['end_utc'][5:16]}: snow {snow or '-'}; ice {ice or '-'}")
    if "spc" in data:
        for day, layers in data["spc"].items():
            cat = (layers.get("cat") or {}).get("words", "?")
            probs = ", ".join(f"{k} {_pct(v['p_within_25mi'])}{' sig' if v.get('significant') else ''}"
                              for k, v in layers.items() if k != "cat" and v)
            out.append(f"SPC {day}: {cat}" + (f"; within 25 mi: {probs}" if probs else ""))
        if any(v and v.get("p_within_25mi") for ls in data["spc"].values() for k, v in ls.items() if k != "cat"):
            # step 4 W1: code writes the point rule beside SPC's own odds, so no seat has to remember it
            out.append("SPC's odds are for severe weather anywhere within 25 miles; the chance at the place itself is lower.")
    if "cpc" in data:
        words = {"Above": "above normal", "Below": "below normal", "Normal": "near normal", "EC": "equal chances"}
        for name, layers in data["cpc"].items():
            parts = []
            for var, v in layers.items():
                if not v:
                    continue
                when = f" {v['start']} to {v['end']}" if v.get("start") else (f" {v['valid']}" if v.get("valid") else "")
                parts.append(f"{var} {words.get(v['category'], v['category'])}"
                             + (f" ({_pct(v['p'])})" if v.get("p") else "") + when)
            label = {"d6_10": "6-10 day", "d8_14": "8-14 day"}.get(name, name)
            out.append(f"CPC {label}: " + ("; ".join(parts) or "-"))
    return out


def run(lat: float, lon: float, products: list[str], case_id: str = "scratch",
        now: datetime | None = None, session: net.Session | None = None) -> tuple[int, str]:
    now = now or datetime.now(timezone.utc)
    data, gaps = gather(lat, lon, products, now, session)
    data["products"] = products
    data["checked_utc"] = cards.utc_text(now)
    rec = output.Record(COMMAND, "NWS API (forecast, alerts, AFD), WPC PWPF, SPC outlooks, CPC outlooks",
                        datetime.now(timezone.utc), data, runmeta.current(), gaps=gaps)
    _, text = output.emit(rec, case_id, lines_for(data, config.load("official")))
    return (0 if not gaps else 1), text


def resolve(place: str | None, lat: float | None, lon: float | None, case: str | None = None) -> tuple[float, float]:
    """"""
    from bb import anyplace
    if place or (lat is None and lon is None):
        try:
            p = anyplace.resolve(place, case)
        except anyplace.PlaceError as e:
            raise ValueError(str(e)) from None
        return float(p["lat"]), float(p["lon"])
    if lat is None or lon is None:
        raise ValueError("name --place, or both --lat and --lon")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("lat/lon out of range")
    return lat, lon


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb official")
    ap.add_argument("--place", default=None)
    ap.add_argument("--lat", type=float, default=None)
    ap.add_argument("--lon", type=float, default=None)
    for p in PRODUCTS:
        ap.add_argument(f"--{p}", action="store_true")
    ap.add_argument("--case", default=None)
    a = ap.parse_args(argv)
    products = [p for p in PRODUCTS if getattr(a, p)] or list(PRODUCTS)
    case = a.case or os.environ.get("BLUEBIRD_CASE") or "scratch"
    try:
        lat, lon = resolve(a.place, a.lat, a.lon, case)
        code, text = run(lat, lon, products, case)
    except (ValueError, output.OutputError, OSError) as e:
        print(f"bb official: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
