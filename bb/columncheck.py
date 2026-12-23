"""V1 The Column, segment 4: truth checks (Track A2 accuracy rule 4). A scene that fails a check says so.

    PYTHONPATH=. uv run --frozen python -m bb.columncheck SCENE_DIR      # adds `checks` and rewrites the parts
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import io
import json
import math
import re
import sys
from pathlib import Path
from urllib.parse import urlencode

from bb import bufkit, column, columnmodels, columnwhy, grib, obs as station_obs, sounding, units

UTC = dt.timezone.utc
FT = 0.3048
T0 = 273.15


def _t(s: str) -> dt.datetime:
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC)


EMPTY = "nothing to check"


def result(check: str, valid: str, status: str, detail: str, source: str) -> dict:
    return {"check": check, "valid_utc": valid, "status": status, "detail": detail, "source": source}


# ---- 1. ceilometer -------------------------------------------------------------------------------------------

def asos_url(station: str, start: dt.datetime, end: dt.datetime) -> str:
    q = [("station", station.upper().removeprefix("K") if len(station) == 4 else station.upper())]
    for k in ("skyc1", "skyl1", "skyc2", "skyl2", "skyc3", "skyl3", "skyc4", "skyl4"):
        q.append(("data", k))
    q += [("year1", start.year), ("month1", start.month), ("day1", start.day), ("hour1", start.hour),
          ("year2", end.year), ("month2", end.month), ("day2", end.day), ("hour2", end.hour),
          ("tz", "Etc/UTC"), ("format", "onlycomma"), ("latlon", "no"), ("missing", "M"), ("report_type", "3")]
    return "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?" + urlencode(q)


def metar_ceilings(text: str, types: list[str]) -> list[tuple[dt.datetime, float | None]]:
    """(time, lowest ceiling base in m above ground, or None when no ceiling is reported)."""
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        try:
            t = dt.datetime.strptime(row["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
        except (KeyError, ValueError):
            continue
        base = None
        if all(row.get(f"skyc{i}", "M") in ("M", "") for i in range(1, 5)):
            continue
        for i in range(1, 5):
            c, h = row.get(f"skyc{i}", "M"), row.get(f"skyl{i}", "M")
            if c in types and h not in ("M", ""):
                base = float(h) * FT
                break
        out.append((t, base))
    return out


def metar_layers(text: str) -> list[tuple[dt.datetime, list[tuple[str, float | None]]]]:
    """(time, [(amount, base in m above ground)]) for every report that gives the sky."""
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        try:
            t = dt.datetime.strptime(row["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
        except (KeyError, ValueError):
            continue
        ls = [(row.get(f"skyc{i}") or "M", row.get(f"skyl{i}") or "M") for i in range(1, 5)]
        if any(c != "M" for c, _ in ls):
            out.append((t, [(c, None if h == "M" else float(h) * FT) for c, h in ls if c != "M"]))
    return out


def high_cloud(valid: str, layers: list[tuple[str, float | None]], snd: dict, cfg: dict, src: str) -> dict:
    """HRRR's cloud cover above the ceilometers' reach against the observer's report, for one hour."""
    c, top = cfg["checks"]["high_cloud"], float(cfg["checks"]["ceilometer"]["top_m"])
    if any(a in cfg["checks"]["ceilometer"]["ceiling_types"] and (h is None or h <= top) for a, h in layers):
        return result("high_cloud", valid, EMPTY, "lower cloud hides the high cloud from the ground", src)
    lv = [l for l in snd["levels"] if l.get("z_m") is not None]
    up = [l["cloud_frac_pct"] for l in lv if l["z_m"] - lv[0]["z_m"] > top and l.get("cloud_frac_pct") is not None]
    if not up:
        return result("high_cloud", valid, "no data", "the model sounding has no cloud cover up there", src)
    model = max(up)
    seen = [(float(c["amount_pct"].get(a, 0)), a, h) for a, h in layers if h is not None and h > top]
    ob = max(seen, default=(0.0, "", None))
    saw = _saw(ob[1], ob[2]) if ob[2] is not None else "none"
    detail = f"above 12,000 ft: model covers {round(model)}% of the sky, observer reports {saw}"
    if ob[0] == 0 and model < 10:
        return result("high_cloud", valid, EMPTY, "no cloud above 12,000 ft in either", src)
    little, most = float(c["little_pct"]), float(c["most_pct"])
    bad = (model < little and ob[0] >= most) or (ob[0] < little and model >= most)
    return result("high_cloud", valid, "fail" if bad else "pass", detail, src)


