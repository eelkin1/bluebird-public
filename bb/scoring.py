"""Checkpoint scoring of every issuer in the ledger (level 5.3 segment 3, JC-182).

Product Document section 23 "Scoring" and Agent Manual tab 15 steps 2-3:
- **Checkpoints, not issuances.** Each event is scored once per checkpoint with the forecast in force
  then (the issuer's latest line made at or before it). Storms and every other framed event: 72, 24
  and 6 hours before the window starts. K-ville: the base schedule (the latest issuance 3-7 nights
  ahead), 4:30 pm and 9:45 pm on the night.
- **Cases, not issuances.** The same event asked twice (a re-asked case) is one event; averages and
  intervals resample blocks of cases (a place and day, a card, a K-ville night).
- **Year-one statistics:** Brier; Brier skill against climatology with a block-bootstrap interval;
  calibration-in-the-large (mean p against observed frequency, Wilson interval); calibration slope and
  the CORP decomposition only from 20 cases; quantile lines (WeatherNext's shown high and low) by
  pinball loss, bias and how often the truth fell outside the shown percentile.
- **Seat records** (`judgment:<seat>`) stay hidden until a seat has 50 independent cases.
- **Climatology** for the Standing Watch: the replay's own base rate for the place, hazard and
  calendar month (data/tripwire truth files), named with its day count. Other events get skill
  against climatology once a climatology issuer exists for them (the Scorecard by season, segment 4).

    python -m bb.scoring [--root ledger] [--cases cases] [--out reports/scorecard/live.json]
"""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from bb import baserate, btscore, cards, config, ledger

TZ = "America/New_York"
HOURS = {"72h": 72, "24h": 24, "6h": 6, "start": 0}   # "start": the last forecast before the window (JC-182)
ASKED = "asked"
KV_CHECKPOINTS = ("base", "afternoon", "evening")
CALL_ISSUERS = ("bb_baseline", "kville_desk")   # level 5.4: the night desk's number is grace odds too
SEAT_MIN = 50
SLOPE_MIN = 20
BOOT = {"n_boot": 2000, "seed": 53, "level": 0.90}


def _t(s: str) -> datetime:
    return cards.parse_utc(s, "time")


def _local_midnight(d: str) -> datetime:
    x = date.fromisoformat(d)
    return datetime(x.year, x.month, x.day, tzinfo=ZoneInfo(TZ)).astimezone(timezone.utc)


