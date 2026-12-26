"""    title "What each model says", why: one sentence per model for the next `days` local days, e.g.
    "HRRR (12Z): Wed 59/32°F, 0.36 in rain; Thu 41/32°F." and for ensembles the members' middle and
    their share with 1 in of snow: "ECMWF ensemble (06Z, 51 members): Wed 41/26°F (highs 40-42°F), 1 in of snow
    in 94% of members; ...". A plan place starts at the plan's first day.
    rows[]: {model, label, run_utc, days[] {date, high_f, low_f, rain_in, snow_in, p_snow_pct}} (rendered text).

Every number is rendered by bb.units from the SI summaries.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import cards, config, modelcheck, units

LABELS = {"hrrr": "HRRR", "rrfs": "RRFS", "gfs": "GFS", "ecmwf": "ECMWF ensemble", "geps": "Canadian ensemble", "wn2": "WeatherNext 2 (Google)",
          "rtma": "RTMA analysis", "urma": "URMA analysis"}
ORDER = ["hrrr", "rrfs", "gfs", "ecmwf", "geps", "wn2"]
DAYS = 3


def _dow(d: str) -> str:
    return date.fromisoformat(d).strftime("%a")


def _t(k):
    return units.render(k, "temperature")


def _len(m) -> str:
    return units.render(m, "length", 2)


def det_text(days: list[dict]) -> tuple[str, list[dict]]:
    parts, rows = [], []
    for d in days:
        if d.get("high_k") is None or d.get("hours", 24) < 6:
            continue                       # a day the run barely reaches says nothing useful
        s = f"{_dow(d['date'])} {_t(d['high_k'])[:-2]}/{_t(d['low_k'])}"
        if d.get("snow_m") and d["snow_m"] >= 0.00254:
            s += f", {_len(d['snow_m'])} snow"
        elif d.get("precip_m") and d["precip_m"] >= 0.000254:
            s += f", {_len(d['precip_m'])} rain"
        parts.append(s)
        rows.append({"date": d["date"], "high_f": _t(d["high_k"]), "low_f": _t(d["low_k"]),
                     "rain_in": _len(d.get("precip_m")), "snow_in": _len(d.get("snow_m"))})
    return "; ".join(parts), rows


def ens_text(days: list[dict]) -> tuple[str, list[dict]]:
    parts, rows = [], []
    for d in days:
        hi, lo = d.get("high_k"), d.get("low_k")
        if not hi or not lo:
            continue
        s = (f"{_dow(d['date'])} {_t(hi['p50'])[:-2]}/{_t(lo['p50'])} "
             f"(highs {_t(hi['p10'])[:-2]}-{_t(hi['p90'])})")
        if d.get("p_snow"):
            s += f", 1 in of snow in {units.render(d['p_snow'], 'fraction')} of members"
        parts.append(s)
        rows.append({"date": d["date"], "high_f": _t(hi["p50"]), "low_f": _t(lo["p50"]),
                     "p_snow_pct": None if d.get("p_snow") is None else units.render(d["p_snow"], "fraction")})
    return "; ".join(parts), rows


def note(model: str, rec: dict, days: list[dict]) -> str:
    """"""
    if model == "gfs" and rec.get("via") == "noaa_days":
        return " (temperatures are for the model's own ground height)"
    near = any(d.get("p_snow") is not None and d.get("high_k") and d.get("low_k")
               and d["low_k"]["p50"] < 274.15 and d["high_k"]["p50"] > 272.15 for d in days)
    return " (its snow is a rough guess this near freezing)" if model == "wn2" and near else ""


def _behind(model: str, run: datetime, now: datetime) -> bool:
    """A newer run should be out by now (config/modelcheck.yaml cycles + the source's posting lag)."""
    from bb import modelruns
    spec = modelcheck.settings()["models"].get(model) or {}
    if "expect_h" not in spec:
        return False
    exp = modelruns.expected({"cycles": spec.get("cycles", "all"), "expect_h": spec["expect_h"]}, now, 30.0)
    return exp is not None and run < exp


def build(places: list[dict], now: datetime, slot: str, root: Path | None = None,
          updated: str | None = None) -> list[dict]:
    root = root or config.ROOT
    recs = {m: modelcheck.latest(root, m) for m in ORDER}
    out = []
    for p in places:
        lines, rows, runs = [], [], []
        for m in ORDER:
            r = recs.get(m)
            if not r:
                continue
            pl = next((x for x in r.get("places", []) if x.get("id") == p["id"] and x.get("days")), None)
            if pl is None:
                continue
            run = r["run_utc"]
            t_run = cards.parse_utc(run, "run_utc")
            first = now.astimezone(ZoneInfo(p.get("tz") or "America/New_York")).date().isoformat()
            first = max(first, str(p.get("from") or ""))          # a plan place: from its first day
            days = [d for d in pl["days"] if d["date"] >= first][:DAYS]
            ens = m in ("ecmwf", "geps", "wn2")
            text, drows = ens_text(days) if ens else det_text(days)
            if not text:
                continue
            members = f", {days[0].get('members')} members" if ens and days and days[0].get("members") else ""
            old = " (an older run: the newest isn't in yet)" if _behind(m, t_run, now) else ""
            text += note(m, r, days)
            lines.append(f"{LABELS[m]} ({t_run:%H}Z{members}){old}: {text}.")
            rows.append({"model": m, "label": LABELS[m], "run_utc": run, "days": drows})
            runs.append({"model": m, "cycle_utc": run})
        if not lines:
            continue
        payload = {"kind": "models", "title": "What each model says", "place": p["id"],
                   "why": " ".join(lines) + " Reference only: the chances above come from NBM and GEFS.",
                   "rows": rows}
        if updated:
            payload["updated"] = updated
        out.append(cards.validate_card({
            "card_id": f"now/{p['id']}/models", "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
            "stale_after_utc": cards.utc_text(now + timedelta(hours=26)), "desk_version": cards.desk_version(),
            "writer": slot, "model_runs": runs, "payload": payload}))
    return out