def reports_high(st: dict | None, cfg: dict) -> bool:
    return bool(st) and any(s["id"] == st["id"] and s.get("high_cloud") for s in cfg["stations"])


def _saw(amount: str, base_m: float) -> str:
    words = {"FEW": "a few clouds", "SCT": "scattered cloud", "BKN": "mostly cloudy", "OVC": "overcast"}
    return f"{words.get(amount, amount)} at {_m(base_m)}"


def seen_high(scene: dict, now: dt.datetime, cfg: dict, getter=grib.http_get) -> list[dict] | None:
    """What the nearby observer sees above 12,000 ft, for each hour up to now: [{valid_utc, text,
    little: true for a few or scattered}]. It needs no model
    sounding, so it covers the newest hours, which the checks can't reach yet; the page sets it beside a headline that
    has no cloud. None when the reports can't be read or the station doesn't report cloud that high."""
    from zoneinfo import ZoneInfo
    st = (scene.get("flip") or {}).get("station")
    hours = [f["valid_utc"] for f in scene["frames"] if _t(f["valid_utc"]) <= now]
    if not reports_high(st, cfg) or not hours:
        return None
    hour = dt.timedelta(hours=1)
    try:
        text, _ = station_obs.asos_text(asos_url(st["id"], _t(hours[0]) - hour, _t(hours[-1]) + hour), getter, backup=True)
    except (OSError, ValueError):
        return None
    c, top, out = cfg["checks"]["ceilometer"], float(cfg["checks"]["ceilometer"]["top_m"]), []
    reports = metar_layers(text)
    for h in hours:
        near = [(abs((t - _t(h)).total_seconds()), t, ls) for t, ls in reports]
        near = [n for n in near if n[0] <= c["window_min"] * 60]
        if not near:
            continue
        _, at, ls = min(near, key=lambda n: n[0])
        up = [(float(cfg["checks"]["high_cloud"]["amount_pct"].get(a, 0)), a, z) for a, z in ls if z is not None and z > top]
        if up:
            amount, a, z = max(up)
            when = at.astimezone(ZoneInfo(place_tz(scene))).strftime("%I:%M %p %Z").lstrip("0")
            out.append({"valid_utc": h, "text": f"The observer at {st['name']} reported {_saw(a, z)} at {when}.",
                        **({"little": True} if amount < float(cfg["checks"]["high_cloud"]["most_pct"]) else {})})
    return out


def model_ceiling(snd: dict, frac_pct: float) -> float | None:
    """Lowest level (m above the model's ground) whose cloud fraction reaches frac_pct: the model's ceiling."""
    lv = [l for l in snd["levels"] if l.get("z_m") is not None]
    if not lv:
        return None
    z0 = lv[0]["z_m"]
    for l in lv:
        if (l.get("cloud_frac_pct") or 0.0) >= frac_pct:
            return l["z_m"] - z0
    return None


