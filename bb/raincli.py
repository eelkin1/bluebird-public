"""bb rain PLACE --start T --end T [--dry HOURS]: chance of measurable rain, amounts, dry stretches (level 4.4a segs 6-7)
and the chance of a thunderstorm by 3-hour block (step 4 W1).

NBM's 6-hour buckets (bb.nbmrain) beside the GEFS members' joint odds (bb.snowens, JC-93) and the
dry-window finder (bb.drywin).

Times are ISO; a time without an offset is the place's local time. The record is saved to the case
like every bb result, so a seat cites it by ref. WeatherNext's hourly view is `bb wn3 precip`.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from bb import config, drywin, grib, nbmrain, nbmthunder, output, runmeta, snowens, units

SOURCE = "NOAA National Blend of Models (NBM qmd), AWS open data"


def when(text: str, tz: str) -> datetime:
    t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return (t if t.tzinfo else t.replace(tzinfo=ZoneInfo(tz))).astimezone(timezone.utc)


def _loc(t: str, tz: str) -> str:
    return datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(ZoneInfo(tz)).strftime("%a %d %b %H:%M")


def _dt(t: str) -> datetime:
    return datetime.fromisoformat(t.replace("Z", "+00:00"))


def _pct(p: float) -> str:
    return f"{round(p * 100)}%"


def lines(d: dict) -> list[str]:
    return nbm_lines(d) + thunder_lines(d) + member_lines(d)


def thunder_lines(d: dict) -> list[str]:
    """NBM's chance of a thunderstorm over the window and by 3-hour block (step 4 W1)."""
    t, tz = d.get("thunder"), d["tz"]
    if not t or t.get("p") is None:
        return []
    how = "corrected on two summers of station reports" if t["label"] == "calibrated" else \
        "corrected, but not shown to work for this place and these hours" if t.get("corrected") else "uncalibrated"
    out = [f"chance of a thunderstorm at the place, {_loc(t['start_utc'], tz)} to {_loc(t['end_utc'], tz)}: {_pct(t['p'])} ({how})"]
    if t["p"] >= float(config.load("rain")["thunder"]["show_blocks_from"]) and t.get("blocks"):
        out += output.table(["from", "to", "storm chance"],
                            [[_loc(b["start_utc"], tz), _loc(b["end_utc"], tz), _pct(b["p"])] for b in t["blocks"]])
    return out


def member_lines(d: dict) -> list[str]:
    m, tz = d.get("members"), d["tz"]
    if not m:
        return []
    out = [f"GEFS {m['init_utc'][11:13]}Z members, {_loc(m['used'][0], tz)} to {_loc(m['used'][1], tz)}: "
           f"{m['members_wet']} of {m['members']} get measurable precipitation ({_pct(m['p_any'])}; members carry joint odds; "
           "raw GEFS, which tends to over-count light rain)"]
    if "dry" in m:
        if not m["dry"]:
            out.append(f"no {m['dry_h']:g}-hour stretch of whole 6-hour blocks fits the window")
        else:
            out.append(f"driest {m['dry_h']:g}-hour stretches (whole 6-hour blocks):")
            rows = [[_loc(r["start_utc"], tz), _loc(r["end_utc"], tz), f"{r['members_dry']} of {r['members']}",
                     "" if r.get("nbm_rain_floor") is None else f"at least {_pct(r['nbm_rain_floor'])}"]
                    for r in m["dry"]]
            out += output.table(["from", "to", "members dry", "NBM chance of rain"], rows)
    return out


def nbm_lines(d: dict) -> list[str]:
    s = d.get("summary")
    if not s:
        return [f"NBM rain at {d['place']}: no data"]
    tz = d["tz"]
    out = [f"NBM {d['cycle_utc'][11:13]}Z rain at {d['place']}, {_loc(d['covers'][0], tz)} to {_loc(d['covers'][1], tz)}"
           f" (NBM's own {d['native_step_h']}-hour buckets)"]
    what = "chance of rain or snow (any measurable precipitation, 0.01 in of water or more)"
    if s["exact"]:
        line = f"{what}: {_pct(s['any_rain_lo'])}"
    else:
        line = (f"{what}: between {_pct(s['any_rain_lo'])} and {_pct(s['any_rain_hi'])} "
                f"(NBM gives each bucket's odds, not the joint odds)")
    asked = d.get("asked")
    if asked:
        span = (_dt(d["covers"][1]) - _dt(d["covers"][0])).total_seconds()
        ask = (_dt(asked[1]) - _dt(asked[0])).total_seconds()
        if ask > 0 and span > 1.5 * ask:
            line += f"; NOTE: this covers {span / 3600:.0f} h, more than the {ask / 3600:.0f} h asked"
    out.append(line)
    keys = list(d["buckets"][0]["qpf_m"])
    rows = [[_loc(b["start_utc"], tz), _loc(b["end_utc"], tz), _pct(b["pop"])]
            + [units.render(b["qpf_m"][k], "length") for k in keys] for b in d["buckets"]]
    out += output.table(["from", "to", "chance"] + [f"p{k}" for k in keys], rows)
    out.append(f"sum of bucket medians: {units.render(s['sum_median_m'], 'length')} (a central figure; percentiles don't add)")
    return out


