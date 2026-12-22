"""Past-season checks on the 58 labelled K-ville nights (addendum section 5, analyses 2 and 3)."""

from __future__ import annotations

import csv
import json
from datetime import date, datetime, timedelta, timezone
from statistics import mean
from zoneinfo import ZoneInfo

from bb import climo, config, rtmahist, units


def _cfg() -> dict:
    return config.load("climo")


def _et(s: str) -> datetime | None:
    if not s:
        return None
    return datetime.strptime(s[:16], "%Y-%m-%d %H:%M")


def shift_start(night: date, hhmm: str) -> datetime:
    """S is always after midnight (01:00 or 02:30): the next calendar day, local naive."""
    h, m = map(int, hhmm.split(":"))
    nxt = night + timedelta(days=1)
    return datetime(nxt.year, nxt.month, nxt.day, h, m)


def load_events(cfg: dict) -> list[dict]:
    hc = cfg["history_checks"]
    out = []
    for p in hc["events"]:
        with open(config.ROOT / p, newline="") as f:
            for r in csv.DictReader(f):
                if r["event_type"] not in ("weather_grace", "night_grace"):
                    continue
                if r["posted_ET"][:16] in hc["programmed_posts"]:
                    continue
                a, b = _et(r["grace_start_ET"]), _et(r["grace_until_ET"])
                if a and b:
                    out.append({"start": a, "until": b, "related": r["weather_related"],
                                "confidence": r["confidence"], "reason": r["stated_reason"],
                                "posted": r["posted_ET"][:16]})
    return out


def covering(events: list[dict], s: datetime) -> list[dict]:
    return [e for e in events if e["start"] <= s < e["until"]]


