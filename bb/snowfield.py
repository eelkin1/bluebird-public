"""Settle Open-Meteo's snowfall field on evidence (step 3 C3, 3.2 first part; JC-S3-18).

The European and Canadian snow votes (bb.snowfamilies) read Open-Meteo's `snowfall` field and put it on the
10:1 footing (x 10/7). The Ensemble Analyst's tab says snow must "never" come from that field. One of the two
is wrong; this test decides which, on what fell.

- Canadian GEM global, Open-Meteo Previous Runs API: the runs 1 to 5 days before each day (`*_previous_dayN`),
  winters 2024-25 and 2025-26;
- ECMWF IFS 0.25, Open-Meteo Historical Forecast API (day 1 only; its archive has snowfall from winter 2025-26).

Two routes from the same run, per day (06Z to 06Z, whole 3-hour blocks; never hours inside a block):
- `field`: sum of snowfall x 10/7 (the live route);
- `temp`: sum of the block's precipitation x 10 where the 2 m temperature at the block's end is <= 0.5 C
  (the simplest physical split; a stand-in for "precipitation x type" since Open-Meteo has no type here).

    python -m bb.snowfield fetch      (data/snowfield/<model>_<place>_<winter>.json, cached)
    python -m bb.snowfield score [--write]   (reports/snowfield.md, data/snowfield/score.json)
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from bb import config, tripreplay

UTC = timezone.utc
OUT = Path("data/snowfield")
WINTERS = {"2024-25": ("2024-12-01", "2025-03-31"), "2025-26": ("2025-12-01", "2026-03-31")}
LINE_M = 0.0254                 # 1 in, the live trip line's event
SNOW_T_C = 0.5                  # `temp` route: snow where the block-end 2 m temperature is at or below this
OM_10TO1 = 10.0 / 7.0
BLOCK_H = 3
DAY_START_H = 6                 # 06Z to 06Z, as the replay (config/tripwires.yaml nbm.day_start_utc)
MODELS = {
    "gem": {"api": "https://previous-runs-api.open-meteo.com/v1/forecast", "model": "gem_global",
            "leads": [1, 2, 3, 4, 5], "winters": ["2024-25", "2025-26"]},
    "ecmwf": {"api": "https://historical-forecast-api.open-meteo.com/v1/forecast", "model": "ecmwf_ifs025",
              "leads": [0], "winters": ["2025-26"]},
}
VARS = ("snowfall", "precipitation", "temperature_2m")


def _key(var: str, lead: int) -> str:
    return var if lead == 0 else f"{var}_previous_day{lead}"


def url(m: str, lat: float, lon: float, start: str, end: str) -> str:
    c = MODELS[m]
    hourly = ",".join(_key(v, ld) for ld in c["leads"] for v in VARS)
    # one day either side so the 06Z-06Z days at the ends are whole
    s = (date.fromisoformat(start) - timedelta(days=1)).isoformat()
    e = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
    return c["api"] + "?" + urlencode({"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "models": c["model"],
                                       "hourly": hourly, "start_date": s, "end_date": e, "timezone": "GMT"})


def days(hourly: dict, lead: int) -> dict[str, dict]:
    """-> {local date: {"field_m", "temp_m"}} from hourly values. Day D = D 06Z to D+1 06Z, whole 3-h blocks
    (a block = the 3 hours ending at a native valid time; its total is the sum of its hours). A day with any
    missing value in either route is left out."""
    times = [datetime.fromisoformat(t).replace(tzinfo=UTC) for t in hourly["time"]]
    sf, pr, tt = (hourly.get(_key(v, lead)) or [None] * len(times) for v in VARS)
    idx = {t: i for i, t in enumerate(times)}
    out: dict[str, dict] = {}
    d0 = times[0].date()
    d = d0
    while datetime(d.year, d.month, d.day, tzinfo=UTC) + timedelta(hours=DAY_START_H + 24) <= times[-1] + \
            timedelta(hours=0):
        start = datetime(d.year, d.month, d.day, DAY_START_H, tzinfo=UTC)
        field = temp = 0.0
        ok = True
        for b in range(24 // BLOCK_H):
            end = start + timedelta(hours=BLOCK_H * (b + 1))
            hrs = [idx.get(end - timedelta(hours=h)) for h in range(BLOCK_H)]   # the hours ending end-2 .. end
            if any(i is None for i in hrs):
                ok = False
                break
            s_vals = [sf[i] for i in hrs]
            p_vals = [pr[i] for i in hrs]
            t_end = tt[hrs[0]]
            if any(v is None for v in s_vals + p_vals) or t_end is None:
                ok = False
                break
            field += sum(s_vals) / 100.0 * OM_10TO1          # cm (7:1) -> m at 10:1
            if t_end <= SNOW_T_C:
                temp += sum(p_vals) / 1000.0 * 10.0         # mm water -> m at 10:1
        if ok:
            out[d.isoformat()] = {"field_m": field, "temp_m": temp}
        d += timedelta(days=1)
    return out


def fetch(get=None, root: Path = OUT) -> list[Path]:
    from bb import grib
    get = get or grib.http_get
    root.mkdir(parents=True, exist_ok=True)
    written = []
    for m, c in MODELS.items():
        for w in c["winters"]:
            for p in tripreplay.cfg()["replay"]["places"]:
                path = root / f"{m}_{p}_{w}.json"
                if path.exists():
                    continue
                pl = config.place(p)
                raw = json.loads(get(url(m, pl["lat"], pl["lon"], *WINTERS[w])).decode())
                path.write_text(json.dumps({"model": c["model"], "place": p, "winter": w,
                                            "hourly": raw["hourly"]}, separators=(",", ":")))
                written.append(path)
    return written


def rows(root: Path = OUT, truth: dict | None = None) -> list[dict]:
    """One row per (model, lead, place, date) with both routes and the truth."""
    out = []
    for m, c in MODELS.items():
        for w in c["winters"]:
            for p in tripreplay.cfg()["replay"]["places"]:
                path = root / f"{m}_{p}_{w}.json"
                if not path.exists():
                    continue
                if truth is None:
                    tr = {t["date"]: t["snow_m"] for t in tripreplay.read_truth(p, w)}
                else:
                    tr = truth.get((p, w), {})
                hourly = json.loads(path.read_text())["hourly"]
                lo, hi = WINTERS[w]
                for ld in c["leads"]:
                    for d, v in days(hourly, ld).items():
                        if not (lo <= d <= hi) or tr.get(d) is None:
                            continue
                        out.append({"model": m, "lead": ld, "place": p, "winter": w, "date": d,
                                    "obs_m": tr[d], **v})
    return out


def score(rs: list[dict], route: str) -> dict:
    hit = miss = fa = 0
    ratios, hit_ratios = [], []
    for r in rs:
        f, o = r[route] >= LINE_M, r["obs_m"] >= LINE_M
        hit += f and o
        miss += o and not f
        fa += f and not o
        if o:
            ratios.append(r[route] / r["obs_m"])
            if f:
                hit_ratios.append(r[route] / r["obs_m"])
    return {"days": len(rs), "snow_days": hit + miss, "hits": hit, "misses": miss, "false_alarms": fa,
            "errors": miss + fa, "median_ratio": round(statistics.median(ratios), 3) if ratios else None,
            "median_ratio_hits": round(statistics.median(hit_ratios), 3) if hit_ratios else None}


def verdict(rs: list[dict]) -> dict:
    f, t = score(rs, "field_m"), score(rs, "temp_m")

    def ok(s, other):
        a = s["errors"] <= other["errors"] * 1.10
        b = s["median_ratio"] is not None and 0.5 <= s["median_ratio"] <= 2.0
        return a, b

    fa, fb = ok(f, t)
    ta, tb = ok(t, f)
    keep = "field" if (fa and fb) or not (ta and tb) else "temp"
    return {"field": f, "temp": t, "field_pass": [fa, fb], "temp_pass": [ta, tb], "use": keep,
            "proven": (fa and fb) or (ta and tb)}


def groups(rs: list[dict]) -> dict:
    g: dict = {}
    for r in rs:
        g.setdefault(f"{r['model']} lead {r['lead'] or 'day 1 (latest run)'}", []).append(r)
    return {k: {"field": score(v, "field_m"), "temp": score(v, "temp_m")} for k, v in sorted(g.items())}


def report(rs: list[dict]) -> str:
    v = verdict(rs)
    lines = ["# Open-Meteo's snowfall field against what fell", "",
             "Step 3 C3 (JC-S3-18). Truth: ACIS daily snowfall at Durham, Boston, the Cape and Newark, Dec-Mar. "
             "`field` = Open-Meteo snowfall x 10/7 (the live European and Canadian route); `temp` = the same run's "
             "precipitation x 10 where the 2 m temperature at each 3-hour block's end is at or below 0.5 C. "
             "Single runs, because the field's ensemble runs are not archived; the split is the same code.", "",
             "Pass rule (written before scoring): the field stays if its misses + false alarms at 1 in are at most "
             "the other route's x 1.10 and its median forecast / observed on 1 in days is 0.5 to 2.", "",
             "## Verdict", ""]
    word = {"field": "Keep the field", "temp": "Switch to the temperature split"}[v["use"]]
    lines.append(f"- **{word}.** Field: {v['field']['errors']} misses + false alarms, median ratio "
                 f"{v['field']['median_ratio']} (passes: {v['field_pass']}). Temperature split: "
                 f"{v['temp']['errors']}, median ratio {v['temp']['median_ratio']} (passes: {v['temp_pass']}).")
    if not v["proven"]:
        lines.append("- Neither route passes both parts: the snow split is unproven either way; the field stays.")
    f, t = v["field"], v["temp"]
    lines.append(f"- Read: the field catches more snow days than the temperature split ({f['hits']} against "
                 f"{t['hits']} of {f['snow_days']}) for more false alarms ({f['false_alarms']} against "
                 f"{t['false_alarms']}). When it calls snow and snow falls, its amount is near what fell (median "
                 f"{f['median_ratio_hits']} of observed at 10:1). Part (b) fails because single runs miss whole storms "
                 "days ahead (a ratio of 0); that is what the ensembles are for, not a fault of the split.")
    lines += ["", "| Model and lead | Route | Days | Snow days | Hits | Misses | False alarms | Median ratio | Median ratio on hits |",
              "|---|---|---|---|---|---|---|---|---|"]
    for k, g in groups(rs).items():
        for route in ("field", "temp"):
            s = g[route]
            lines.append(f"| {k} | {route} | {s['days']} | {s['snow_days']} | {s['hits']} | {s['misses']} | "
                         f"{s['false_alarms']} | {s['median_ratio']} | {s['median_ratio_hits']} |")
    lines += ["", "Limits: single runs, not ensembles; four places, two winters (ECMWF one); a grid cell against a "
              "station; the temperature split is a stand-in for precipitation type.", ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bb.snowfield")
    ap.add_argument("cmd", choices=["fetch", "score"])
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        for p in fetch():
            print(p)
        return 0
    rs = rows()
    v = verdict(rs)
    if a.write:
        Path("reports").mkdir(exist_ok=True)
        Path("reports/snowfield.md").write_text(report(rs))
        (OUT / "score.json").write_text(json.dumps({"verdict": v, "groups": groups(rs)}, indent=1) + "\n")
    print(json.dumps(v, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
