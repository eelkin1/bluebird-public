"""Scoring the morning skill questions, and counting cases honestly (step 3 C3, 3.3(b); JC-S3-22).

For each morning case with a cases/<case>/skill.json (bb.skillq), once a question's period has settled, code
decides what happened with the same rule as every other rain event (bb.outcomes.decide, kind precip_total: routine
METAR hourly totals at the place's station; the nearest airport for a place Bluebird doesn't list) and writes one
line per question to ledger/skill/outcomes/<run>.jsonl (written once; a pending or unverified question is retried
next run until it is final). Then every issuer is scored on the same questions: the models, the Weather Service and
each forecaster that answered (its newest valid memo in the case, round two over round one).

Honest counting (Product Document section 23: skill-based rules "are revisited at 150 independent cases"):
questions at one place in one week share the same weather, so they are one case. `independent` counts distinct
(place, ISO week) pairs among scored questions; the summary says how far that is from 150.

    python -m bb.skillscore --run RUN [--cases cases] [--root ledger] [--dry-run]
    python -m bb.skillscore summary [--root ledger] [--cases cases]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from bb import config

UTC = timezone.utc
SHAPES = {"temp_max": ("air_temperature", "max", ">=", "K"), "temp_min": ("air_temperature", "min", "<=", "K"),
          "gust_max": ("wind_gust", "max", ">=", "m/s"), "snow_total": ("snow_depth_new", "total", ">=", "m")}
MODELS, NWS = "models", "weather service"
THRESHOLD = 150            # Product Document section 23
SHOW_FROM = 50             # independent cases before any score is printed (ops/prereg/forecaster-records.md)


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC)


def _station(q: dict) -> str | None:
    code = q["place"].get("code")
    if q["place"].get("asos"):
        return q["place"]["asos"]          # a standing question names its own station
    pl = config.load("places")["places"].get(code or "")
    if pl and pl.get("asos"):
        return pl["asos"]                  # the listed place's own station (as bb.outcomes)
    try:
        from bb import outcomes          # one rule for every borrowed airport: 25 km, and 1,000 ft of height (JC-WM-6)
        s = outcomes.near_airport(q["place"]["lat"], q["place"]["lon"])
        return s["asos"] if s and not outcomes.too_high(s["gap_m"]) else None
    except Exception:  # noqa: BLE001 - no station is a gap; retried next run
        return None


def event(q: dict, station: str | None) -> dict:
    """A skill question as an event for bb.outcomes.decide. Standing questions (JC-FR-2) carry their own kind and line."""
    if q.get("kind", "precip_total") != "precip_total":
        var, stat, op, unit = SHAPES[q["kind"]]
        acis = q["place"].get("acis")
        return {"id": q["id"], "place": {"kind": "point", "name": q["place"]["name"], "lat": q["place"]["lat"],
                                         "lon": q["place"]["lon"], **({"asos": station} if station else {}),
                                         **({"snow_station": {"id": acis, "day_ends_h": 24}} if acis else {})},
                "window": {"start_utc": q["start_utc"], "end_utc": q["end_utc"], "tz": "America/New_York"},
                "variable": var, "statistic": stat, "threshold": {"op": op, "value": q["line"], "units": unit}}
    return {"id": q["id"], "place": {"kind": "point", "name": q["place"]["name"], "lat": q["place"]["lat"],
                                     "lon": q["place"]["lon"], **({"asos": station} if station else {})},
            "window": {"start_utc": q["start_utc"], "end_utc": q["end_utc"], "tz": "America/New_York"},
            "variable": "precipitation_amount", "statistic": "total",
            "threshold": {"op": ">=", "value": q.get("line_m", q.get("line")), "units": "m"}}


def recorded(root: Path) -> dict[str, dict]:
    out = {}
    for f in sorted((root / "skill" / "outcomes").glob("*.jsonl")):
        for line in f.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            out[r["key"]] = r
    return out


def run(now: datetime, run_id: str, cases: Path, root: Path, dry: bool = False, decide=None,
        station=None) -> list[dict]:
    """Decide every settled question not yet recorded. -> the new lines."""
    from bb import outcomes
    if decide is None:
        from bb import grib
        kinds = {v[0:2]: k for k, v in SHAPES.items()}
        got: dict = {}

        def get(url, rng=None):               # one fetch per station and window: rain, high and gust share theirs
            if (url, rng) not in got:
                got[(url, rng)] = grib.http_get(url, rng)
            return got[(url, rng)]

        def decide(ev):
            return outcomes.decide(ev, kinds.get((ev["variable"], ev["statistic"]), "precip_total"), now, get)
    station = station or _station
    have = recorded(root)
    new = []
    for f in sorted(cases.glob("*/skill.json")):
        doc = json.loads(f.read_text())
        for q in doc.get("questions") or []:
            key = f"{f.parent.name}:{q['id']}"
            if key in have or now < _t(q["end_utc"]):
                continue
            sid = station(q)
            o = decide(event(q, sid))
            if o is None:
                continue
            new.append({"key": key, "case": f.parent.name, "q": q["id"], "place": q["place"]["name"],
                        "start_utc": q["start_utc"], "end_utc": q["end_utc"], "status": o["status"],
                        "hit": o.get("hit"), **({"kind": q["kind"], "value": o.get("value"), "units": o.get("units"),
                                                 "setting": q.get("setting"), "days_ahead": q.get("days_ahead")}
                                                if q.get("kind") else
                                                {"value_m": o.get("value"), **{k: q[k] for k in ("setting", "days_ahead") if k in q}}), "source": o.get("source"),
                        "reason": o.get("reason"), "recorded_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ")})
    if new and not dry:
        d = root / "skill" / "outcomes"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / f"{run_id}.jsonl", "a") as fh:
            for r in new:
                fh.write(json.dumps(r, sort_keys=True) + "\n")
    return new


def seat_answers(case_dir: Path) -> dict[str, dict[str, float]]:
    """{seat: {question id: p}} across the case's runs: each question's newest answer. A seat answers in round one
    only, so a round-two memo without the list doesn't hide it."""
    from bb import skillq
    out: dict = {}
    for rdir in sorted((case_dir / "runs").glob("*")):
        for d in (rdir / "memos" / "r1", rdir / "memos" / "r2", rdir / "challenge"):
            for f in sorted(d.glob("*.json")):
                if f.name.endswith(".check.json"):
                    continue
                try:
                    m = json.loads(f.read_text())
                except ValueError:
                    continue
                if isinstance(m, dict) and (a := skillq.answers(m)):
                    out.setdefault(m.get("seat", f.stem), {}).update(a)
    return out