def ceilometer(scene: dict, now: dt.datetime, cfg: dict, getter=grib.http_get) -> list[dict]:
    """The scene's run (HRRR, same cycle) at the flip station's own BUFKIT sounding against that station's METAR:
    the check compares like with like at the airport, not the airport with a spot tens of km away."""
    c = cfg["checks"]["ceilometer"]
    st = (scene.get("flip") or {}).get("station")
    if not st:
        return [result("ceilometer", "", "no data", "no station near the spot", "IEM ASOS")]
    past = [f for f in scene["frames"] if _t(f["valid_utc"]) <= now]
    if not past:
        return []
    start = _t(past[0]["valid_utc"]) - dt.timedelta(hours=1)
    end = _t(past[-1]["valid_utc"]) + dt.timedelta(hours=1)
    cycle = _t(scene["cycle_utc"])
    src = (f"METAR {st['id'].upper()} ({st['name']}, {st['km']} km away), IEM ASOS; model HRRR "
           f"{cycle:%Y-%m-%d %H}Z at {st['id'].upper()} (BUFKIT cloud fraction)")
    try:
        text, source = station_obs.asos_text(asos_url(st["id"], start, end), getter, backup=True)
        src = src.replace("IEM ASOS", source, 1)
        obs = metar_ceilings(text, c["ceiling_types"])
        high = metar_layers(text) if reports_high(st, cfg) else []
        snds = bufkit.parse(getter(sounding.url("hrrr", cycle, station=st["id"]), None).decode("latin-1"))["soundings"]
    except (OSError, ValueError) as e:
        return [result("ceilometer", "", "no data", f"fetch failed: {e}"[:120], src)]
    out = []
    for f in past:
        t = _t(f["valid_utc"])
        near = [(abs((o[0] - t).total_seconds()), o) for o in obs if abs((o[0] - t).total_seconds()) <= c["window_min"] * 60]
        model = [s for s in snds if s["valid_utc"] == t]
        if not near or not model:
            out.append(result("ceilometer", f["valid_utc"], "no data", "no report or no model sounding at this hour", src))
            continue
        seen = [(abs((o[0] - t).total_seconds()), o[1]) for o in high
                if abs((o[0] - t).total_seconds()) <= c["window_min"] * 60]
        if seen:
            out.append(high_cloud(f["valid_utc"], min(seen, key=lambda x: x[0])[1], model[0], cfg, src))
        ob = min(near, key=lambda x: x[0])[1][1]
        sc = model_ceiling(model[0], float(c["ceiling_frac_pct"]))
        top = float(c["top_m"])
        ob_n = None if ob is None or ob > top else ob
        sc_n = None if sc is None or sc > top else sc
        if ob_n is None and sc_n is None:
            out.append(result("ceilometer", f["valid_utc"], EMPTY, "no ceiling below 12,000 ft in either", src))
            continue
        if ob_n is None or sc_n is None:
            out.append(result("ceilometer", f["valid_utc"], "fail", f"model ceiling {_m(sc_n)}, observed {_m(ob_n)}", src))
            continue
        ok = abs(sc_n - ob_n) <= max(float(c["tolerance_m"]), float(c["tolerance_frac"]) * ob_n)
        out.append(result("ceilometer", f["valid_utc"], "pass" if ok else "fail",
                          f"model ceiling {_m(sc_n)}, observed {_m(ob_n)}", src))
    return out


def _m(x: float | None) -> str:
    return "none below 12,000 ft" if x is None else columnwhy._h(x)


# ---- 2. balloon ----------------------------------------------------------------------------------------------

def raob_url(site: str, t: dt.datetime) -> str:
    return f"https://mesonet.agron.iastate.edu/json/raob.py?ts={t:%Y%m%d%H%M}&station={site}"


def parse_raob(text: str) -> list[dict]:
    d = json.loads(text)
    prof = (d.get("profiles") or [{}])[0].get("profile") or []
    return [{"p_hpa": float(r["pres"]), "z_m": float(r["hght"]), "t_k": float(r["tmpc"]) + T0}
            for r in prof if r.get("pres") is not None and r.get("hght") is not None and r.get("tmpc") is not None]


def _at_p(levels: list[dict], p_hpa: float, key: str) -> float | None:
    """Value at a pressure level if the profile has that exact level (mandatory levels are reported exactly)."""
    for l in levels:
        if abs(l["p_hpa"] - p_hpa) < 0.01:
            return l[key]
    return None


def freezing_level(levels: list[dict]) -> float | None:
    """Height (m, above sea level) of the lowest 0 °C crossing, between two adjacent reported levels."""
    lv = sorted(levels, key=lambda l: l["z_m"])
    for a, b in zip(lv, lv[1:]):
        if (a["t_k"] - T0) * (b["t_k"] - T0) <= 0 and a["t_k"] != b["t_k"]:
            return a["z_m"] + (T0 - a["t_k"]) * (b["z_m"] - a["z_m"]) / (b["t_k"] - a["t_k"])
    return None


