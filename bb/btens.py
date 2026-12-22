"""Issuance-time GEFS and ECMWF ENS members for the K-ville backtest (level 2.3 segment 4).

Uses `bb.ens` unchanged (the live code path): the newest cycle past its availability time at
each issuance (`config/models.yaml` ens.sources.*.availability_h), member values at native
3-hour valid times and in-night period minima, read at KRDU. Nothing is interpolated.
Raw member values go to one CSV per source and winter; features are derived offline.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone

from bb import archive, backtest, config, ens, grib

COLS = ["night", "issuance", "source", "cycle", "member", "kind", "valid_utc", "value"]


def _cfg() -> dict:
    return config.load("backtest")


def window(night: date, cfg: dict | None = None) -> tuple[datetime, datetime]:
    tz = config.load("climo")["night"]["tz"]
    return archive.night_window_utc(night, tz, *(cfg or _cfg())["ens"]["window_local"])


def cycle_at(source: str, night: date, issuance: str) -> datetime | None:
    tz = config.load("climo")["night"]["tz"]
    _, end = window(night)
    return ens.plan_cycle(source, archive.issuance_utc(night, issuance, tz), end)


def night_rows(source: str, night: date, cfg: dict | None = None, pull=ens.pull_grib) -> list[dict]:
    cfg = cfg or _cfg()
    e = cfg["ens"]
    place = config.place(e["point"])
    start, end = window(night, cfg)
    step = int(ens._src(source)["step_h"])
    every = 24 // len(ens._src(source)["cycles"])
    rows = []
    for iss in e["issuances"]:
        c0 = cycle_at(source, night, iss)
        raw, used = None, None
        for k in range(int(e["fallback_runs"]) + 1):
            if c0 is None:
                break
            c = c0 - timedelta(hours=every * k)
            try:
                raw, used = pull(source, c, start, end, place), c
                break
            except (OSError, LookupError, KeyError):
                continue
        if raw is None:
            rows.append({"night": night.isoformat(), "issuance": iss, "source": source,
                         "cycle": c0.strftime("%Y%m%dT%HZ") if c0 else "", "member": "", "kind": "gap",
                         "valid_utc": "", "value": ""})
            continue
        cyc = used.strftime("%Y%m%dT%HZ")
        for mem, series in raw["inst"].items():
            for t, v in series.items():
                rows.append({"night": night.isoformat(), "issuance": iss, "source": source, "cycle": cyc,
                             "member": mem, "kind": "inst", "valid_utc": t, "value": v})
        # period minima, stamped with the window's end (GRIB validity of a min field = its end)
        for mem, series in raw["period_min_end"].items():
            for t, v in series.items():
                rows.append({"night": night.isoformat(), "issuance": iss, "source": source, "cycle": cyc,
                             "member": mem, "kind": "pmin", "valid_utc": t, "value": v})
    return rows


def winter_path(source: str, winter: int, cfg: dict | None = None):
    return config.ROOT / (cfg or _cfg())["ens"]["out_dir"] / f"{source}_{winter}.csv"


def write_winter(source: str, winter: int, rows: list[dict], cfg: dict | None = None):
    p = winter_path(source, winter, cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.DictWriter(buf, COLS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    p.write_text(buf.getvalue())
    return p


def load_winter(source: str, winter: int, cfg: dict | None = None) -> list[dict]:
    with open(winter_path(source, winter, cfg), newline="") as f:
        return [dict(r, value=float(r["value"]) if r["value"] else None) for r in csv.DictReader(f)]


# ----- derived features ------------------------------------------------------------------
def features(rows: list[dict], cfg: dict | None = None, lines: dict | None = None,
             w32: float | None = None) -> list[dict]:
    """One row per (night, source): for each checkpoint c, each member's lowest value up to c
    (instants at native valid times <= c, and period minima whose window ends by c), then the
    share of members below the line (w32 mixture), and the median and spread of member minima.
    Raw shares, no offset and no calibration: the fit (segment 5) decides how they count."""
    import numpy as np

    cfg = cfg or _cfg()
    w32 = float(config.load("kville")["threshold"]["w32"]) if w32 is None else w32
    L = lines or backtest.lines_k()
    groups: dict[tuple, dict] = {}
    cycles: dict[tuple, str] = {}
    for r in rows:
        if r["kind"] == "gap":
            continue
        key = (r["night"], r["source"])
        cycles[key] = r["cycle"]
        t = datetime.strptime(r["valid_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        groups.setdefault(key, {}).setdefault(r["member"], []).append((t, r["value"]))
    out = []
    for (night, src), mems in sorted(groups.items()):
        cps = backtest.checkpoints(date.fromisoformat(night), cfg)
        row = {"night": night, "source": src, "cycle": cycles[(night, src)], "members": len(mems)}
        for c in backtest.CPS:
            mins = np.array([min((v for t, v in s if t <= cps[c]), default=np.nan) for s in mems.values()])
            mins = mins[~np.isnan(mins)]
            if mins.size:
                row[f"{src}_frac_{c}"] = round(float(w32 * (mins < L["h32"] - 1e-9).mean()
                                                     + (1 - w32) * (mins < L["h31"] - 1e-9).mean()), 4)
                row[f"{src}_minp50_{c}_k"] = round(float(np.median(mins)), 2)
                row[f"{src}_minsd_{c}_k"] = round(float(mins.std()), 2)
            else:
                row[f"{src}_frac_{c}"] = row[f"{src}_minp50_{c}_k"] = row[f"{src}_minsd_{c}_k"] = None
        out.append(row)
    return out


def write_features(sources: list[str], winters: list[int], cfg: dict | None = None):
    cfg = cfg or _cfg()
    feats = []
    for s in sources:
        for w in winters:
            if winter_path(s, w, cfg).exists():
                feats += features(load_winter(s, w, cfg), cfg)
    cols = list(dict.fromkeys(k for f in feats for k in f))
    p = config.ROOT / cfg["out_dir"] / "features_ens.csv"
    buf = io.StringIO()
    wr = csv.DictWriter(buf, cols, lineterminator="\n")
    wr.writeheader()
    for f in feats:
        wr.writerow({k: ("" if f.get(k) is None else f[k]) for k in cols})
    p.write_text(buf.getvalue())
    return p, len(feats)