def _table(rows: list[dict]) -> dict:
    """One set of questions: each issuer's Brier, every pair compared only on the questions both answered, and how
    many independent cases (place and week) they come from. `from_shown` is how far a forecaster's chances sit, on
    average, from the Weather Service's chance it was shown: near 0 is an echo, not skill."""
    def brier(who, rs):                              # nobody reads a score early: under the threshold, counts only
        if len({r["case"] for r in rs}) < SHOW_FROM:
            return None
        return round(sum((r["p"][who] - r["y"]) ** 2 for r in rs) / len(rs), 4)
    names = sorted({w for r in rows for w in r["p"]})
    by, pairs = {}, {}
    for w in names:
        rs = [r for r in rows if w in r["p"]]
        by[w] = {"n": len(rs), "brier": brier(w, rs)}
        seen = [abs(r["p"][w] - r["p"][NWS]) for r in rs if NWS in r["p"]]
        if seen and by[w]["brier"] is not None and w not in (NWS, MODELS):
            by[w]["from_shown"] = round(sum(seen) / len(seen), 4)
    for i, w in enumerate(names):
        for v in names[i + 1:]:
            rs = [r for r in rows if w in r["p"] and v in r["p"]]
            if rs:
                pairs[f"{w} vs {v}"] = {"n": len(rs), "independent": len({r["case"] for r in rs}),
                                        w: brier(w, rs), v: brier(v, rs)}
    return {"questions": len(rows), "independent": len({r["case"] for r in rows}), "by_issuer": by, "pairs": pairs}


def summary(root: Path, cases: Path) -> dict:
    """Brier per issuer on the verified questions, and the honest case count. A disagreement question that covers a
    standing one counts in both tables: dropping the days the sources disagree would flatter everyone (JC-FR-3)."""
    from bb import skillq
    outs = {k: r for k, r in recorded(root).items() if r["status"] == "verified" and r["hit"] is not None}
    first: list[dict] = []
    standing: dict[str, list[dict]] = {}
    for r in outs.values():
        case_dir = cases / r["case"]
        doc = skillq.read(case_dir) or {}
        q = next((x for x in doc.get("questions") or [] if x["id"] == r["q"]), None)
        if q is None:
            continue
        iso = _t(q["start_utc"]).isocalendar()
        p = {who: v for who, v in ((MODELS, q["p_models"]), (NWS, q["p_nws"])) if v is not None}
        p.update({seat: ans[r["q"]] for seat, ans in seat_answers(case_dir).items() if r["q"] in ans})
        row = {"y": 1.0 if r["hit"] else 0.0, "p": p,
               "case": (round(q["place"]["lat"], 2), round(q["place"]["lon"], 2), iso[0], iso[1])}
        if q.get("fixed"):
            standing.setdefault(f"{q['setting']} | {q.get('kind', 'precip_total')} | day {q['days_ahead']}", []).append(row)
        if not q.get("wording"):              # asked because the sources disagreed
            first.append(row)
    t = _table(first)
    return {"standing": {k: _table(v) for k, v in sorted(standing.items())}, **t, "threshold": THRESHOLD,
            "short_by": max(0, THRESHOLD - t["independent"]),
            "note": "independent = distinct place and week; skill-based rules wait for 150 (Product Document section 23)"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bb.skillscore")
    ap.add_argument("cmd", nargs="?", default="run", choices=["run", "summary"])
    ap.add_argument("--run")
    ap.add_argument("--cases", default=str(config.ROOT / "cases"))
    ap.add_argument("--root", default=str(config.ROOT / "ledger"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    now = datetime.now(UTC)
    if a.cmd == "summary":
        print(json.dumps(summary(Path(a.root), Path(a.cases)), indent=1))
        return 0
    if not a.run:
        print(json.dumps({"ok": False, "error": "--run is required"}))
        return 2
    new = run(now, a.run, Path(a.cases), Path(a.root), a.dry_run)
    print(json.dumps({"ok": True, "new": len(new)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