def crossings(levels: list[dict], above_hpa: float = 500.0) -> list[float]:
    """Heights (m above sea level) of every 0 °C crossing below `above_hpa`, from every reported level (a balloon's
    significant levels included): what decides rain, sleet or freezing rain."""
    lv = sorted((l for l in levels if l["p_hpa"] >= above_hpa), key=lambda l: l["z_m"])
    out = []
    for a, b in zip(lv, lv[1:]):
        if (a["t_k"] - T0) * (b["t_k"] - T0) < 0:
            out.append(a["z_m"] + (T0 - a["t_k"]) * (b["z_m"] - a["z_m"]) / (b["t_k"] - a["t_k"]))
    return out


def warm_nose_peak(levels: list[dict], above_hpa: float = 500.0) -> float | None:
    """Warmest temperature (K) in an above-freezing layer that has below-freezing air under it; None if none."""
    lv = sorted((l for l in levels if l["p_hpa"] >= above_hpa), key=lambda l: l["z_m"])
    seen_cold, peak = False, None
    for l in lv:
        if l["t_k"] <= T0:
            seen_cold = True
            if peak is not None:
                return peak
        elif seen_cold:
            peak = l["t_k"] if peak is None else max(peak, l["t_k"])
    return peak if peak is not None and lv and lv[-1]["t_k"] <= T0 else None


def compare_profiles(model: list[dict], balloon: list[dict], levels_hpa: list[int]) -> dict:
    diffs = []
    for p in levels_hpa:
        a, b = _at_p(model, p, "t_k"), _at_p(balloon, p, "t_k")
        if a is not None and b is not None:
            diffs.append(a - b)
    rms = math.sqrt(sum(d * d for d in diffs) / len(diffs)) if diffs else None
    fm, fb = freezing_level(model), freezing_level(balloon)
    wm, wb = warm_nose_peak(model), warm_nose_peak(balloon)
    return {"rms_k": None if rms is None else round(rms, 2), "n": len(diffs),
            "freezing_model_m": None if fm is None else round(fm), "freezing_balloon_m": None if fb is None else round(fb),
            "crossings_model": len(crossings(model)), "crossings_balloon": len(crossings(balloon)),
            "warm_nose_model_k": None if wm is None else round(wm, 2),
            "warm_nose_balloon_k": None if wb is None else round(wb, 2)}


def bufkit_levels(snd: dict) -> list[dict]:
    return [{"p_hpa": l["pres_pa"] / 100.0, "z_m": l["z_m"], "t_k": l["t_k"]}
            for l in snd["levels"] if l.get("pres_pa") and l.get("t_k") is not None and l.get("z_m") is not None]


def model_at_pressures(snd: dict, levels_hpa: list[int]) -> list[dict]:
    """BUFKIT levels are the model's own (not the mandatory ones): T at a mandatory level from the two model levels
    around it, linear in log-pressure (vertical only, never across time), plus every native level for the freezing
    level."""
    lv = sorted(bufkit_levels(snd), key=lambda l: -l["p_hpa"])
    out = list(lv)
    for p in levels_hpa:
        for a, b in zip(lv, lv[1:]):
            if a["p_hpa"] >= p >= b["p_hpa"] and a["p_hpa"] != b["p_hpa"]:
                w = (math.log(a["p_hpa"]) - math.log(p)) / (math.log(a["p_hpa"]) - math.log(b["p_hpa"]))
                out.append({"p_hpa": float(p), "z_m": a["z_m"] + w * (b["z_m"] - a["z_m"]),
                            "t_k": a["t_k"] + w * (b["t_k"] - a["t_k"])})
                break
    return out


