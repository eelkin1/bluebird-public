"""    python -m bb.datastatus show [--at UTC]

The card `ops/data/status` (written every hour by bb.sweep) has, per model in config/datastatus.yaml:
`expected_utc` (the newest cycle that should be published by now: config/runs.yaml cycles and expect_h, the S6
measured 90th percentiles; no network), `have_utc` (the newest cycle Bluebird has brought in: the hourly Now
refresh's runs for the "hourly" models, bb.modelcheck's newest run for the "models" ones), `status`
current | behind | unknown, and `age_h`. Plus when the desk last ran, the newest delivered briefing (`briefing`
{case, question, delivered_utc, by team | code}) and when the Now refresh last ran.
`all_current` is true only when every model is current: the page's green bar.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config, modelruns  # noqa: E402

CARD_ID = "ops/data/status"
NOW_RUNS = Path("out") / "now_runs.json"    # bb.nowrefresh writes this every hour (scratch, same session)


def settings() -> dict:
    return config.load("datastatus")


def _utc(t: datetime | None) -> str | None:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def parse_cycle(v) -> datetime | None:
    """"""
    if not isinstance(v, str) or not v:
        return None
    s = v.strip().replace("-", "").replace(":", "")
    for fmt in ("%Y%m%dT%HZ", "%Y%m%dT%H%M%SZ", "%Y%m%dT%H%MZ"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def _read(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def hourly_runs(root: Path) -> tuple[dict, str | None]:
    """The runs behind the Now tab's numbers: this session's refresh, else the newest refresh record."""
    cur = _read(root / NOW_RUNS)
    best = (cur.get("runs") or {}, cur.get("at_utc")) if cur and isinstance(cur.get("runs"), dict) else ({}, None)
    d = root / config.load("tripwires")["watch"]["refresh"]["out_dir"]
    for p in sorted(d.glob("*.json"), reverse=True) if d.exists() else []:
        rec = _read(p) or {}
        if isinstance(rec.get("runs"), dict) and rec["runs"]:
            if not best[1] or str(rec.get("at_utc", "")) > str(best[1]):
                best = (rec["runs"], rec.get("at_utc"))
            break
    return best


def last_desk(root: Path) -> dict | None:
    """The newest full desk run (cases/<case>/runs/d<UTC>) and the model cycles its `bb runs` saw."""
    runs = []
    for d in (root / "cases").glob("*/runs/d*"):
        t = parse_cycle(d.name[1:])
        if t:
            runs.append((t, d))
    if not runs:
        return None
    t, d = max(runs)
    case = d.parent.parent
    q = (_read(case / "question.json") or {}).get("question", "")
    seen: dict[str, str] = {}
    newest = None
    for p in (case / "data").glob("*.json") if (case / "data").exists() else []:
        rec = _read(p) or {}
        if rec.get("command") != "bb runs" or not isinstance(rec.get("data"), dict):
            continue
        at = str(rec["data"].get("checked_utc") or "")
        if newest is None or at > newest[0]:
            newest = (at, rec["data"])
    if newest:
        for m in newest[1].get("models") or []:
            if m.get("present_utc"):
                seen[m["model"]] = m["present_utc"]
    return {"run_utc": _utc(t), "case": case.name, "question": str(q)[:160], "runs": seen,
            "runs_checked_utc": newest[0] if newest else None}


def last_briefing(root: Path) -> dict | None:
    """The newest delivered briefing (the team's, or code's fallback when the team didn't finish)."""
    from bb import sweep
    done = [c for c in sweep.cases(root) if sweep.delivered(c)]
    if not done:
        return None
    c = max(done, key=lambda c: c["updated_utc"])
    return {"case": c["case"], "question": c["question"][:160], "delivered_utc": c["updated_utc"],
            "by": "code" if c["phase"] != "published" else "team"}


def build(now: datetime, root: Path | None = None) -> dict:
    root = root or config.ROOT
    s, runs_cfg = settings(), config.load("runs")
    look = float(runs_cfg["lookback_h"])
    specs = dict(runs_cfg["products"]) | dict(s.get("extra_products") or {})
    for k, cyc in (s.get("cycles_override") or {}).items():
        if k in specs:
            specs[k] = dict(specs[k]) | {"cycles": cyc}
    hourly, refresh_at = hourly_runs(root)
    desk = last_desk(root)
    from bb import modelcheck
    mc_have = {k: v["run_utc"] for k, v in modelcheck.have(root).items()}
    for k, v in modelcheck.settings()["models"].items():
        if "expect_h" in v:
            specs[k] = {"cycles": v.get("cycles", "all"), "expect_h": v["expect_h"]}
    rows = []
    for m in s["models"]:
        spec = specs.get(m["id"])
        exp = modelruns.expected(spec, now, look) if spec else None
        src = hourly if m["group"] == "hourly" else mc_have if m["group"] == "models" else (desk or {}).get("runs", {})
        have = parse_cycle(src.get(m["id"]))
        if have is None and m["group"] == "hourly" and desk:     # not refreshed hourly yet: what the desk had
            have = parse_cycle(desk["runs"].get(m["id"]))
        status = "unknown" if have is None or exp is None else ("current" if have >= exp else "behind")
        rows.append({"id": m["id"], "label": m["label"], "group": m["group"], "have_utc": _utc(have),
                     "expected_utc": _utc(exp), "status": status,
                     "age_h": round((now - have).total_seconds() / 3600, 1) if have else None})
    behind = [r for r in rows if r["status"] != "current"]
    n = len(rows)
    line = "All model data is current." if not behind else (
        f"{n - len(behind)} of {n} models current; "
        + ", ".join(r["label"].split(" (")[0] for r in behind[:4]) + (" and more" if len(behind) > 4 else "")
        + (" not current." if len(behind) > 1 else " is not current."))
    groups = [{"key": k, "title": t, "all_current": all(r["status"] == "current" for r in rows if r["group"] == k)}
              for k, t in s["groups"].items()]
    return {"checked_utc": _utc(now), "all_current": not behind, "line": line, "groups": groups, "models": rows,
            "refresh_utc": refresh_at,
            "desk": {k: desk[k] for k in ("run_utc", "case", "question")} if desk else None,
            "briefing": last_briefing(root)}


def card(now: datetime, root: Path | None = None, version: str | None = None, writer: str = "sweep") -> dict:
    return cards.validate_card({
        "card_id": CARD_ID, "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
        "stale_after_utc": _utc(now + timedelta(hours=float(settings()["card_stale_h"]))),
        "desk_version": version or cards.desk_version(), "writer": writer, "model_runs": [],
        "payload": build(now, root)})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.datastatus", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sh = sub.add_parser("show")
    sh.add_argument("--at")
    a = ap.parse_args(argv)
    now = datetime.strptime(a.at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if a.at else datetime.now(timezone.utc)
    print(json.dumps(build(now), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
