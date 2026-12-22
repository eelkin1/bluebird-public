"""Backtest pulls for the nights 3-7 ice and snow paths (fix thread t20261212T124720Z, JC-F1).

Pre-registration: ops/prereg/kville-ice-snow-nights3-7.md (slice I in ops/data_use.md).

- `fetch`: for every 2nd issuance date of a winter (alternating start), the 12Z GEFS run of that
  day (the newest the 16:22 run could use) gives member shares of the ice and snow events for the
  nights at leads 3-7. One call reads each night's buckets once. Rows go to
  `data/kville/icesnow/gefs_<winter>.csv`; a rerun resumes after the last issuance written.
- `outcomes`: KRDU ACIS daily snowfall and IEM ASOS present-weather codes give each night's ice
  and snow outcomes (`data/kville/icesnow/outcomes_<winter>.csv`).

    python -m bb.kvicesnowbt fetch [--winter 2020-21 ...] [--limit N] [--parallel K]
    python -m bb.kvicesnowbt outcomes [--winter ...]
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from bb import archive, backtest, config, ens, grib, kvicesnow, tripreplay

COLS = ["issued", "lead", "night", "cycle", "n", "p_snow_2in", "p_ice_001in", "buckets"]
OCOLS = ["night", "snow_in_day", "snow_in_next", "snow_wx", "ice_wx", "obs", "snow_event", "ice_event"]


def bt() -> dict:
    return kvicesnow.cfg()["backtest"]


def tz() -> str:
    return config.load("climo")["night"]["tz"]


def out_dir() -> Path:
    return config.ROOT / bt()["out_dir"]


def winter_dates(w: str) -> tuple[date, date]:
    a, b = bt()["winters"][w]
    return date.fromisoformat(str(a)), date.fromisoformat(str(b))


def window(night: date) -> tuple[datetime, datetime]:
    """18:00 local to the shift start S (the NBM paths' window)."""
    a = archive.night_window_utc(night, tz(), 18, 6)[0]
    return a, backtest.checkpoint_utc(night, backtest.shift_start(night), tz())


def issuances(w: str) -> list[date]:
    """Every `every_days` days, starting so the first night at the longest lead is the winter's first."""
    start, end = winter_dates(w)
    leads = bt()["leads"]
    d, out = start - timedelta(days=max(leads) - 1), []
    while d + timedelta(days=min(leads) - 1) <= end:
        out.append(d)
        d += timedelta(days=int(bt()["every_days"]))
    return out


def cycle(issued: date) -> datetime:
    return datetime(issued.year, issued.month, issued.day, int(bt()["cycle_utc"]), tzinfo=timezone.utc)


def issuance_rows(issued: date, winter: str, getter=grib.http_get, decode=grib.point_value) -> list[dict]:
    start, end = winter_dates(winter)
    init = cycle(issued)
    nights = [(k, issued + timedelta(days=k - 1)) for k in bt()["leads"]]
    nights = [(k, n) for k, n in nights if start <= n <= end]
    hours_by = {k: kvicesnow.gefs_buckets(init, *window(n)) for k, n in nights}
    allh = sorted({f for h in hours_by.values() for f in h})
    vals = kvicesnow.gefs_pull_hours(init, kvicesnow.gefs_files(allh), config.place(bt()["place"]), getter, decode) if allh else {}
    rows = []
    for k, n in nights:
        sh = kvicesnow.shares(kvicesnow.gefs_events(vals, hours_by[k]))
        rows.append({"issued": issued.isoformat(), "lead": k, "night": n.isoformat(), "cycle": ens.utc_text(init),
                     "n": sh["n"], "p_snow_2in": "" if sh["p_snow_2in"] is None else round(sh["p_snow_2in"], 4),
                     "p_ice_001in": "" if sh["p_ice_001in"] is None else round(sh["p_ice_001in"], 4),
                     "buckets": " ".join(str(f) for f in hours_by[k])})
    return rows


def path(w: str, kind: str = "gefs") -> Path:
    return out_dir() / f"{kind}_{w}.csv"


def fetch(winters: list[str], limit: int | None = None, parallel: int = 1, getter=grib.http_get,
          part: tuple[int, int] | None = None) -> int:
    n = 0
    for w in winters:
        p = path(w) if not part else path(w).with_suffix(f".part{part[0]}.csv")
        done = set()
        if p.exists():
            with open(p) as fh:
                done = {r["issued"] for r in csv.DictReader(fh)}
        todo = [d for d in issuances(w) if d.isoformat() not in done]
        if part:
            k, n_parts = part
            todo = [d for i, d in enumerate(issuances(w)) if i % n_parts == k and d.isoformat() not in done]
        if limit is not None:
            todo = todo[:max(limit - n, 0)]
        with ThreadPoolExecutor(max_workers=max(parallel, 1)) as pool:
            for d, rows in zip(todo, pool.map(lambda d: _rows_or_gap(d, w, getter), todo)):
                new = not p.exists()
                p.parent.mkdir(parents=True, exist_ok=True)
                with open(p, "a", newline="") as fh:
                    wr = csv.DictWriter(fh, fieldnames=COLS)
                    if new:
                        wr.writeheader()
                    wr.writerows(rows)
                n += 1
                print(f"{w} {d} {len(rows)} nights n={rows[0]['n'] if rows else '-'}", flush=True)
    return n


def _rows_or_gap(d: date, w: str, getter) -> list[dict]:
    try:
        return issuance_rows(d, w, getter)
    except OSError as exc:   # a run the archive lacks: one gap row per night, never zeros
        return [{"issued": d.isoformat(), "lead": "", "night": "", "cycle": f"gap: {exc}"[:80], "n": 0,
                 "p_snow_2in": "", "p_ice_001in": "", "buckets": ""}]


# ----- outcomes ------------------------------------------------------------------------------------
SNOW_WX = ("SN", "SG", "PL")
ICE_WX = ("FZRA", "FZDZ")


def asos_url(station: str, start: date, end: date) -> str:
    end1 = end + timedelta(days=2)
    q = [("station", station), ("data", "wxcodes"),
         ("year1", start.year), ("month1", start.month), ("day1", start.day),
         ("year2", end1.year), ("month2", end1.month), ("day2", end1.day),
         ("tz", "Etc/UTC"), ("format", "onlycomma"), ("missing", "empty"), ("trace", "empty")]
    return "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?" + urlencode(q)


def parse_asos_times(text: str) -> list[tuple[datetime, str]]:
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        t = datetime.strptime(row["valid"][:16], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        out.append((t, row.get("wxcodes") or ""))
    return out


def has(wx: str, codes: tuple[str, ...]) -> bool:
    """A present-weather group names the code (SN also matches -SN, +SN, SHSN, BLSN is not snow fall)."""
    for g in wx.split():
        g = g.lstrip("+-").replace("VC", "")
        if g.startswith("BL") or g.startswith("DR"):
            continue
        if any(c in g for c in codes):
            return True
    return False


def outcome_rows(winter: str, getter=grib.http_get) -> list[dict]:
    pl = config.place(bt()["place"])
    start, end = winter_dates(winter)
    acis = tripreplay.parse_acis(getter(tripreplay.acis_url(pl["acis"], start, end + timedelta(days=1)), None).decode())
    obs = parse_asos_times(getter(asos_url(pl["asos"], start, end), None).decode())
    thr = kvicesnow.cfg()["snow_event_m"]
    rows = []
    d = start
    while d <= end:
        a, b = window(d)
        inw = [wx for t, wx in obs if a <= t <= b]
        s0 = (acis.get(d.isoformat()) or {}).get("snow_m")
        s1 = (acis.get((d + timedelta(days=1)).isoformat()) or {}).get("snow_m")
        snow_wx = any(has(w, SNOW_WX) for w in inw)
        ice_wx = any(has(w, ICE_WX) for w in inw)
        big = any(s is not None and s >= thr - 1e-9 for s in (s0, s1))
        rows.append({"night": d.isoformat(),
                     "snow_in_day": "" if s0 is None else round(s0 / tripreplay.IN_TO_M, 1),
                     "snow_in_next": "" if s1 is None else round(s1 / tripreplay.IN_TO_M, 1),
                     "snow_wx": int(snow_wx), "ice_wx": int(ice_wx), "obs": len(inw),
                     "snow_event": "" if not inw else int(big and snow_wx),
                     "ice_event": "" if not inw else int(ice_wx)})
        d += timedelta(days=1)
    return rows


def outcomes(winters: list[str], getter=grib.http_get) -> None:
    for w in winters:
        rows = outcome_rows(w, getter)
        p = path(w, "outcomes")
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", newline="") as fh:
            wr = csv.DictWriter(fh, fieldnames=OCOLS)
            wr.writeheader()
            wr.writerows(rows)
        ev = sum(1 for r in rows if r["snow_event"] == 1), sum(1 for r in rows if r["ice_event"] == 1)
        print(f"{w} nights={len(rows)} snow={ev[0]} ice={ev[1]}", flush=True)


# ----- scoring (prereg section 4 as amended: G1 decides; P1 and G2 reported) ----------------------
def _read(p: Path) -> list[dict]:
    if not p.exists():
        return []
    with open(p) as fh:
        return list(csv.DictReader(fh))


def score(winters: list[str] | None = None, seed: int = 20261212) -> dict:
    import random
    g = kvicesnow.cfg()["backtest"]["guard"]
    winters = winters or list(bt()["winters"])
    fresh = set(bt()["fresh"])
    rows = []
    for w in winters:
        out = {r["night"]: r for r in _read(path(w, "outcomes"))}
        for r in _read(path(w)):
            o = out.get(r["night"])
            if not r["lead"] or o is None:
                continue
            for k in ("snow", "ice"):
                pv = r[f"p_{k}_2in" if k == "snow" else "p_ice_001in"]
                ev = o[f"{k}_event"]
                if pv == "" or ev == "":
                    continue
                rows.append({"winter": w, "night": r["night"], "lead": int(r["lead"]), "path": k,
                             "p": float(pv), "y": int(ev), "fresh": w in fresh})
    rep = {"rows": len(rows), "paths": {}}
    for k in ("snow", "ice"):
        rs = [r for r in rows if r["path"] == k]
        dry = [r["p"] for r in rs if r["y"] == 0]
        lim = g[k]
        mean_dry = sum(dry) / len(dry) if dry else None
        share_hi = sum(1 for p in dry if p >= g["high_p"] - 1e-12) / len(dry) if dry else None
        ok = bool(dry) and mean_dry <= lim["mean_dry_max"] + 1e-12 and share_hi <= g["high_share_max"] + 1e-12
        # P1 (reported): paired Brier difference vs p = 0 on I-fresh, block bootstrap by winter-week
        fr = [r for r in rs if r["fresh"]]
        diff = [r["y"] - (r["y"] - r["p"]) ** 2 for r in fr]          # BS(0) - BS(p) per row (y^2 = y)
        blocks: dict = {}
        for r, d in zip(fr, diff):
            n = date.fromisoformat(r["night"])
            blocks.setdefault((r["winter"], n.isocalendar()[1]), []).append(d)
        keys = sorted(blocks)
        rnd = random.Random(seed)
        boots = []
        for _ in range(2000 if keys else 0):
            pick = [blocks[keys[rnd.randrange(len(keys))]] for _ in keys]
            flat = [x for b in pick for x in b]
            boots.append(sum(flat) / len(flat))
        boots.sort()
        events = [r for r in rs if r["y"] == 1]
        rep["paths"][k] = {
            "guard_pass": ok, "dry_rows": len(dry), "mean_p_dry": None if mean_dry is None else round(mean_dry, 4),
            "share_dry_p_ge_high": None if share_hi is None else round(share_hi, 4),
            "limits": {"mean_dry_max": lim["mean_dry_max"], "high_p": g["high_p"], "high_share_max": g["high_share_max"]},
            "event_rows": len(events), "event_nights": sorted({r["night"] for r in events}),
            "p1_fresh_rows": len(fr), "p1_mean_gain": round(sum(diff) / len(diff), 5) if diff else None,
            "p1_ci90": [round(boots[int(0.05 * len(boots))], 5), round(boots[int(0.95 * len(boots)) - 1], 5)] if boots else None,
            "storm_replay": sorted(({"night": r["night"], "lead": r["lead"], "p": r["p"], "y": r["y"]}
                                    for r in rs if any(abs(date.fromisoformat(r["night"]).toordinal()
                                                           - date.fromisoformat(e["night"]).toordinal()) <= 3 for e in events)),
                                   key=lambda x: (x["night"], x["lead"])),
            "mean_p_by_lead_dry": {str(L): round(sum(r["p"] for r in rs if r["lead"] == L and r["y"] == 0)
                                                 / max(1, sum(1 for r in rs if r["lead"] == L and r["y"] == 0)), 4)
                                   for L in bt()["leads"]},
        }
    rep["kville_nights"] = kville_nights(winters)
    rep["combined"] = combined(winters, float(g["combined_p"]))
    return rep


def combined(winters: list[str], p_min: float) -> dict:
    """Review call 6: the combined ice-or-snow share >= p_min against any snow, sleet or freezing rain
    reported in the window (a weaker event than the paths', so a stricter test of false alarms)."""
    hit = fa = miss = cn = 0
    for w in winters:
        out = {r["night"]: r for r in _read(path(w, "outcomes"))}
        for r in _read(path(w)):
            o = out.get(r["night"])
            if not r["lead"] or o is None or o["snow_event"] == "" or r["p_snow_2in"] == "":
                continue
            p = 1 - (1 - float(r["p_snow_2in"])) * (1 - float(r["p_ice_001in"]))
            wx = o["snow_wx"] == "1" or o["ice_wx"] == "1"
            fired = p >= p_min - 1e-12
            hit += fired and wx
            fa += fired and not wx
            miss += (not fired) and wx
            cn += (not fired) and not wx
    return {"p_min": p_min, "hits": hit, "false_alarms": fa, "misses": miss, "correct_nulls": cn}


def merge_parts(w: str) -> int:
    """Join a winter's .partK files into its csv (sorted by issuance), then delete the parts."""
    parts = sorted(out_dir().glob(f"gefs_{w}.part*.csv"))
    rows = [r for p in parts for r in _read(p)] + _read(path(w))
    rows = sorted({(r["issued"], r["lead"], r["night"]): r for r in rows}.values(), key=lambda r: (r["issued"], r["lead"]))
    with open(path(w), "w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=COLS)
        wr.writeheader()
        wr.writerows(rows)
    for p in parts:
        p.unlink()
    return len(rows)


def kville_nights(winters: list[str]) -> dict:
    """G2, reported: the labelled K-ville nights (2024-26) and the members' ice/snow shares at leads 3-7."""
    lab = config.ROOT / bt()["labels"]
    if not lab.exists():
        return {}
    labels = {r["night_ET"]: r["label_weather_shift"] for r in _read(lab) if r.get("label_weather_shift") in ("0", "1")}
    out = {"0": {"rows": 0, "any_p_ge_0_1": 0}, "1": {"rows": 0, "any_p_ge_0_1": 0}, "graced_with_p": []}
    for w in winters:
        for r in _read(path(w)):
            y = labels.get(r["night"])
            if y is None or not r["lead"]:
                continue
            ps, pi = float(r["p_snow_2in"] or 0), float(r["p_ice_001in"] or 0)
            out[y]["rows"] += 1
            if max(ps, pi) >= 0.1:
                out[y]["any_p_ge_0_1"] += 1
                if y == "1":
                    out["graced_with_p"].append({"night": r["night"], "lead": int(r["lead"]), "p_snow": ps, "p_ice": pi})
    return out


def render_md(rep: dict) -> str:
    """The report, every figure from `rep` (code writes the numbers)."""
    L = ["# K-ville nights 3-7: ice and snow from GEFS members (backtest report)", "",
         "Written by `python -m bb.kvicesnowbt score` from data/kville/icesnow/ (prereg",
         "ops/prereg/kville-ice-snow-nights3-7.md, amendment 1; JC-F1). G1 decides; P1 and G2 are reported.", ""]
    for k, v in rep["paths"].items():
        lim = v["limits"]
        L += [f"## {k}", "",
              f"- **G1 guard: {'PASS' if v['guard_pass'] else 'FAIL'}.** Nights with no {k} event: {v['dry_rows']} rows; "
              f"mean p {v['mean_p_dry']} (limit {lim['mean_dry_max']}); share with p >= {lim['high_p']}: "
              f"{v['share_dry_p_ge_high']} (limit {lim['high_share_max']}).",
              f"- Mean p on dry nights by lead: {v['mean_p_by_lead_dry']}.",
              f"- Event rows: {v['event_rows']} (nights {', '.join(v['event_nights']) or 'none'}).",
              f"- P1 (reported): Brier gain vs p = 0 on I-fresh, {v['p1_fresh_rows']} rows: {v['p1_mean_gain']}, "
              f"90% block bootstrap {v['p1_ci90']}. With no {k} event in a fresh winter, any share above zero scores "
              "worse than zero: a negative P1 there is arithmetic, not evidence of harm.", "",
              "Storm replay (G2): event nights and three nights either side.", "",
              "| night | lead | p | event |", "|---|---|---|---|"]
        L += [f"| {r['night']} | {r['lead']} | {r['p']} | {r['y']} |" for r in v["storm_replay"]]
        L.append("")
    cb = rep.get("combined")
    if cb:
        L += ["## Combined ice-or-snow share against any wintry weather (review call 6; reported)", "",
              f"- Share >= {cb['p_min']}: {cb['hits']} hits, {cb['false_alarms']} false alarms, {cb['misses']} misses, "
              f"{cb['correct_nulls']} correct nulls.", ""]
    k = rep.get("kville_nights") or {}
    if k:
        L += ["## Labelled K-ville nights (2024-26, leads 3-7; reported)", "",
              f"- Graced nights: {k['1']['rows']} rows, {k['1']['any_p_ge_0_1']} with ice or snow share >= 0.1.",
              f"- Tented nights: {k['0']['rows']} rows, {k['0']['any_p_ge_0_1']} with ice or snow share >= 0.1.", ""]
        L += [f"  - {g['night']} lead {g['lead']}: snow {g['p_snow']}, ice {g['p_ice']}" for g in k["graced_with_p"]]
        L.append("")
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.kvicesnowbt", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    fe = sub.add_parser("fetch")
    fe.add_argument("--winter", action="append")
    fe.add_argument("--limit", type=int)
    fe.add_argument("--parallel", type=int, default=1)
    fe.add_argument("--part", help="K/N: only every Nth issuance from the Kth, to its own .partK file")
    oc = sub.add_parser("outcomes")
    oc.add_argument("--winter", action="append")
    sc = sub.add_parser("score")
    sc.add_argument("--out", default="reports/kville_icesnow.json")
    sc.add_argument("--winter", action="append")
    mg = sub.add_parser("merge")
    mg.add_argument("--winter", action="append")
    a = ap.parse_args(argv)
    winters = getattr(a, "winter", None) or list(bt()["winters"])
    if a.cmd == "merge":
        for w in winters:
            print(w, merge_parts(w))
        return 0
    if a.cmd == "score":
        rep = score(winters)
        Path(config.ROOT / a.out).write_text(json.dumps(rep, indent=1) + "\n")
        Path(config.ROOT / a.out).with_suffix(".md").write_text(render_md(rep))
        for k, v in rep["paths"].items():
            print(k, "guard", "PASS" if v["guard_pass"] else "FAIL", v["mean_p_dry"], v["share_dry_p_ge_high"],
                  "events", v["event_rows"], "P1", v["p1_mean_gain"], v["p1_ci90"])
        return 0
    if a.cmd == "fetch":
        part = tuple(int(x) for x in a.part.split("/")) if a.part else None
        fetch(winters, a.limit, a.parallel, part=part)
    else:
        outcomes(winters)
    return 0


if __name__ == "__main__":
    sys.exit(main())
