"""K-ville backtest (level 2.3): the night list and the E_phys truth for each night.

The forecast side (issuance-time features, the calibration fit and scoring) builds on the
table written here. Truth follows addendum 3.1/3.2:

SI units (K) throughout; local times through zoneinfo.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import baserate, climo, config, rtmahist, units

CPS = ("s", "by_2am", "by_6am")


def _cfg() -> dict:
    return config.load("backtest")


def winter_of(d: date) -> int:
    """Winter W runs from July W-1 to June W (a December night belongs to the next year's winter)."""
    return d.year + 1 if d.month >= 7 else d.year


def night_dates(cfg: dict | None = None) -> list[date]:
    n = (cfg or _cfg())["nights"]
    out = []
    if n.get("ranges"):                       # holdout frame: ranges may cross the year boundary
        for w in range(n["first_winter"], n["last_winter"] + 1):
            for (m1, d1), (m2, d2) in n["ranges"]:
                d = date(w - 1 if m1 >= 7 else w, m1, d1)
                last = date(w - 1 if m2 >= 7 else w, m2, d2)
                while d <= last:
                    out.append(d)
                    d += timedelta(days=1)
        return sorted(out)
    for w in range(n["first_winter"], n["last_winter"] + 1):
        m1, d1 = map(int, n["first_mmdd"].split("-"))
        m2, d2 = map(int, n["last_mmdd"].split("-"))
        d, last = date(w, m1, d1), date(w, m2, d2)
        while d <= last:
            out.append(d)
            d += timedelta(days=1)
    return out


def shift_start(night: date, kv: dict | None = None) -> str:
    ss = (kv or config.load("kville"))["grace"]["shift_start"]
    return ss["fri_sat"] if night.weekday() in (4, 5) else ss["sun_thu"]


def checkpoint_utc(night: date, hhmm: str, tz: str, start_h: int = 18) -> datetime:
    """Local clock time hhmm in the night that begins on `night` (after start_h -> same date)."""
    h, m = map(int, hhmm.split(":"))
    d = night if h >= start_h else night + timedelta(days=1)
    return datetime(d.year, d.month, d.day, h, m, tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def checkpoints(night: date, cfg: dict | None = None, kv: dict | None = None) -> dict[str, datetime]:
    cfg = cfg or _cfg()
    tz = config.load("climo")["night"]["tz"]
    out = {}
    for name, hhmm in cfg["checkpoints"].items():
        if hhmm.startswith("shift_start"):
            # "shift_start" or "shift_start+Nh" (level 2.4: q at S + Delta, JC-16)
            extra = hhmm[len("shift_start"):]
            hours = float(extra[1:-1]) if extra else 0.0
            if extra and not (extra.startswith("+") and extra.endswith("h")):
                raise ValueError(f"checkpoint {hhmm!r}: use shift_start or shift_start+Nh")
            out[name] = checkpoint_utc(night, shift_start(night, kv), tz) + timedelta(hours=hours)
        else:
            out[name] = checkpoint_utc(night, hhmm, tz)
    return out


def min_to(series: list[tuple[datetime, float]], start: datetime, end: datetime) -> float | None:
    vals = [v for t, v in series if start <= t <= end and v is not None]
    return min(vals) if vals else None


def label(tmin_k: float | None, w32: float, lines: dict[str, float]) -> float | None:
    if tmin_k is None:
        return None
    return round(w32 * (tmin_k < lines["h32"] - 1e-9) + (1 - w32) * (tmin_k < lines["h31"] - 1e-9), 4)


def week_label(nr: dict) -> int:
    """A night row's week"""
    if nr.get("week") not in (None, ""):
        return int(nr["week"])
    d = date.fromisoformat(nr["night"])
    return 100 + (d - date(int(nr["winter"]) - 1, 12, 1)).days // 7


def lines_k() -> dict[str, float]:
    return {h: units.to_si(f, "degF", "temperature") for h, f in config.load("climo")["base_rates"]["thresholds_f"].items()}


def night_row(night: date, krdu: list[tuple[datetime, float]], rtma: list[tuple[datetime, float]],
              meta: dict, w32: float, cfg: dict | None = None, kv: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    tz = config.load("climo")["night"]["tz"]
    start = checkpoint_utc(night, cfg["window_start"], tz)
    cps = checkpoints(night, cfg, kv)
    L = lines_k()
    row = {"night": night.isoformat(), "winter": winter_of(night), "weekday": night.strftime("%a"),
           "week": meta.get("week"), "type": meta.get("type"), "usable": meta.get("usable", False),
           "s_local": shift_start(night, kv)}
    for c in CPS:
        for src, ser in (("krdu", krdu), ("rtma", rtma)):
            m = min_to(ser, start, cps[c])
            row[f"{src}_min_{c}_k"] = None if m is None else round(m, 2)
            row[f"y_{src}_{c}"] = label(m, w32, L)
    return row


def _krdu_series(rows: list[dict]) -> list[tuple[datetime, float]]:
    return [(climo._t(r), r["t2m_k"]) for r in rows if r["t2m_k"] is not None]


def _rtma_series(rows: list[dict], col: str) -> list[tuple[datetime, float]]:
    return [(datetime.strptime(r["valid_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc), r[col])
            for r in rows if r.get(col) is not None]


def build(cfg: dict | None = None) -> list[dict]:
    cfg = cfg or _cfg()
    ccfg = config.load("climo")
    w32 = float(config.load("kville")["threshold"]["w32"])
    want = set(night_dates(cfg))
    out = []
    for w in range(cfg["nights"]["first_winter"], cfg["nights"]["last_winter"] + 1):
        ns = climo.nights(climo.load_winter(w, ccfg), ccfg)
        rt = _rtma_series(rtmahist.load_winter(w), "t_zip27708_k")
        for d in sorted(x for x in want if winter_of(x) == w):
            n = ns.get(d)
            if n is None:
                meta, kr = {"usable": False}, []
            else:
                rec = baserate.night_record(d, n, ccfg)
                meta, kr = {"week": rec["week"], "type": rec["type"], "usable": rec["usable"]}, _krdu_series(n["rows"])
            out.append(night_row(d, kr, rt, meta, w32, cfg))
    return out


def columns() -> list[str]:
    cols = ["night", "winter", "weekday", "week", "type", "usable", "s_local"]
    for c in CPS:
        cols += [f"krdu_min_{c}_k", f"y_krdu_{c}", f"rtma_min_{c}_k", f"y_rtma_{c}"]
    return cols


def to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, columns(), lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: ("" if r[k] is None else r[k]) for k in columns()})
    return buf.getvalue()


def summary(rows: list[dict]) -> dict:
    used = [r for r in rows if r["usable"]]
    out = {"nights": len(rows), "usable": len(used), "by_winter": {}, "rate": {}}
    for w in sorted({r["winter"] for r in rows}):
        out["by_winter"][str(w)] = sum(1 for r in used if r["winter"] == w)
    for c in CPS:
        for src in ("krdu", "rtma"):
            ys = [r[f"y_{src}_{c}"] for r in used if r[f"y_{src}_{c}"] is not None]
            out["rate"][f"{src}_{c}"] = round(sum(ys) / len(ys), 3) if ys else None
    agree = [(r["y_krdu_s"], r["y_rtma_s"]) for r in used if r["y_krdu_s"] is not None and r["y_rtma_s"] is not None]
    out["krdu_rtma_disagree_s"] = sum(1 for a, b in agree if (a >= 0.5) != (b >= 0.5))
    return out


def write_nights(cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    rows = build(cfg)
    d = config.ROOT / cfg["out_dir"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "nights.csv").write_text(to_csv(rows))
    s = summary(rows)
    (d / "nights_summary.json").write_text(json.dumps(s, indent=1) + "\n")
    return s


def coverage(cfg: dict | None = None) -> dict:
    """Nights with a value, per feature family and winter, from the committed feature files."""
    cfg = cfg or _cfg()
    d = config.ROOT / cfg["out_dir"]
    nights = night_dates(cfg)
    winters = sorted({n.year for n in nights})
    out: dict[str, dict[str, int]] = {}

    def add(name: str, rows: list[dict], col: str):
        have = {r["night"] for r in rows if r.get(col) not in (None, "")}
        out[name] = {str(w): sum(1 for n in nights if winter_of(n) == w and n.isoformat() in have) for w in winters}

    nbm = list(csv.DictReader(open(d / "features_nbm.csv")))
    for iss in ("16:22", "21:34"):
        sel = [r for r in nbm if r["issuance"] == iss and r["point"] == "krdu"]
        add(f"nbm_core {iss}", sel, "core_minmean_by_6am_k")
        add(f"nbm_qmd {iss}", sel, "qmd_tmin_prob_lt273")
    ens_rows = list(csv.DictReader(open(d / "features_ens.csv")))
    for src in ("gefs", "ecmwf"):
        add(f"{src} 16:22", [r for r in ens_rows if r["source"] == src], f"{src}_frac_s")
    truth = list(csv.DictReader(open(d / "nights.csv")))
    add("truth krdu", truth, "y_krdu_s")
    add("truth rtma 27708", truth, "y_rtma_s")
    return {"winters": winters, "nights_per_winter": {str(w): sum(1 for n in nights if winter_of(n) == w) for w in winters},
            "features": out}


def coverage_md(c: dict) -> str:
    ws = c["winters"]
    lines = ["# Backtest feature coverage (nights with a value)", "",
             "| feature | " + " | ".join(str(w) for w in ws) + " |", "|---|" + "---|" * len(ws),
             "| nights | " + " | ".join(str(c["nights_per_winter"][str(w)]) for w in ws) + " |"]
    for name, row in c["features"].items():
        lines.append(f"| {name} | " + " | ".join(str(row[str(w)]) for w in ws) + " |")
    return "\n".join(lines) + "\n"
