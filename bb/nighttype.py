"""Night types for the base rates (Product Document section 13), from KRDU reports alone.

A forecaster's first move is to say what kind of night it is. Here that is done after the
fact, from what the airport reported between the night's start and end: sky cover, lowest
cloud base, wind, present weather, temperature, dew point and altimeter. Rules run in the
order set in config; the first that fits names the night. Nights no rule fits are "mixed",
and are kept in the tables rather than forced into a type. Thresholds are config values.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from statistics import mean, median
from zoneinfo import ZoneInfo

from bb import config

TYPES = ["clear_calm", "cold_front", "post_frontal_decoupling", "clouds_arriving",
         "cloudy_damp", "precip_into_dry_air", "mixed"]


def _cfg() -> dict:
    return config.load("climo")


def _t(r: dict) -> datetime:
    return datetime.strptime(r["valid_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _vals(rows, key):
    return [r[key] for r in rows if r.get(key) is not None]


def _avg(rows, key):
    v = _vals(rows, key)
    return mean(v) if v else None


def effective_cover(r: dict, nt: dict) -> float | None:
    c, base = r.get("sky_cover"), r.get("sky_base_m")
    if c is None or base is None or base <= nt["high_cloud_base_m"]:
        return c
    return c * nt["high_cloud_weight"]


def is_precip(wx: str, codes: list[str]) -> bool:
    return any(c in wx for c in codes) if wx else False


def features(rows: list[dict], start: datetime, cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    nt = cfg["night_types"]
    z = ZoneInfo(cfg["night"]["tz"])
    rows = [dict(r, sky_cover=effective_cover(r, nt)) for r in sorted(rows, key=lambda r: r["valid_utc"])]
    s_local = start.astimezone(z)
    split = s_local.replace(hour=nt["early_end_h"], minute=0).astimezone(timezone.utc)
    early = [r for r in rows if _t(r) < split]
    late = [r for r in rows if _t(r) >= split]
    codes = nt["precip_codes"]
    wet = [r for r in rows if is_precip(r.get("wxcodes", ""), codes)]
    onset = _t(wet[0]) if wet else None
    before = [r for r in rows if onset and _t(r) < onset and r["t2m_k"] is not None and r["td2m_k"] is not None]
    temps = _vals(rows, "t2m_k")
    bases = _vals([r for r in rows if (r.get("sky_cover") or 0) >= 0.75], "sky_base_m")
    late_cloudy_hours = {_t(r).replace(minute=0) for r in late if (r.get("sky_cover") or 0) >= nt["clouds_arriving"]["min_late_cover"]}
    return {
        "cover_mean": _avg(rows, "sky_cover"), "cover_early": _avg(early, "sky_cover"),
        "cover_late": _avg(late, "sky_cover"), "late_cloudy_hours": len(late_cloudy_hours),
        "wind_early": _avg(early, "wind_ms"), "wind_late": _avg(late, "wind_ms"),
        "ceiling_median_m": median(bases) if bases else None,
        "any_precip": bool(wet),
        "precip_onset_h": round((onset - start).total_seconds() / 3600, 2) if onset else None,
        "depression_before_onset_k": (before[-1]["t2m_k"] - before[-1]["td2m_k"]) if before else None,
        "temp_range_k": (max(temps) - min(temps)) if temps else None,
        "front": _front(rows, cfg),
    }


def _front(rows: list[dict], cfg: dict) -> bool:
    """A cold front passed during the night: within window_h, the dew point fell by at least
    min_dewpoint_drop_k, the altimeter rose by min_altimeter_rise_pa, and the wind ended up
    from the northwest quadrant at min_wind_ms or more."""
    c = cfg["night_types"]["cold_front"]
    win = timedelta(hours=c["window_h"])
    lo, hi = c["wind_from_deg"]
    good = [r for r in rows if r["td2m_k"] is not None and r.get("altimeter_pa") is not None]
    for i, a in enumerate(good):
        ta = _t(a)
        for b in good[i + 1:]:
            if _t(b) - ta > win:
                break
            d = b.get("wind_dir_deg")
            if (a["td2m_k"] - b["td2m_k"] >= c["min_dewpoint_drop_k"]
                    and b["altimeter_pa"] - a["altimeter_pa"] >= c["min_altimeter_rise_pa"]
                    and d is not None and lo <= d <= hi
                    and (b.get("wind_ms") or 0) >= c["min_wind_ms"]):
                return True
    return False


def _le(v, x):
    return v is not None and v <= x


def _ge(v, x):
    return v is not None and v >= x


def classify(rows: list[dict], start: datetime, cfg: dict | None = None) -> tuple[str, dict]:
    cfg = cfg or _cfg()
    nt = cfg["night_types"]
    f = features(rows, start, cfg)
    tests = {
        "precip_into_dry_air": lambda c: (_ge(f["precip_onset_h"], c["min_dry_hours_before"])
                                          and _ge(f["depression_before_onset_k"], c["min_dewpoint_depression_k"])),
        "cloudy_damp": lambda c: (_ge(f["cover_mean"], c["min_mean_cover"])
                                  and (_le(f["ceiling_median_m"], c["max_ceiling_m"]) or f["any_precip"])
                                  and _le(f["temp_range_k"], c["max_temp_range_k"])),
        "cold_front": lambda c: f["front"],
        "clouds_arriving": lambda c: (_le(f["cover_early"], c["max_early_cover"])
                                      and f["late_cloudy_hours"] >= c["min_late_cloudy_hours"]),
        "post_frontal_decoupling": lambda c: (_ge(f["wind_early"], c["min_early_wind_ms"])
                                              and _le(f["cover_mean"], c["max_mean_cover"])),
        "clear_calm": lambda c: (_le(f["cover_mean"], c["max_mean_cover"])
                                 and _le(f["wind_late"], c["max_late_wind_ms"])),
    }
    for name in nt["order"]:
        if tests[name](nt[name]):
            return name, f
    return "mixed", f
