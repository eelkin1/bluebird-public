"""    python -m bb.quality [--write]   # --write saves ops/runs/quality/<stamp>.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml  # noqa: E402

from bb import config  # noqa: E402
from bb.output import atomic_write  # noqa: E402

TEMP_VARS = {"air_temperature"}
KVILLE_STATIONS = {"KRDU", "KVILLE"}


def _ratings(root: Path) -> dict:
    p = root / "evals" / "live" / "ratings.yaml"
    return yaml.safe_load(p.read_text()) if p.is_file() else {"ratings": []}


def _where(at: datetime, cfg: dict | None = None) -> dict:
    from bb import whereabouts
    return whereabouts.at(at)


def describe(case: str, root: Path, cases_cfg: dict, bar: dict) -> dict:
    """What one rated case says about the mix, read from its question."""
    q = json.loads((root / "cases" / case / "question.json").read_text())
    asked = datetime.fromisoformat(q["asked_utc"].replace("Z", "+00:00"))
    evs = q.get("events", [])
    stations = {str(e.get("place", {}).get("station", "")).upper() for e in evs} - {""}
    here = _where(asked, cases_cfg)
    here_st = {str(s).upper() for s in here.get("stations", [])}
    town, near = here.get("town"), []
    if town:
        from bb import watch
        near = [e for e in evs if (e.get("place") or {}).get("lat") is not None and watch._near(town, e["place"])]
    where_he_is = bool(near) or bool(stations & (here_st | {str(s).upper() for s in bar["always_counts_as_away"]}))
    non_temp = any(e.get("variable") not in TEMP_VARS for e in evs)
    overnight = bool(evs) and all(e.get("variable") in TEMP_VARS and e.get("statistic") == "min"
                                  and str(e.get("place", {}).get("station", "")).upper() in KVILLE_STATIONS
                                  for e in evs)
    return {"case": case, "asked_utc": q["asked_utc"], "where_he_was": here.get("place"),
            "where_he_is_or_boston": where_he_is, "non_temperature": non_temp, "kville_overnight": overnight}


def verdict(root: Path | None = None) -> dict:
    root = root or config.ROOT
    rf = _ratings(root)
    bar = rf["bar"]
    cases_cfg = config.load("cases")
    from bb import ledger
    tapped_ = ledger.votes(ledger.read(root / "ledger"))
    rows = []
    for r in rf.get("ratings") or []:
        d = describe(r["case"], root, cases_cfg, bar)
        rows.append(d | {"standin": r.get("standin"), "helpful": r["helpful"] if r.get("helpful") is not None else tapped_.get(r["case"])})
    rated = sorted([r for r in rows if r["standin"] is not None], key=lambda r: r["asked_utc"])
    last = rated[-bar["last"]:]
    out = {"schema": "quality.v1", "rated": len(rated), "last": last, "why": []}
    if len(last) < bar["last"]:
        out["why"].append(f"{len(last)} of {bar['last']} briefings rated so far")
        return out | {"verdict": "too_few"}
    hi = sum(r["standin"] >= bar["standin_min"] for r in last)
    tapped = [r for r in last if r["helpful"] is not None]
    ok = sum(bool(r["helpful"]) for r in tapped)
    out |= {"standin_4plus": hi, "helpful": ok, "tapped": len(tapped)}
    if hi < bar["need"]:
        out["why"].append(f"stand-in {bar['standin_min']}+ on {hi} of {len(last)} (needs {bar['need']})")
    if tapped and ok < min(bar["need"], len(tapped)):
        out["why"].append(f"Owner helpful on {ok} of {len(tapped)} he tapped")
    if not tapped:
        out["note"] = "no tap from Owner on these yet (the useful / not tap under each briefing is optional); stand-in only"
    mix = []
    if not any(r["where_he_is_or_boston"] for r in last):
        mix.append("none about Boston or where Owner was")
    if not any(r["non_temperature"] for r in last):
        mix.append("none about rain, snow, wind or another non-temperature event")
    if sum(r["kville_overnight"] for r in last) > bar["max_kville_overnight"]:
        mix.append("more than one K-ville-style overnight low")
    out["mix"] = mix
    if out["why"]:
        return out | {"verdict": "below"}
    out["why"] += mix
    return out | {"verdict": "mix_short" if mix else "on_target"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.quality")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    out = verdict()
    if a.write:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        p = config.ROOT / "ops" / "runs" / "quality" / f"{stamp}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(p, (json.dumps(out, indent=1) + "\n").encode())
        out["path"] = p.relative_to(config.ROOT).as_posix()
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
