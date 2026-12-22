"""`bb budget`: may this case run at this tier? (level 3.3; Product Document section 25).

"`bb budget` refuses the Full tier above 60% of the weekly budget and the Standard tier above
85%. It always leaves baseline cards." The weekly budget is Bluebird's ceiling in
`config/budget.yaml` (35% of the weekly plan limit in K-ville weeks, 15% otherwise).

    python -m bb.budget check --tier full|standard|quick [--at UTC]

prints {"ok", "tier", "allowed", "used_pct", "budget_pct", "calibrated", "reason"}.
Exit 0: the tier may run. Exit 10: refused; `allowed` names the highest tier that may (or
"baseline"). Exit 2: bad arguments or config.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config  # noqa: E402

TZ = ZoneInfo("America/New_York")


def _cfg() -> dict:
    return config.load("budget")


def ceiling_pct(at: datetime, cfg: dict | None = None) -> float:
    cfg = cfg or _cfg()
    d = at.astimezone(TZ).date()
    kw = cfg["kville_weeks"]
    inside = date.fromisoformat(kw["from"]) <= d <= date.fromisoformat(kw["to"])
    return float(cfg["ceilings_pct"]["kville_weeks" if inside else "other_weeks"])


def _model_weight(model: str, weights: dict) -> float:
    for prefix, w in weights.items():
        if model.startswith(prefix):
            return float(w)
    return max(float(w) for w in weights.values())     # an unknown model counts as the dearest


def weighted(record: dict, cfg: dict | None = None) -> float:
    cfg = cfg or _cfg()
    tw, mw = cfg["token_weights"], cfg["model_weights"]
    total = 0.0
    for model, counts in (record.get("by_model") or {}).items():
        total += _model_weight(model, mw) * sum(float(counts.get(k, 0)) * float(w) for k, w in tw.items())
    return total


def week_use(at: datetime, cfg: dict | None = None) -> tuple[float, int]:
    """(weighted tokens, records) over the rolling window ending at `at`. One record per session:
    a hook record and a snapshot of the same session count once (the larger)."""
    cfg = cfg or _cfg()
    start = at - timedelta(days=int(cfg["window_days"]))
    folder = config.ROOT / cfg["usage_dir"]
    best: dict[str, float] = {}
    if folder.is_dir():
        for f in folder.glob("*.json"):
            try:
                rec = json.loads(f.read_text())
                t = datetime.strptime(rec["measured_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            except (ValueError, KeyError, OSError):
                continue
            if start <= t <= at:
                sid = str(rec.get("session_id") or f.stem)
                best[sid] = max(best.get(sid, 0.0), weighted(rec, cfg))
    return sum(best.values()), len(best)


def group_of(run: str | None, groups: dict) -> str:
    if not run:
        return "unlabelled"
    for g, steps in groups.items():
        if run in steps:
            return g
    return "other"


def week_by_group(at: datetime, cfg: dict | None = None) -> dict:
    """This week's weighted tokens by group (config/usage.yaml), one record per session (the larger, as week_use).
    -> {"total", "sessions", "groups": [{"group", "label", "tokens", "sessions"}] in config order, empty groups out}."""
    cfg = cfg or _cfg()
    ucfg = config.load("usage")
    start = at - timedelta(days=int(cfg["window_days"]))
    folder = config.ROOT / cfg["usage_dir"]
    best: dict[str, tuple[float, str | None]] = {}
    if folder.is_dir():
        for f in folder.glob("*.json"):
            try:
                rec = json.loads(f.read_text())
                t = datetime.strptime(rec["measured_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            except (ValueError, KeyError, OSError):
                continue
            if start <= t <= at:
                sid = str(rec.get("session_id") or f.stem)
                w = weighted(rec, cfg)
                if w >= best.get(sid, (-1.0, None))[0]:
                    best[sid] = (w, rec.get("run") or best.get(sid, (0, None))[1])
    sums: dict[str, list] = {}
    for w, run in best.values():
        g = group_of(run, ucfg["groups"])
        s = sums.setdefault(g, [0.0, 0])
        s[0] += w
        s[1] += 1
    order = list(ucfg["groups"]) + ["other", "unlabelled"]
    rows = [{"group": g, "label": ucfg["labels"].get(g, g), "tokens": round(sums[g][0]), "sessions": sums[g][1]}
            for g in order if g in sums]
    return {"total": round(sum(w for w, _ in best.values())), "sessions": len(best), "groups": rows}


def check(tier: str, at: datetime | None = None, cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    at = at or datetime.now(timezone.utc)
    order = list(cfg["tier_order"])
    if tier not in order:
        raise ValueError(f"tier must be one of {order}")
    budget = ceiling_pct(at, cfg)
    out = {"tier": tier, "budget_pct": budget, "used_pct": None, "calibrated": False}
    if (config.ROOT / cfg["pause_file"]).exists():
        return out | {"ok": False, "allowed": "baseline", "reason": "ops/PAUSE exists: baseline only"}
    tokens, n = week_use(at, cfg)
    out["weighted_tokens"], out["sessions"] = round(tokens), n
    k = cfg.get("weighted_tokens_per_weekly_pct")
    if not k:
        return out | {"ok": True, "allowed": tier,
                      "reason": "uncalibrated: weekly % unknown until E16 (level 3.5); every tier allowed"}
    used = tokens / float(k)
    share = used / budget
    out |= {"used_pct": round(used, 2), "calibrated": True, "share_of_budget": round(share, 3)}
    limits = cfg["refuse_above"]
    for t in order[order.index(tier):]:
        if t not in limits or share <= float(limits[t]):
            ok = t == tier
            why = (f"{tier} allowed: {share:.0%} of this week's budget used" if ok else
                   f"{tier} refused above {float(limits[tier]):.0%} of the budget ({share:.0%} used); drop to {t}")
            return out | {"ok": ok, "allowed": t, "reason": why}
    return out | {"ok": False, "allowed": "baseline", "reason": "every tier refused; baseline only"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb budget")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--tier", required=True)
    c.add_argument("--at", default=None, help="UTC time, for tests and replays")
    a = ap.parse_args(argv)
    try:
        at = datetime.strptime(a.at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if a.at else None
        res = check(a.tier, at)
    except (ValueError, KeyError, OSError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 2
    print(json.dumps(res))
    return 0 if res["ok"] else 10


if __name__ == "__main__":
    sys.exit(main())
