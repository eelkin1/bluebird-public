"""`python -m bb.deskstats`: the level 3.5 scorecard for live briefings (Implementation Plan 3.5,
Product Document sections 8, 23 and 25; JC-81 for the rating).

    python -m bb.deskstats --case C1 [--case C2 ...] [--write]

`--write` saves the result to `ops/runs/deskstats/<stamp>.json` (run-unique path).
Exit 0. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config  # noqa: E402
from bb.output import atomic_write  # noqa: E402


def _t(s: str | None) -> datetime | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def _txt(t: datetime | None) -> str | None:
    return None if t is None else t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _jsonl(path: Path) -> list[dict]:
    out = []
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


def _cfg() -> dict:
    return config.load("deskstats")


def sessions(root: Path) -> list[dict]:
    """[{session_id, start}] from the SessionStart records, oldest first."""
    out = []
    for p in sorted((root / "ops" / "runs" / "sessions").glob("*.json")):
        d = _json(p) or {}
        if d.get("session_id") and _t(d.get("ts")):
            out.append({"session_id": d["session_id"], "start": _t(d["ts"])})
    return sorted(out, key=lambda s: s["start"])


def usage(root: Path, session_id: str) -> dict | None:
    d = _json(root / "ops" / "runs" / "usage" / f"{session_id}.json")
    if not d:
        return None
    return {"models": sorted(d.get("by_model", {})), "totals": d.get("totals", {}), "source": d.get("source")}


def pick(sess: list[dict], lo: datetime, hi: datetime, latest: bool) -> dict | None:
    got = [s for s in sess if lo <= s["start"] <= hi]
    if not got:
        return None
    return got[-1] if latest else got[0]


def refusals(root: Path, session_id: str | None) -> dict:
    """Seat calls the hook denied in this session, per seat (the Chief's own are not counted)."""
    c: Counter = Counter()
    if session_id:
        for d in _jsonl(root / "ops" / "runs" / "audit" / f"{session_id}.jsonl"):
            if d.get("decision") == "denied" and d.get("agent_type"):
                c[d["agent_type"]] += 1
    return dict(sorted(c.items()))


def tool_records(root: Path, case_id: str, lo: datetime, hi: datetime) -> dict:
    c: Counter = Counter()
    for p in (root / "cases" / case_id / "data").glob("*.json"):
        d = _json(p) or {}
        t = _t(d.get("retrieved_utc"))
        if d.get("command") and t and lo <= t <= hi:
            c[d["command"]] += 1
    return dict(sorted(c.items()))


def case_stats(case_id: str, root: Path | None = None) -> dict:
    root = root or config.ROOT
    cdir = root / "cases" / case_id
    q = _json(cdir / "question.json") or {}
    ph = _json(cdir / "phase.json") or {}
    hist = ph.get("history", [])
    asked = _t(q.get("asked_utc"))
    intake = next((h["run_id"] for h in hist if h.get("phase") == "framed"), None)
    pub = next((h for h in reversed(hist) if h.get("phase") == "published"), None)
    desk = pub["run_id"] if pub and pub.get("run_id") != intake else None
    published = _t(pub["at_utc"]) if pub else None
    cfg = _cfg()
    sess = sessions(root)
    notes: list[str] = []

    # Quick take.
    qlint = [d for d in _jsonl(cdir / "runs" / str(intake) / "lint.jsonl") if d.get("quick") and d.get("ok")]
    quick_at = _t(qlint[-1]["utc"]) if qlint else None
    before = timedelta(seconds=float(cfg["session_match"]["intake_before_s"]))
    after = timedelta(seconds=float(cfg["session_match"]["intake_after_s"]))
    # Hand-off first: the desk session starts seconds after it and must never count as the intake.
    fire = next((d for d in _jsonl(root / "ops" / "runs" / "fires" / f"{intake}.jsonl") if d.get("ok")), None)
    fired = _t(fire["utc"]) if fire else None
    s_in = None
    if asked:
        hi = asked + after
        if fired:
            hi = min(hi, fired - timedelta(seconds=1))
        s_in = pick(sess, asked - before, hi, latest=True)
    start = s_in["start"] if s_in else asked
    if not s_in:
        notes.append("intake session not found; quick take timed from asked_utc")
    quick_s = (quick_at - start).total_seconds() if quick_at and start else None

    # Desk session and push.
    s_desk = None
    if fired:
        s_desk = pick(sess, fired - timedelta(seconds=10), (published or fired) + timedelta(minutes=1), latest=False)
    alert = _json(root / "alerts" / f"brief-{case_id}-{desk}.json") if desk else None
    sent = _t((alert or {}).get("sent_utc"))
    push_s = (sent - fired).total_seconds() if sent and fired else None
    dlint = _jsonl(cdir / "runs" / str(desk) / "lint.jsonl") if desk else []
    dlint = [d for d in dlint if not d.get("quick")]
    first_try = dlint[0].get("ok") if dlint else None
    bi = _json(cdir / "runs" / str(desk) / "baseline_inputs.json") if desk else None

    sessions_used = {}
    for role, s in (("intake", s_in), ("desk", s_desk)):
        if s:
            sessions_used[role] = {"session_id": s["session_id"], "start_utc": _txt(s["start"]),
                                   "usage": usage(root, s["session_id"])}
    end = published or sent or quick_at or asked
    rating = next((r for r in cfg.get("ratings") or [] if r.get("case") == case_id), {})
    return {
        "case": case_id, "tier": q.get("tier"), "question": q.get("question"),
        "asked_utc": _txt(asked), "intake_run": intake, "desk_run": desk,
        "quick_take_s": quick_s, "handoff_utc": _txt(fired), "published_utc": _txt(published),
        "push_sent_utc": _txt(sent), "push_s": push_s, "lint_first_try": first_try,
        "partial": (bi or {}).get("partial"), "sessions": sessions_used,
        "seat_refusals": refusals(root, s_desk["session_id"] if s_desk else None),
        "tools": tool_records(root, case_id, asked, end + timedelta(minutes=1)) if asked and end else {},
        "standin_rating": rating.get("standin"), "helpful": rating.get("helpful"), "notes": notes,
    }


def tier_tokens(cases: list[dict]) -> dict:
    """Per tier: tokens of each measured briefing (intake + desk sessions), by kind."""
    out: dict = {}
    for c in cases:
        tot: Counter = Counter()
        for s in c["sessions"].values():
            for k, v in ((s.get("usage") or {}).get("totals") or {}).items():
                tot[k] += int(v)
        if tot:
            out.setdefault(c["tier"] or "?", []).append({"case": c["case"], **dict(tot)})
    return out


def bars(cases: list[dict], cfg: dict | None = None) -> list[dict]:
    """The Stage 3 done-when rows, each PASS / PARTIAL / FAIL / PENDING (rigor addendum R3)."""
    cfg = cfg or _cfg()
    b = cfg["bars"]
    need = int(b["briefings"])
    rows = []
    ratings = [c for c in cases if c["standin_rating"] is not None and c["helpful"] is not None]
    if len(ratings) < need:
        st = "PENDING"
    else:
        hi = sum(1 for c in ratings if c["standin_rating"] >= b["standin_min"])
        ok = sum(1 for c in ratings if c["helpful"])
        st = "PASS" if hi >= b["rated_of"] and ok >= b["rated_of"] else "FAIL"
    rows.append({"bar": "rating (JC-81): stand-in 4+ and Owner helpful, each on 2 of 3", "gate": True, "status": st,
                 "detail": [(c["case"], c["standin_rating"], c["helpful"]) for c in cases]})
    qs = [c["quick_take_s"] for c in cases if c["quick_take_s"] is not None]
    if len(qs) < need:
        st, med = "PENDING", (statistics.median(qs) if qs else None)
    else:
        med = statistics.median(qs)
        st = "PASS" if med <= b["quick_median_s"] else "FAIL"
    rows.append({"bar": "quick take within 2 minutes, median", "gate": True, "status": st, "detail": med})
    tiers = tier_tokens(cases)
    have = [t for t in b["tiers"] if t in tiers]
    e16 = cfg.get("e16") or {}
    if len(have) == len(b["tiers"]) and e16.get("before_pct") is not None and e16.get("after_pct") is not None:
        st = "PARTIAL"  # the night desk tier waits for level 4.4 (open decision 2)
    else:
        st = "PENDING"
    rows.append({"bar": "usage per tier recorded (night desk PARTIAL until 4.4)", "gate": True, "status": st,
                 "detail": {"tiers_measured": have, "e16": e16}})
    lint = [c["lint_first_try"] for c in cases if c["lint_first_try"] is not None]
    st = "PENDING" if len(lint) < need else ("PASS" if sum(lint) >= b["rated_of"] else "FAIL")
    rows.append({"bar": "bb lint passes first try on 2 of 3 (reported)", "gate": False, "status": st, "detail": lint})
    ps = [c["push_s"] for c in cases if c["push_s"] is not None]
    st = "PENDING" if len(ps) < need else ("PASS" if all(p <= b["push_max_s"] for p in ps) else "FAIL")
    rows.append({"bar": "full briefing pushed within 40 minutes (reported)", "gate": False, "status": st, "detail": ps})
    return rows


def _fmt_s(s: float | None) -> str:
    return "?" if s is None else f"{int(s // 60)} min {int(s % 60):02d} s"


def report(cases: list[dict], rows: list[dict]) -> list[str]:
    lines = ["Live briefings"]
    for c in cases:
        tok = sum(sum(((s.get("usage") or {}).get("totals") or {}).values()) for s in c["sessions"].values())
        lines.append(f"- {c['case']} ({c['tier']}): quick take {_fmt_s(c['quick_take_s'])}; push {_fmt_s(c['push_s'])}"
                     f" after hand-off; lint first try {c['lint_first_try']}; partial {c['partial']}; tokens {tok:,};"
                     f" refusals {c['seat_refusals'] or 'none'}; stand-in {c['standin_rating']}; helpful {c['helpful']}")
        wn3 = {k: v for k, v in c["tools"].items() if k.startswith("bb wn3")}
        lines.append(f"  tools: {c['tools'] or 'none'}; WeatherNext: {wn3 or 'none'}")
        for n in c["notes"]:
            lines.append(f"  note: {n}")
    lines.append("Bars")
    for r in rows:
        lines.append(f"- {r['status']:8} {'gate' if r['gate'] else 'report'}  {r['bar']}")
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.deskstats")
    ap.add_argument("--case", action="append", required=True)
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    cases = [case_stats(c) for c in a.case]
    rows = bars(cases)
    sys.stdout.write("\n".join(report(cases, rows)) + "\n")
    if a.write:
        now = datetime.now(timezone.utc)
        path = config.ROOT / "ops" / "runs" / "deskstats" / f"{now:%Y%m%dT%H%M%SZ}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps({"measured_utc": _txt(now), "cases": cases, "bars": rows},
                                      indent=1, sort_keys=True).encode() + b"\n")
        sys.stdout.write(f"wrote {path.relative_to(config.ROOT)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