def members(pl: dict, start: datetime, end: datetime, now: datetime, dry_h: float | None,
            nbm_rows: list[dict], pull=snowens.pull) -> tuple[dict | None, list[str]]:
    """GEFS members' joint odds of any rain over the window, and the dry-window finder."""
    c = config.load("rain")
    raw, gaps = pull(pl["lat"], pl["lon"], start, end, now, liquid=True)
    gaps = [g.replace("gefs snow:", "gefs precipitation:") for g in gaps]
    if raw is None or not raw.get("by_bucket_m"):
        return None, gaps
    wet_m = float(c["members"]["wet_m"])
    fs = [int(f) for f in raw["by_bucket_m"]]
    wet, n = drywin.any_rain(raw["by_bucket_m"], fs, wet_m)
    out = {"init_utc": raw["init_utc"], "used": [raw["used_start_utc"], raw["used_end_utc"]],
           "members_wet": wet, "members": n, "p_any": round(wet / n, 4) if n else None, "wet_m": wet_m}
    if dry_h:
        init = datetime.fromisoformat(raw["init_utc"].replace("Z", "+00:00"))
        out["dry_h"] = dry_h
        out["dry"] = drywin.find(raw["by_bucket_m"], init, dry_h, wet_m, show=int(c["dry"]["show"]), nbm=nbm_rows)
    return out, gaps


def data(place_id: str, start: datetime, end: datetime, now: datetime, getter=grib.http_get,
         decode=grib.point_value, dry_h: float | None = None, use_members: bool = True,
         member_pull=snowens.pull, thunder_pull=None) -> dict:
    pl = config.place(place_id.lower())
    r = nbmrain.pull(pl, start, end, now, getter=getter, decode=decode)
    d = {"place": place_id.lower(), "tz": pl["tz"], "asked": [nbmrain._t(start), nbmrain._t(end)], **r}
    if thunder_pull:
        try:
            d["thunder"] = thunder_pull(pl["lat"], pl["lon"], start, end, now)
        except Exception as x:  # noqa: BLE001 - the rain answer stands without it
            d["thunder"] = {"p": None, "gaps": [f"thunder: {type(x).__name__}: {x}"[:140]]}
        d["gaps"] = list(d.get("gaps") or []) + d["thunder"]["gaps"]
    if use_members:
        d["members"], g = members(pl, start, end, now, dry_h, r.get("buckets") or [], member_pull)
        d["gaps"] = list(d.get("gaps") or []) + g
    return d


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb rain")
    ap.add_argument("place")
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--dry", type=float, metavar="HOURS", help="also find the driest stretch this long")
    ap.add_argument("--case")
    a = ap.parse_args(argv)
    case = a.case or os.environ.get("BLUEBIRD_CASE")
    if not case:
        print("bb rain: name --case (or set BLUEBIRD_CASE)", file=sys.stderr)
        return 2
    from bb import anyplace
    try:
        pl = anyplace.resolve(a.place, case)
        a.place, tz = pl["key"], pl["tz"]
    except (KeyError, LookupError, ValueError) as e:
        print(f"bb rain: {e}", file=sys.stderr)
        return 2
    start, end = when(a.start, tz), when(a.end, tz)
    if end <= start:
        print("bb rain: --end must be after --start", file=sys.stderr)
        return 2
    now = datetime.now(timezone.utc)
    if a.dry is not None and not 0 < a.dry <= (end - start).total_seconds() / 3600:
        print("bb rain: --dry must be more than 0 and no longer than the window", file=sys.stderr)
        return 2
    d = data(a.place, start, end, now, dry_h=a.dry, thunder_pull=nbmthunder.timeline)
    init = datetime.fromisoformat(d["cycle_utc"].replace("Z", "+00:00")) if d.get("cycle_utc") else None
    rec = output.Record("bb rain", SOURCE, now, d, runmeta.current(), model_run_utc=init,
                        native_step_h=d.get("native_step_h"), gaps=d.get("gaps") or [])
    try:
        _, text = output.emit(rec, case, lines(d))
    except output.OutputError as e:
        print(f"bb rain: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return 1 if rec.gaps else 0


if __name__ == "__main__":
    sys.exit(main())
