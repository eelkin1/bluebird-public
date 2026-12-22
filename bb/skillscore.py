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
THRESHOLD = 150            # Product Document section 23


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC)


def _station(q: dict) -> str | None:
    code = q["place"].get("code")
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
    """A skill question as an event for bb.outcomes.decide."""
    return {"id": q["id"], "place": {"kind": "point", "name": q["place"]["name"], "lat": q["place"]["lat"],
                                     "lon": q["place"]["lon"], **({"asos": station} if station else {})},
            "window": {"start_utc": q["start_utc"], "end_utc": q["end_utc"], "tz": "America/New_York"},
            "variable": "precipitation_amount", "statistic": "total",
            "threshold": {"op": ">=", "value": q["line_m"], "units": "m"}}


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
    decide = decide or (lambda ev: outcomes.decide(ev, "precip_total", now))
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
                        "hit": o.get("hit"), "value_m": o.get("value"), "source": o.get("source"),
                        "reason": o.get("reason"), "recorded_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ")})
    if new and not dry:
        d = root / "skill" / "outcomes"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / f"{run_id}.jsonl", "a") as fh:
            for r in new:
                fh.write(json.dumps(r, sort_keys=True) + "\n")
    return new


def seat_answers(case_dir: Path) -> dict[str, dict[str, float]]:
    """{seat: {question id: p}} from each seat's newest valid memo across the case's runs."""
    from bb import desk, skillq
    out: dict = {}
    for rdir in sorted((case_dir / "runs").glob("*")):
        for seat, m in desk.latest_memos(rdir).items():
            a = skillq.answers(m)
            if a:
                out[seat] = a
    return out


def summary(root: Path, cases: Path) -> dict:
    """Brier per issuer on the verified questions, and the honest case count."""
    from bb import skillq
    outs = {k: r for k, r in recorded(root).items() if r["status"] == "verified" and r["hit"] is not None}
    scores: dict[str, list[float]] = {}
    pairs = set()
    for k, r in outs.items():
        case_dir = cases / r["case"]
        doc = skillq.read(case_dir) or {}
        q = next((x for x in doc.get("questions") or [] if x["id"] == r["q"]), None)
        if q is None:
            continue
        y = 1.0 if r["hit"] else 0.0
        iso = _t(q["start_utc"]).isocalendar()
        pairs.add((round(q["place"]["lat"], 2), round(q["place"]["lon"], 2), iso[0], iso[1]))
        scores.setdefault("models", []).append((q["p_models"] - y) ** 2)
        scores.setdefault("weather service", []).append((q["p_nws"] - y) ** 2)
        for seat, ans in seat_answers(case_dir).items():
            if r["q"] in ans:
                scores.setdefault(seat, []).append((ans[r["q"]] - y) ** 2)
    by = {k: {"n": len(v), "brier": round(sum(v) / len(v), 4)} for k, v in scores.items() if v}
    return {"questions": len(outs), "independent": len(pairs), "threshold": THRESHOLD,
            "short_by": max(0, THRESHOLD - len(pairs)), "by_issuer": by,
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