def balloon(scene: dict, now: dt.datetime, cfg: dict, getter=grib.http_get) -> list[dict]:
    c = cfg["checks"]["balloon"]
    lat, lon = scene["spot"]["lat"], scene["spot"]["lon"]
    site = min(c["sites"], key=lambda s: columnmodels.km(lat, lon, s["lat"], s["lon"]))
    dist = columnmodels.km(lat, lon, site["lat"], site["lon"])
    hours = [f for f in scene["frames"] if _t(f["valid_utc"]).hour in (0, 12) and _t(f["valid_utc"]) <= now]
    src = f"balloon {site['id']} ({site['name']}, {round(dist)} km away), IEM RAOB"
    if dist > float(c["max_km"]):
        return [result("balloon", "", "no data", f"no balloon site within {c['max_km']} km", src)]
    cycle = _t(scene["cycle_utc"])
    out = []
    for f in hours:
        t = _t(f["valid_utc"])
        try:
            bl = parse_raob(getter(raob_url(site["id"], t), None).decode())
            text = getter(sounding.url("hrrr", cycle, station=site["bufkit"]), None).decode("latin-1")
        except (OSError, ValueError) as e:
            out.append(result("balloon", f["valid_utc"], "no data", f"fetch failed: {e}"[:120], src))
            continue
        snds = [s for s in bufkit.parse(text)["soundings"] if s["valid_utc"] == t]
        if not bl or not snds:
            out.append(result("balloon", f["valid_utc"], "no data", "no balloon or no model sounding at this hour", src))
            continue
        cmp = compare_profiles(model_at_pressures(snds[0], c["levels_hpa"]), bl, c["levels_hpa"])
        ok = cmp["rms_k"] is not None and cmp["rms_k"] <= float(c["rms_k"])
        fz = cmp["freezing_model_m"], cmp["freezing_balloon_m"]
        if fz[0] is not None and fz[1] is not None:
            ok = ok and abs(fz[0] - fz[1]) <= float(c["freezing_m"])
        elif fz != (None, None):
            ok = False
        # what decides the type: the same number of 32°F crossings, and a warm layer aloft as warm (within warm_nose_k)
        ok = ok and cmp["crossings_model"] == cmp["crossings_balloon"]
        wn = cmp["warm_nose_model_k"], cmp["warm_nose_balloon_k"]
        if wn != (None, None):
            ok = ok and None not in wn and abs(wn[0] - wn[1]) <= float(c.get("warm_nose_k", 1.0))
        nose = "" if wn == (None, None) else (f"; warm layer aloft model {units.render(wn[0], 'temperature') if wn[0] else 'none'}, "
                                              f"balloon {units.render(wn[1], 'temperature') if wn[1] else 'none'}")
        out.append(result("balloon", f["valid_utc"], "pass" if ok else "fail",
                          f"temperature off by {units.render_delta(cmp['rms_k'], sign=False)} on average (RMS, "
                          f"{cmp['n']} levels); freezing level model {units.render(fz[0], 'height')}, balloon "
                          f"{units.render(fz[1], 'height')}; 32°F crossings model {cmp['crossings_model']}, balloon "
                          f"{cmp['crossings_balloon']}{nose}", src + f"; model HRRR {cycle:%Y-%m-%d %H}Z at {site['bufkit']}"))
    return out


# ---- 3. echo top ---------------------------------------------------------------------------------------------

def column_echo_top(frame: dict, cfg: dict, dbz_min: float, offset_db: float = 0.0) -> float | None:
    """Top (m above sea level) of the scene's computed echo at the spot: the highest profile level whose simulated
    reflectivity (bb.look3d_extras, the same formula as the radar layer, with the same shift to HRRR's composite,
    `radar_offset_db`) reaches dbz_min. This checks the drawn radar, not HRRR itself."""
    import numpy as np

    from bb import look3d_extras as X
    rc = cfg["radar"]
    top = None
    for row in frame["column"]["profile"][1:]:
        p_hpa = float(row["level"].split()[0])
        rho = X.air_density(p_hpa, np.array([row["t_k"]]))
        z = X.species_z(rho, np.array([row["rain"]]), rc["rain"]["n0"], rc["rain"]["rho"], False) + \
            X.species_z(rho, np.array([row["snow"]]), rc["snow"]["n0"], rc["snow"]["rho"], True)
        if float(X.dbz(z)[0]) + offset_db >= dbz_min:
            top = row["z_m"]
    return top


def mrms_key(listing_xml: str, t: dt.datetime, window_min: int) -> str | None:
    best = None
    for k in re.findall(r"<Key>([^<]+)</Key>", listing_xml):
        m = re.search(r"_(\d{8}-\d{6})\.grib2\.gz$", k)
        if not m:
            continue
        kt = dt.datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").replace(tzinfo=UTC)
        d = abs((kt - t).total_seconds())
        if d <= window_min * 60 and (best is None or d < best[0]):
            best = (d, k)
    return None if best is None else best[1]


