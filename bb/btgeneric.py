"""Runs the generic p_base code path (`bb.events.from_ens`, `bb.baseline.event_baseline`) on the
backtest nights for the framings and candidates pre-registered in
`ops/prereg/3.2-generic-baseline.md`, and scores Brier and bias against KRDU.

    python -m bb.btgeneric        # writes data/backtest/generic_baseline.json and prints it

Offline: reads only `data/backtest/` (nights.csv, ens/*.csv, features_nbm.csv).
"""

from __future__ import annotations

import copy
import csv
import json
import sys
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import baseline as bl
from bb import config, units

NY = ZoneInfo("America/New_York")
THRESH_K = units.f_to_k(31.5)
FRAMINGS = {"S": None, "2am": time(2, 0), "6am": time(6, 0)}       # None: the night's shift start
PCTS = (5, 10, 25, 50, 75, 90, 95)
STEP_H = {"gefs": 3, "ecmwf": 6}


def _utc(d: date, t: time, next_day: bool) -> datetime:
    local = datetime.combine(d + timedelta(days=1 if next_day else 0), t, NY)
    return local.astimezone(ZoneInfo("UTC"))


def _z(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def event_json(night: str, framing: str, s_local: str) -> dict:
    d = date.fromisoformat(night)
    end_t = FRAMINGS[framing] or time.fromisoformat(s_local)
    return {"id": "E1", "variable": "air_temperature", "statistic": "min",
            "threshold": {"op": "<", "value": THRESH_K, "units": "K"},
            "window": {"start_utc": _z(_utc(d, time(18, 0), False)),
                       "end_utc": _z(_utc(d, end_t, True)), "tz": "America/New_York"},
            "place": {"kind": "station", "name": "KRDU", "station": "KRDU"},
            "verifying_source": "KRDU ASOS", "wording": "generic check"}


def native_step(rec: dict, init: str, default: int) -> int:
    """The step the stored record actually has: the gcd of its valid-time offsets from init, in
    hours. The 2.3 archive kept ECMWF 6-hourly; later pulls (the holdout, config step_h 3) keep
    the native 3-hourly steps. Falls back to `default` for an empty record."""
    from math import gcd
    t0 = datetime.strptime(init, "%Y-%m-%dT%H:%M:%SZ")
    g = 0
    for kind in ("inst", "period_min_end"):
        for series in rec[kind].values():
            for t in series:
                g = gcd(g, int((datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ") - t0).total_seconds() // 3600))
    return g or default


def load_members(root: Path) -> dict[str, list[dict]]:
    """night -> list of bb.ens-shaped pull records (one per source), 16:22 issuance."""
    acc: dict = defaultdict(lambda: defaultdict(lambda: {"inst": defaultdict(dict),
                                                         "period_min_end": defaultdict(dict)}))
    for f in sorted((root / "ens").glob("*.csv")):
        with open(f) as fh:
            for r in csv.DictReader(fh):
                if r["issuance"] != "16:22" or r["value"] == "":
                    continue                  # a missing value stays missing
                rec = acc[r["night"]][r["source"]]
                rec["source"], rec["cycle"] = r["source"], r["cycle"]
                key = "inst" if r["kind"] == "inst" else "period_min_end"
                rec[key][r["member"]][r["valid_utc"]] = float(r["value"])
    out = {}
    for night, by_src in acc.items():
        recs = []
        for src, rec in by_src.items():
            c = rec["cycle"]
            init = datetime.strptime(c, "%Y%m%dT%HZ").strftime("%Y-%m-%dT%H:00:00Z")
            recs.append({"source": src, "native_step_h": native_step(rec, init, STEP_H[src]), "init_utc": init,
                         "inst": {m: dict(v) for m, v in rec["inst"].items()},
                         "period_min_end": {m: dict(v) for m, v in rec["period_min_end"].items()}})
        out[night] = recs
    return out


def load_nbm(root: Path) -> dict[str, dict]:
    """night -> NBM entry (qmd overnight minimum, KRDU, 16:22), window 00Z-18Z of the next day."""
    out = {}
    with open(root / "features_nbm.csv") as fh:
        for r in csv.DictReader(fh):
            if r["issuance"] != "16:22" or r["point"] != "krdu" or not r.get("qmd_tmin_p50"):
                continue
            d = date.fromisoformat(r["night"]) + timedelta(days=1)
            out[r["night"]] = {"product": "NBM qmd overnight minimum",
                               "start_utc": f"{d}T00:00:00Z", "end_utc": f"{d}T18:00:00Z",
                               "pcts": {p: float(r[f"qmd_tmin_p{p}"]) for p in PCTS}}
    return out


def candidates(ev: dict, paths, nbm: dict, cfg: dict) -> dict[str, float | None]:
    out = {}
    for s_h in (0, 1, 3):
        c = copy.deepcopy(cfg)
        c["nbm_window_slack_s"] = c["nbm_window_extend_s"] = s_h * 3600   # as built: symmetric
        out[f"A_slack_{s_h}h"] = bl.event_baseline(ev, paths, nbm, c)["p_base"]
    loose = copy.deepcopy(cfg)
    loose["nbm_window_slack_s"] = loose["nbm_window_extend_s"] = 10 ** 9
    b = bl.event_baseline(ev, paths, None, cfg)
    out["B_members"] = b["p_base"] if b["basis"] == "members" else None
    e = bl.events.parse(ev, cfg)
    out["C_nbm_any_window"] = bl.p_nbm(nbm, e, loose)[0]
    d = bl.event_baseline(ev, paths, nbm, loose)
    out["D_blend_any_window"] = d["p_base"] if d["basis"] == "members+nbm" else None
    return out


def score(rows: list[dict], key: str) -> dict:
    pairs = [(r[key], r["y"]) for r in rows if r.get(key) is not None]
    n = len(pairs)
    if not n:
        return {"n": 0}
    brier = sum((p - y) ** 2 for p, y in pairs) / n
    bias = sum(p for p, _ in pairs) / n - sum(y for _, y in pairs) / n
    return {"n": n, "brier": round(brier, 4), "bias_points": round(100 * bias, 1)}


def run(root: Path | None = None) -> dict:
    root = root or config.ROOT / "data" / "backtest"
    cfg = bl._cfg()
    members, nbm = load_members(root), load_nbm(root)
    with open(root / "nights.csv") as fh:
        nights = [r for r in csv.DictReader(fh) if r["usable"] == "True"]
    out = {"prereg": "ops/prereg/3.2-generic-baseline.md", "framings": {}}
    keys = None
    for fr in FRAMINGS:
        col = {"S": "krdu_min_s_k", "2am": "krdu_min_by_2am_k", "6am": "krdu_min_by_6am_k"}[fr]
        rows = []
        for r in nights:
            n = r["night"]
            if n not in members or n not in nbm or not r[col]:
                continue
            paths = []
            for rec in members[n]:
                paths += bl.events.from_ens(rec, cfg)
            ev = event_json(n, fr, r["s_local"])
            row = candidates(ev, paths, nbm[n], cfg)
            if any(v is None for k, v in row.items() if k in ("B_members", "C_nbm_any_window",
                                                               "D_blend_any_window")):
                continue                  # same nights for every candidate
            row["y"] = 1.0 if float(r[col]) < THRESH_K else 0.0
            rows.append(row)
        keys = [k for k in rows[0] if k != "y"] if rows else []
        out["framings"][fr] = {"nights": len(rows),
                               "base_rate": round(sum(r["y"] for r in rows) / max(len(rows), 1), 3),
                               "scores": {k: score(rows, k) for k in keys},
                               "nbm_used_by_A": {k: sum(abs(r[k] - r["B_members"]) > 1e-12
                                                        for r in rows)
                                                 for k in keys if k.startswith("A_")}}
    return out


def main(argv: list[str] | None = None) -> int:
    res = run()
    path = config.ROOT / "data" / "backtest" / "generic_baseline.json"
    path.write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