def _local_to_utc(dt: datetime, tz: str) -> datetime:
    return dt.replace(tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def night_facts(lab: dict, krdu_rows: list[dict], rtma_rows: list[dict], events: list[dict],
                cli: dict[str, dict], types: dict[str, str], cfg: dict) -> dict:
    tz = cfg["night"]["tz"]
    hc = cfg["history_checks"]
    d = date.fromisoformat(lab["night_ET"])
    s_local = shift_start(d, lab["shift_start"])
    a, b = climo.night_bounds(d, cfg)
    s = _local_to_utc(s_local, tz)
    to_s = [r["t2m_k"] for r in krdu_rows if r["t2m_k"] is not None and a <= climo._t(r) <= s]
    night = [r for r in krdu_rows if a <= climo._t(r) < b]
    rt = [r["t_zip27708_k"] for r in rtma_rows if r["t_zip27708_k"] is not None
          and a <= rtmahist_ts(r) <= s]
    cov = covering(events, s_local)
    wx = " ".join(r.get("wxcodes", "") for r in night)
    ice = sorted({c for c in hc["ice_codes"] if c in wx})
    snow_days = [cli.get(x.isoformat(), {}) for x in (d, d + timedelta(days=1))]
    label = lab["label_weather_shift"]
    return {
        "night": d.isoformat(), "season": lab["season"], "weekday": lab["weekday"],
        "shift_start": lab["shift_start"], "label": None if label == "NA" else int(label),
        "type": types.get(d.isoformat(), "unknown"),
        "krdu_min_to_s_k": min(to_s) if to_s else None,
        "krdu_min_night_k": min((r["t2m_k"] for r in night if r["t2m_k"] is not None), default=None),
        "rtma_min_to_s_k": min(rt) if rt else None,
        "unstated": bool(cov) and all(e["related"] == "unknown" for e in cov),
        "low_confidence": any(e["confidence"] == "low" for e in cov),
        "snow_reason": any("snow" in e["reason"].lower() for e in cov),
        "snow_m": sum((x.get("snow_m") or 0.0) for x in snow_days),
        "snowdepth_max_m": max(((x.get("snowdepth_m") or 0.0) for x in snow_days), default=0.0),
        "ice_codes": ",".join(ice),
        "reasons": " | ".join(sorted({e["reason"][:60] for e in cov})),
    }


def rtmahist_ts(r: dict) -> datetime:
    return datetime.strptime(r["valid_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def separation(facts: list[dict], key: str) -> dict:
    g = [f[key] for f in facts if f["label"] == 1 and f[key] is not None]
    t = [f[key] for f in facts if f["label"] == 0 and f[key] is not None]
    if not g or not t:
        return {"graced": len(g), "tented": len(t)}
    warmest_g, coldest_t = max(g), min(t)
    return {"graced": len(g), "tented": len(t), "graced_mean_k": mean(g), "tented_mean_k": mean(t),
            "warmest_graced_k": warmest_g, "coldest_tented_k": coldest_t,
            "overlap": warmest_g >= coldest_t,
            "graced_above_coldest_tented": sum(1 for x in g if x >= coldest_t),
            "tented_below_warmest_graced": sum(1 for x in t if x <= warmest_g)}


def reconciliation(cfg: dict) -> dict:
    path = config.ROOT / cfg["base_rates"]["out_dir"] / "krdu_nights.csv"
    with open(path, newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["usable"] == "True" and r["week"] != "" and r["tmin_k"]]
    line = units.f_to_k(cfg["base_rates"]["thresholds_f"]["h32"])
    by: dict[int, list[float]] = {}
    for r in rows:
        by.setdefault(int(r["winter"]), []).append(float(r["tmin_k"]))
    table = {w: {"nights": len(v), "freezing": sum(1 for x in v if x < line), "mean_low_k": mean(v)}
             for w, v in by.items()}
    order_f = sorted(table, key=lambda w: -table[w]["freezing"] / table[w]["nights"])
    order_m = sorted(table, key=lambda w: table[w]["mean_low_k"])
    allv = [x for v in by.values() for x in v]
    out = {"winters": len(table), "all": {"freezing_share": sum(1 for x in allv if x < line) / len(allv),
                                         "mean_low_k": mean(allv)}, "seasons": {}}
    for w in (2025, 2026):
        if w in table:
            out["seasons"][w] = dict(table[w], rank_freezing=order_f.index(w) + 1,
                                     rank_mean_low=order_m.index(w) + 1)
    return out


def build(cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    hc = cfg["history_checks"]
    with open(config.ROOT / hc["labels"], newline="") as f:
        labels = list(csv.DictReader(f))
    events = load_events(cfg)
    with open(config.ROOT / cfg["base_rates"]["out_dir"] / "krdu_nights.csv", newline="") as f:
        types = {r["night"]: r["type"] for r in csv.DictReader(f)}
    facts = []
    for w in sorted({int(l["night_ET"][:4]) for l in labels}):
        krdu = climo.load_winter(w, cfg)
        rt = rtmahist.load_winter(w, cfg)
        cli = climo.load_cli(w, cfg)
        for lab in labels:
            if int(lab["night_ET"][:4]) == w:
                facts.append(night_facts(lab, krdu, rt, events, cli, types, cfg))
    hi = [f for f in facts if not f["low_confidence"]]
    return {
        "nights": len(facts), "observable": sum(1 for f in facts if f["label"] is not None),
        "graced": sum(1 for f in facts if f["label"] == 1), "tented": sum(1 for f in facts if f["label"] == 0),
        "separation": {k: separation(facts, k) for k in ("krdu_min_to_s_k", "rtma_min_to_s_k", "krdu_min_night_k")},
        "separation_without_low_conf": {k: separation(hi, k) for k in ("krdu_min_to_s_k", "rtma_min_to_s_k")},
        "low_confidence_nights": [f["night"] for f in facts if f["low_confidence"]],
        "unstated": [f for f in facts if f["unstated"]],
        "snow": [f for f in facts if f["snow_reason"]],
        "ice": [f for f in facts if f["ice_codes"]],
        "reconciliation": reconciliation(cfg),
        "facts": facts,
    }


def _t(k):
    return units.render(k, "temperature")


def _len(m):
    return units.render(m, "length", 1)


def render_md(r: dict) -> str:
    line32 = units.f_to_k(32.5)
    L = ["# Past-season checks (addendum 5.2 and 5.3)", "",
         f"{r['nights']} labelled nights; {r['observable']} observable ({r['graced']} weather-graced at the "
         f"shift start, {r['tented']} tented). Generated by `bb climo checks`.", "",
         "## Were 2025 and 2026 cold winters? (KRDU, 8 Jan-18 Feb)", ""]
    rc = r["reconciliation"]
    L.append(f"All {rc['winters']} winters: {round(100 * rc['all']['freezing_share'])}% of nights reached 32 or "
             f"lower; mean low {_t(rc['all']['mean_low_k'])}.")
    for w, s in rc["seasons"].items():
        L.append(f"- **{w}:** {s['freezing']} of {s['nights']} nights reached 32 or lower "
                 f"(rank {s['rank_freezing']} of {rc['winters']}, 1 = most), mean low {_t(s['mean_low_k'])} "
                 f"(rank {s['rank_mean_low']}, 1 = coldest).")
    L += ["", "## Do graced and tented nights separate on the low before the shift start?", ""]
    names = {"krdu_min_to_s_k": "KRDU, 18:00 to shift start", "rtma_min_to_s_k": "RTMA at 27708, 18:00 to shift start",
             "krdu_min_night_k": "KRDU, whole night (18:00-07:00)"}
    for k, s in r["separation"].items():
        if "warmest_graced_k" not in s:
            continue
        L.append(f"- **{names[k]}:** graced mean {_t(s['graced_mean_k'])}, tented mean {_t(s['tented_mean_k'])}. "
                 f"Warmest graced night {_t(s['warmest_graced_k'])}, coldest tented night {_t(s['coldest_tented_k'])}"
                 + (f"; they overlap: {s['graced_above_coldest_tented']} graced nights at or above the coldest "
                    f"tented one, {s['tented_below_warmest_graced']} tented nights at or below the warmest graced one."
                    if s["overlap"] else "; no overlap."))
    s = r["separation_without_low_conf"]["krdu_min_to_s_k"]
    if "warmest_graced_k" in s:
        L.append(f"- Without the {len(r['low_confidence_nights'])} low-confidence nights ({', '.join(r['low_confidence_nights']) or 'none'}): "
                 f"{s['graced']} graced, {s['tented']} tented; warmest graced {_t(s['warmest_graced_k'])}, "
                 f"coldest tented {_t(s['coldest_tented_k'])}.")
    L += ["", "| Night | Label | Type | KRDU low to S | RTMA 27708 low to S | Reason given |", "|---|---|---|---|---|---|"]
    for f in sorted(r["facts"], key=lambda f: (f["label"] is None, -(f["label"] or 0), f["krdu_min_to_s_k"] or 0)):
        lab = {1: "graced", 0: "tented", None: "programmed"}[f["label"]]
        L.append(f"| {f['night']} ({f['weekday']}) | {lab} | {f['type']} | {_t(f['krdu_min_to_s_k'])} | "
                 f"{_t(f['rtma_min_to_s_k'])} | {f['reasons'][:50].replace('|', '/')} |")
    L += ["", f"## Graces with no stated reason ({len(r['unstated'])} nights)", ""]
    for f in r["unstated"]:
        cold = f["krdu_min_to_s_k"] is not None and f["krdu_min_to_s_k"] < line32
        L.append(f"- {f['night']}: KRDU low to S {_t(f['krdu_min_to_s_k'])}, whole night {_t(f['krdu_min_night_k'])}"
                 f" ({'cold: at or below 32 by S' if cold else 'not at 32 by S'}).")
    L += ["", "## Snow graces against the 2-inch rule (NWS daily snowfall at KRDU, night date + next day)", ""]
    for f in r["snow"]:
        L.append(f"- {f['night']}: snowfall {_len(f['snow_m'])}, deepest snow on the ground {_len(f['snowdepth_max_m'])}.")
    L += ["", "## Nights with freezing rain, freezing drizzle or ice pellets at KRDU", ""]
    for f in r["ice"]:
        lab = {1: "graced", 0: "tented", None: "programmed"}[f["label"]]
        L.append(f"- {f['night']}: {f['ice_codes']} ({lab}).")
    return "\n".join(L) + "\n"


def write_all(cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    r = build(cfg)
    d = config.ROOT / cfg["history_checks"]["out_dir"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "checks.json").write_text(json.dumps(r, indent=1, sort_keys=True, default=str) + "\n")
    (d / "checks.md").write_text(render_md(r))
    return r