def mrms_value(grib_gz: bytes, lat: float, lon: float) -> float | None:
    """MRMS echo top (km above sea level) at the pixel nearest the spot; None for no echo."""
    import eccodes
    gid = eccodes.codes_new_from_message(gzip.decompress(grib_gz))
    try:
        la1 = eccodes.codes_get(gid, "latitudeOfFirstGridPointInDegrees")
        lo1 = eccodes.codes_get(gid, "longitudeOfFirstGridPointInDegrees")
        di = eccodes.codes_get(gid, "iDirectionIncrementInDegrees")
        dj = eccodes.codes_get(gid, "jDirectionIncrementInDegrees")
        nx = eccodes.codes_get(gid, "Ni")
        i = round(((lon % 360.0) - lo1) / di)
        j = round((la1 - lat) / dj)
        v = eccodes.codes_get_values(gid)[j * nx + i]
    finally:
        eccodes.codes_release(gid)
    return None if v is None or v <= 0 else float(v)


def echo_top(scene: dict, now: dt.datetime, cfg: dict, getter=grib.http_get) -> list[dict]:
    c = cfg["checks"]["echo_top"]
    mcfg = column.merged_config()
    lat, lon = scene["spot"]["lat"], scene["spot"]["lon"]
    out = []
    for f in scene["frames"]:
        t = _t(f["valid_utc"])
        if t > now:
            continue
        base = c["url"].format(ymd=f"{t:%Y%m%d}")
        bucket, prefix = base.split("/", 3)[2], base.split("/", 3)[3]
        src = "MRMS EchoTop_18 (NOAA open data)"
        try:
            listing = getter(f"https://{bucket}/?list-type=2&prefix={prefix}MRMS_EchoTop_18_00.50_{t:%Y%m%d-%H}", None).decode()
            key = mrms_key(listing, t, int(c["window_min"]))
            if key is None:
                out.append(result("echo_top", f["valid_utc"], "no data", "no MRMS file near the hour", src))
                continue
            obs_km = mrms_value(getter(f"https://{bucket}/{key}", None), lat, lon)
        except (OSError, ValueError) as e:
            out.append(result("echo_top", f["valid_utc"], "no data", f"fetch failed: {e}"[:120], src))
            continue
        sc = column_echo_top(f, mcfg, float(c["dbz"]), float(scene.get("radar_offset_db") or 0.0))
        ob = None if obs_km is None else obs_km * 1000.0
        if sc is None and ob is None:
            st, det = EMPTY, "no 18 dBZ echo in either"
        elif sc is None or ob is None:
            st, det = "fail", f"scene top {_top(sc)}, MRMS {_top(ob)}"
        else:
            st = "pass" if abs(sc - ob) <= float(c["tolerance_m"]) else "fail"
            det = f"scene top {_top(sc)}, MRMS {_top(ob)}"
        out.append(result("echo_top", f["valid_utc"], st, det, src))
    return out


def _top(x: float | None) -> str:
    return "no echo" if x is None else units.render(x, "height")


# ---- summary -------------------------------------------------------------------------------------------------

NAMES = {"ceilometer": "cloud base", "high_cloud": "high cloud", "balloon": "temperature profile", "echo_top": "echo top"}


def _local(valid: str, tz: str, day: bool = False) -> str:
    from zoneinfo import ZoneInfo
    t = _t(valid).astimezone(ZoneInfo(tz))
    h = t.strftime("%I %p").lstrip("0").lower().replace(" am", " am").replace(" pm", " pm")
    return (t.strftime("%a ") + h) if day else h