def _local(d: date, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(d.year, d.month, d.day, h, m, tzinfo=ZoneInfo(TZ)).astimezone(timezone.utc)


# ----- what each event is ----------------------------------------------------------------------
def case_events(cases: Path) -> dict[str, dict]:
    """`<case>:<id>` -> {start, sig, block} from question.json. Re-asked cases share a sig."""
    out = {}
    for q in sorted(cases.glob("*/question.json")):
        doc = json.loads(q.read_text())
        for ev in doc.get("events", []):
            w, th, pl = ev["window"], ev["threshold"], ev.get("place", {})
            where = pl.get("station") or f"{pl.get('lat')},{pl.get('lon')}"
            sig = f"{where}|{ev['variable']}|{ev['statistic']}|{th['op']}{th['value']}|{w['start_utc']}|{w['end_utc']}"
            start = _t(w["start_utc"])
            out[f"{doc.get('case', q.parent.name)}:{ev['id']}"] = {
                "start": start, "sig": sig, "block": f"{where}:{start.astimezone(ZoneInfo(TZ)).date()}",
                "family": "desk"}
    return out


def _inland() -> set[str]:
    """Stations scored beside the screen's own (watch.blend_score.extra). No climatology and a snowier place: pooled with the
    others they would blank the skill figure and move the error, so they are a family of their own."""
    return {x["id"] for x in config.load("tripwires")["watch"]["blend_score"].get("extra") or []}


def storm_area(frame: dict) -> str | None:
    """"""
    at = frame.get("at") or {}
    if at.get("lat") is None:
        return None
    c = config.load("tripwires")            # bb.watch.line_place's rule, without bringing the watch into the K-ville path
    near = float(c["valid"].get("near_deg", 0.3))
    return next((p for p in c["replay"]["places"] if abs(config.place(p)["lat"] - at["lat"]) <= near
                 and abs(config.place(p)["lon"] - at["lon"]) <= near), frame["place"])


def frame_event(key: str, frame: dict) -> dict | None:
    if frame["type"] == "event":
        ev = frame["event"]
        start = _t(ev["window"]["start_utc"])
        return {"start": start, "sig": key, "block": f"{key.split(':')[1]}:{start.astimezone(ZoneInfo(TZ)).date()}",
                "family": key.split(":")[0]}
    if frame["type"] == "screen_day":
        fam = key.split(":")[0]
        town = fam == "watch" and frame["place"] not in _inland() and storm_area(frame)
        return {"start": _local_midnight(frame["date"]), "sig": key, "block": f"{town or frame['place']}:{frame['date']}",
                "family": "watch_inland" if frame["place"] in _inland() else "watch_town" if town else fam, "place": frame["place"], "group": frame["group"], "date": frame["date"]}
    if frame["type"] == "screen_span":
        return {"start": _local_midnight(frame["first"]), "sig": key, "block": key, "family": "card",
                "place": frame["place"], "group": frame["group"], "date": frame["first"]}
    return None


# ----- the forecast in force -------------------------------------------------------------------
def in_force(preds: list[dict], at: datetime, min_lead: int | None = None) -> dict | None:
    best = None
    for p in preds:
        if p.get("status") != "ok" or _t(p["made_utc"]) > at:
            continue
        if min_lead is not None and int(p.get("lead", 0)) < min_lead:
            continue
        if best is None or _t(p["made_utc"]) >= _t(best["made_utc"]):
            best = p
    return best


def corrected(lines: list[dict], fixes: list[dict] | None = None) -> list[dict]:
    """Prediction lines with config/outcomes.yaml `corrections` applied (matched by hash, event and issuer; the
    ledger itself is never rewritten). A corrected line carries `corrected` (the reason) and its old `p_raw_written`."""
    if fixes is None:
        fixes = config.load("outcomes").get("corrections") or []
    by = {f["hash"]: f for f in fixes}
    out = []
    for ln in lines:
        f = by.get(ln.get("hash")) if ln.get("kind") == "prediction" else None
        if f and f.get("event") == ln.get("event") and f.get("issuer") == ln.get("issuer"):
            from bb import render as _render
            ln = {**ln, "p_raw": float(f["p_raw"]), "p_displayed": _render.display_pct(float(f["p_raw"])),
                  "p_raw_written": ln.get("p_raw"), "corrected": f.get("why", "corrected")}
        out.append(ln)
    return out


def items(lines: list[dict], cases: Path) -> tuple[list[dict], list[dict]]:
    """Scored pairs: binary {issuer, checkpoint, family, sig, block, p, y} and quantile pairs."""
    lines = corrected(lines)
    meta = case_events(cases)
    for ln in lines:
        if ln.get("kind") == "prediction" and ln.get("frame") and ln["event"] not in meta:
            m = frame_event(ln["event"], ln["frame"])
            if m:
                meta[ln["event"]] = m
    out = {ln["event"]: ln for ln in lines if ln.get("kind") == "outcome_event" and ln.get("status") == "verified"}
    preds: dict[tuple[str, str], list[dict]] = {}
    for ln in lines:
        if ln.get("kind") == "prediction" and ln.get("event") in out:
            preds.setdefault((ln["event"], ln["issuer"]), []).append(ln)

    asked_h = float((config.load("outcomes").get("scoring") or {}).get("asked_max_h", 12))
    best: dict[tuple[str, str, str], tuple] = {}
    for (ev, issuer), ps in sorted(preds.items()):
        m, o = meta.get(ev), out[ev]
        if m is None:
            continue
        picks = [(cp, in_force(ps, m["start"] - timedelta(hours=h))) for cp, h in HOURS.items()]
        if picks[-1][1] is None:
            p = first_after(ps, m["start"], asked_h)
            if p is not None:
                picks.append((ASKED, p))
        for cp, p in picks:
            if p is None:
                continue
            key, was = (m["sig"], issuer, cp), best.get((m["sig"], issuer, cp))
            at = _t(p["made_utc"])
            if was is not None and (at >= was[0] if cp == ASKED else at <= was[0]):
                continue
            row = {"issuer": issuer, "checkpoint": cp, "family": m["family"], "event": ev, "sig": m["sig"],
                   "block": m["block"], "made_utc": p["made_utc"], "place": m.get("place"),
                   "lead_h": round((m["start"] - _t(p["made_utc"])).total_seconds() / 3600, 1),
                   **({"cycle_utc": p["cycle_utc"]} if p.get("cycle_utc") else {}),
                   "group": m.get("group"), "date": m.get("date") or m["start"].astimezone(ZoneInfo(TZ)).date().isoformat()}
            if "quantiles" in p:
                if o.get("value") is not None:
                    best[key] = (at, "quant", {**row, "q": {k: float(v) for k, v in p["quantiles"].items()}, "value": o["value"]})
            elif o.get("hit") is not None and p.get("p_raw") is not None:
                best[key] = (at, "binary", {**row, "p": float(p["p_raw"]), "y": 1.0 if o["hit"] else 0.0, "near": o.get("near", False)})
    binary, quant = ([r for _, kind, r in best.values() if kind == k] for k in ("binary", "quant"))
    binary += paired_with_desk(binary, preds)
    binary += kville_items(lines)
    return binary, quant


def first_after(preds: list[dict], start: datetime, max_h: float) -> dict | None:
    """The first forecast made in the `max_h` hours after the window opened (the "asked" checkpoint)."""
    ok = [p for p in preds if p.get("status") == "ok" and start < _t(p["made_utc"]) <= start + timedelta(hours=max_h)]
    return min(ok, key=lambda p: _t(p["made_utc"])) if ok else None


def paired_with_desk(binary: list[dict], preds: dict[tuple[str, str], list[dict]]) -> list[dict]:
    """"""
    out = []
    for r in binary:
        if r["issuer"] != "desk_team":
            continue
        at = _t(r["made_utc"])
        for (ev, issuer), ps in preds.items():
            if ev != r["event"] or not issuer.startswith("guidance:"):
                continue
            g = in_force(ps, at)
            if g is None or g.get("p_raw") is None:
                continue
            out.append({**r, "issuer": f"{issuer}@desk", "made_utc": g["made_utc"],
                        "cycle_utc": g.get("cycle_utc"), "p": float(g["p_raw"])})
    return out


def kville_items(lines: list[dict]) -> list[dict]:
    """K-ville: Number A (`bb_baseline`) and the night desk (`kville_desk`) against E_call at shift start; each model's cold-path q
    (`kville_q_*`) against E_phys at shift start."""
    calls = {(c["night"], c["checkpoint"]): c for c in ledger.latest_calls(lines)}
    phys = {}
    for ln in lines:
        if ln.get("kind") == "outcome_phys" and ln.get("y") is not None:
            phys[(ln["night"], ln["checkpoint"])] = ln
    preds: dict[tuple[str, str], list[dict]] = {}
    for ln in lines:
        if ln.get("kind") == "prediction" and ln.get("event") in ("kville_grace_a", "kville_grace_q"):
            preds.setdefault((ln["night"], ln["issuer"]), []).append(ln)
    out = []
    for (night, issuer), ps in sorted(preds.items()):
        called = issuer in CALL_ISSUERS          # grace odds (Number A, the night desk) are judged on the call
        o = calls.get((night, "s")) if called else phys.get((night, "s"))
        if o is None:
            continue
        y = (1.0 if o["called"] else 0.0) if called else float(o["y"])
        n = date.fromisoformat(night)
        ats = {"base": (_local(n, "23:59"), 3), "afternoon": (_local(n, "16:30"), None),
               "evening": (_local(n, "21:45"), None)}
        for cp, (at, min_lead) in ats.items():
            p = in_force(ps, at, min_lead)
            if p is None:
                continue
            out.append({"issuer": issuer, "checkpoint": cp, "family": "kville", "event": f"kville:{night}",
                        "sig": f"kville:{night}", "block": night, "made_utc": p["made_utc"], "date": night,
                        "p": float(p["p_raw"]), "y": y, "near": False})
    return out


# ----- climatology -----------------------------------------------------------------------------
_TRUTH: dict = {}


def screen_climatology(place: str, group: str, day: str) -> tuple[float, int] | None:
    """Base rate of the hazard at the place in that calendar month, from the replay truth files."""
    from bb import tripreplay
    if place not in _TRUTH:
        rows = []
        for f in sorted((config.ROOT / config.load("tripwires")["replay"]["out_dir"]).glob(f"truth_{place}_*.csv")):
            try:
                rows += [r for r in tripreplay.read_truth(place, f.stem.split("_", 2)[2])]
            except (KeyError, ValueError):
                continue
        _TRUTH[place] = rows
    m = day[5:7]
    ys = []
    for r in _TRUTH[place]:
        if r["date"][5:7] != m:
            continue
        e = tripreplay.events(r, place)
        if e.get(group) is not None:
            ys.append(1.0 if e[group] else 0.0)
    return (sum(ys) / len(ys), len(ys)) if ys else None


def add_climatology(binary: list[dict]) -> list[dict]:
    """A `climatology` row beside each scored Standing Watch day (once per sig and checkpoint)."""
    out, seen = [], set()
    for r in binary:
        if r["family"] not in ("watch", "card") or not r.get("group") or (r["sig"], r["checkpoint"]) in seen:
            continue
        seen.add((r["sig"], r["checkpoint"]))
        c = screen_climatology(r["place"], r["group"], r["date"])
        if c is not None:
            out.append({**r, "issuer": "climatology", "p": c[0], "clim_days": c[1]})
    return out


# ----- statistics ------------------------------------------------------------------------------
def binary_stats(rows: list[dict], clim: dict[tuple, float] | None = None) -> dict:
    p = np.array([r["p"] for r in rows])
    y = np.array([r["y"] for r in rows])
    blocks = [r["block"] for r in rows]
    nb = len(set(blocks))
    k = int(round(float(y.sum())))
    s = {"n_events": len(rows), "n_cases": nb, "brier": round(btscore.brier(p, y), 4),
         "mean_p": round(float(p.mean()), 4), "observed": round(float(y.mean()), 4),
         "observed_90": [round(v, 4) for v in (baserate.wilson(k, len(rows)) or (0.0, 1.0))],
         "near_outcomes": sum(1 for r in rows if r.get("near"))}
    if clim:
        c = [clim.get((r["sig"], r["checkpoint"])) for r in rows]
        if all(v is not None for v in c) and nb >= 2 and float(np.sum((np.array(c) - y) ** 2)) > 0:
            bss, lo, hi = btscore.bss_interval(p, y, c, blocks, BOOT["n_boot"], BOOT["seed"], BOOT["level"])
            s.update(bss_vs_climatology=round(bss, 3), bss_90=[round(lo, 3), round(hi, 3)])
    if nb >= SLOPE_MIN and 0 < y.mean() < 1:
        s.update(cal_slope=round(btscore.calibration_slope(np.clip(p, 0.005, 0.995), y), 3), corp=btscore.corp(p, y))
    return s


def pinball(q: float, tau: float, v: float) -> float:
    return max(tau * (v - q), (tau - 1) * (v - q))


def quantile_stats(rows: list[dict]) -> dict:
    loss = [np.mean([pinball(q, int(t) / 100, r["value"]) for t, q in r["q"].items()]) for r in rows]
    bias = [r["q"]["50"] - r["value"] for r in rows if "50" in r["q"]]
    outside = [(r["value"] > r["q"]["90"]) if "90" in r["q"] else (r["value"] < r["q"]["10"])
               for r in rows if "90" in r["q"] or "10" in r["q"]]
    return {"n_events": len(rows), "n_cases": len({r["block"] for r in rows}), "pinball_k": round(float(np.mean(loss)), 3),
            "median_bias_k": round(float(np.mean(bias)), 3) if bias else None,
            "outside_shown_share": round(float(np.mean(outside)), 3) if outside else None,
            "outside_expected": 0.10}


def summarize(binary: list[dict], quant: list[dict]) -> dict:
    clim_rows = add_climatology(binary)
    clim = {(r["sig"], r["checkpoint"]): r["p"] for r in clim_rows}
    groups: dict[tuple, list[dict]] = {}
    for r in binary + clim_rows:
        groups.setdefault((r["family"], r["issuer"], r["checkpoint"]), []).append(r)
    rows = []
    for (fam, issuer, cp), rs in sorted(groups.items()):
        nb = len({r["block"] for r in rs})
        row = {"family": fam, "issuer": issuer, "checkpoint": cp}
        if fam == "card":
            row["label"] = "peak odds against any day"
        elif issuer.endswith("@desk"):
            row["label"] = "as it stood when the desk issued"
        if issuer.startswith("judgment:") and nb < SEAT_MIN:
            row.update(collecting=f"collecting ({nb} of {SEAT_MIN})")
        else:
            row.update(binary_stats(rs, None if issuer == "climatology" else clim))
        rows.append(row)
    qgroups: dict[tuple, list[dict]] = {}
    for r in quant:
        qgroups.setdefault((r["family"], r["issuer"], r["checkpoint"], r["group"]), []).append(r)
    qrows = [{"family": f, "issuer": i, "checkpoint": c, "variable": g, **quantile_stats(rs)}
             for (f, i, c, g), rs in sorted(qgroups.items())]
    return {"schema": "scorecard_live.v1", "binary": rows, "quantile": qrows,
            "note": "live ledger only; independent cases (n_cases) shown beside every score"}


def text(s: dict) -> list[str]:
    out = []
    for r in s["binary"]:
        head = f"{r['family']:<7} {r['issuer']:<26} {r['checkpoint']:<9}" + (f" ({r['label']})" if r.get("label") else "")
        if "collecting" in r:
            out.append(f"{head} {r['collecting']}")
            continue
        sk = f" skill vs climatology {r['bss_vs_climatology']:+.2f} [{r['bss_90'][0]:+.2f}, {r['bss_90'][1]:+.2f}]" \
            if "bss_vs_climatology" in r else ""
        out.append(f"{head} cases {r['n_cases']:>3}  Brier {r['brier']:.3f}  said {r['mean_p']:.0%} "
                   f"happened {r['observed']:.0%}{sk}")
    for r in s["quantile"]:
        out.append(f"{r['family']:<7} {r['issuer']:<26} {r['checkpoint']:<9} {r['variable']}: cases {r['n_cases']}  "
                   f"median bias {r['median_bias_k']:+.1f} K  outside shown range {r['outside_shown_share']:.0%} (expect 10%)")
    return out or ["nothing verified yet"]


def guidance_lines(root: Path) -> list[dict]:
    """The guidance each desk case recorded (ledger/guidance: WeatherNext, NOAA, ECMWF, the
    baseline's inputs) as issuers `guidance:<system>`, so WeatherNext is scored on desk events too."""
    out = []
    for g in ledger.read(root / "guidance"):
        if g.get("p") is None or not g.get("case") or not g.get("event"):
            continue
        out.append({"kind": "prediction", "issuer": f"guidance:{g.get('system')}", "event": f"{g['case']}:{g['event']}",
                    "made_utc": g["recorded_utc"], "status": "ok", "p_raw": float(g["p"]),
                    **({"cycle_utc": g["cycle_utc"]} if g.get("cycle_utc") else {})})
    return out


def build(root: Path, cases: Path) -> dict:
    lines = ledger.read(root) + guidance_lines(root)
    binary, quant = items(lines, cases)
    return summarize(binary, quant)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.scoring", description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=config.ROOT / "ledger")
    ap.add_argument("--cases", type=Path, default=config.ROOT / "cases")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    s = build(a.root, a.cases)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(s, indent=1, sort_keys=True) + "\n")
    print("\n".join(text(s)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