def summary(checks: list[dict], tz: str = "America/New_York") -> dict:
    """"""
    from zoneinfo import ZoneInfo
    by = {}
    for c in checks:
        by.setdefault(c["check"], {"pass": 0, "fail": 0, EMPTY: 0, "no data": 0})[c["status"]] += 1
    fails = [c for c in checks if c["status"] == "fail" and c["check"] != "echo_top"]     # HRRR's own misses
    drawn = [c for c in checks if c["status"] == "fail" and c["check"] == "echo_top"]      # the drawn radar's
    hours = sorted({c["valid_utc"] for c in checks if c["valid_utc"] and c["status"] != "no data"})
    zone = _t(hours[0]).astimezone(ZoneInfo(tz)).strftime("%Z") if hours else ""
    span = ""
    if hours:
        span = (f"hours checked {_local(hours[0], tz, True)} to {_local(hours[-1], tz, True)} {zone}"
                if len(hours) > 1 else f"hour checked {_local(hours[0], tz, True)} {zone}")
    parts = []
    for k, v in by.items():
        n = v["pass"] + v["fail"]
        if n or v[EMPTY]:
            bit = f"{NAMES[k]} {v['pass']} of {n} passed" if n else f"{NAMES[k]}: nothing to check"
            if n and v[EMPTY]:
                bit += f" ({v[EMPTY]} with nothing to check)"
            parts.append(bit)
    if fails:
        first = fails[0]
        line = (f"Where HRRR was wrong: {NAMES[first['check']]} at {_local(first['valid_utc'], tz, True)} {zone} "
                f"({first['detail']})" + (f", and {len(fails) - 1} more" if len(fails) > 1 else "") + ". "
                + ("; ".join(parts) + (f"; {span}" if span else ""))[:1].upper()
                + ("; ".join(parts) + (f"; {span}" if span else ""))[1:] + ".")
    elif parts:
        line = "Checks: " + "; ".join(parts) + (f"; {span}" if span else "") + "."
    else:
        line = "Not checked yet: no observed hours in this scene"
    if drawn:   # the radar layer is computed from HRRR's snow and rain, not HRRR's own radar: say whose miss it is
        d0 = drawn[0]
        line += (f" The drawn radar's echo top is off at {_local(d0['valid_utc'], tz, True)} {zone} ({d0['detail']})"
                 + (f" and {len(drawn) - 1} more hours" if len(drawn) > 1 else "") + ".")
    missing = [NAMES[k] for k, v in by.items() if v["no data"] and not (v["pass"] + v["fail"] + v[EMPTY])]
    if missing and parts:
        line += " Not checked (no data): " + ", ".join(missing) + "."
    wrong = [{"check": NAMES[c["check"]], "when": f"{_local(c['valid_utc'], tz, True)} {zone}", "valid_utc": c["valid_utc"],
              "detail": c["detail"]} for c in fails]
    return {"line": line, "by_check": by, "failed": len(fails), "wrong": wrong, "hours": hours, "tz": tz,
            "drawn_off": len(drawn)}


def place_tz(scene: dict) -> str:
    return (scene.get("spot") or {}).get("tz") or column.load_config().get("tz_default") or "America/New_York"


def run(scene: dict, now: dt.datetime, getter=grib.http_get, mrms_getter=None) -> dict:
    """mrms_getter: MRMS is not yet on config/http.yaml (a shared, guarded file); until it is, builder bakes pass
    grib.raw_get and a run without it records the echo-top check as "no data"."""
    cfg = column.load_config()
    echo = echo_top(scene, now, cfg, mrms_getter) if mrms_getter else \
        [result("echo_top", "", "no data", "MRMS not reachable from runs yet", "MRMS EchoTop_18")]
    checks = ceilometer(scene, now, cfg, getter) + balloon(scene, now, cfg, getter) + echo
    st = (scene.get("flip") or {}).get("station")
    if not reports_high(st, cfg):
        checks.append(result("high_cloud", "", "no data", "no nearby station reports cloud above 12,000 ft", "METAR"))
    scene["checks"] = checks
    scene["checks_summary"] = summary(checks, place_tz(scene)) | {"seen_high": seen_high(scene, now, cfg, getter) or []}
    return scene


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.columncheck")
    ap.add_argument("scene_dir", type=Path)
    ap.add_argument("--raw-mrms", action="store_true", help="builder bakes: fetch MRMS directly (not a run)")
    a = ap.parse_args(argv)
    scene = json.loads((a.scene_dir / "scene.json").read_text())
    run(scene, dt.datetime.now(UTC), mrms_getter=(lambda u, r=None: grib.raw_get(u, r, timeout=60)) if a.raw_mrms else None)
    column.write_parts(scene, a.scene_dir, int(column.load_config()["part_bytes"]))
    print(scene["checks_summary"]["line"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
