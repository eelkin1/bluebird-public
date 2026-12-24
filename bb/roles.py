"""The roles that aren't judged by a chance of their own, and whether the arguing helps (level P2; the measures are fixed in
ops/prereg/forecaster-records.md). bb.standings puts this beside the forecasters' scores.

A **gain** is one squared miss minus another on the same settled question: above zero means the change helped. Each
question counts once, with the last briefing before it settled; each gain comes with its questions and spells (bb.records).
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from bb import records

OBJECT = {"rebut", "resize"}


def _json(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _runs(root: Path) -> list[Path]:
    return sorted(d for d in (root / "cases").glob("*/runs/*") if d.is_dir() and not d.parents[1].name.startswith("kville"))


def gain(got: list[tuple[str, float, float, int]]) -> dict | None:
    """[(spell, before, after, happened)] -> the mean gain with its counts."""
    if not got:
        return None
    from bb import standings
    g = [(a - y) ** 2 - (b - y) ** 2 for _, a, b, y in got]
    return {"margin": standings.spread([(s.split(":")[-1], x) for (s, *_), x in zip(got, g)]), "gain": round(sum(g) / len(g), 4), "helped": sum(x > 1e-9 for x in g), "hurt": sum(x < -1e-9 for x in g), "n": len(g), "spells": len({s for s, *_ in got})}


def settled(rows: list[dict]) -> dict[tuple[str, str], dict]:
    """{(case, question): a scored row}, for the outcome and the spell."""
    return {(r["case"], r["question"]): r for r in rows if r["status"] == "scored" and r["case"] and r["question"]}


def verdicts(run: Path, provisional: dict) -> list[dict]:
    """The Red Team's verdict on each move of the draft. A verdict may name no event; it then covers that move everywhere."""
    memo = _json(run / "challenge" / "red-team.json") or {}
    said = [v for v in (memo.get("seat_extra") or {}).get("move_verdicts") or [] if isinstance(v, dict)]
    out = []
    for e in provisional.get("events") or []:
        for m in e.get("moves") or []:
            v = next((v for v in said if v.get("seat") == m["seat"] and v.get("mechanism_code") == m["mechanism_code"]
                      and v.get("event") in (None, e["event"])), None)
            if v and m.get("p_alone") is not None and e.get("p_base") is not None:
                out.append({"event": e["event"], "verdict": v.get("verdict"), "p_base": e["p_base"], "p_alone": m["p_alone"]})
    return out


def red_team(root: Path, done: dict) -> dict:
    counts, stood, objected = Counter(), [], []
    for run in _runs(root):
        case = run.parents[1].name
        for v in verdicts(run, _json(run / "assembled-provisional.json") or {}):
            counts["objected" if v["verdict"] in OBJECT else "let stand"] += 1
            if r := done.get((case, v["event"])):
                (objected if v["verdict"] in OBJECT else stood).append((r["spell"], v["p_base"], v["p_alone"], r["happened"]))
    return {"moves": dict(counts), "let_stand": gain(stood), "objected_to": gain(objected)}


def wildcard(root: Path) -> dict:
    from bb import whatifs
    raised, got = whatifs.raised(root / "cases"), whatifs.recorded(root / "ledger")
    s = [r for r in got.values() if r["status"] == "verified"]
    words = sum(len(((_json(f) or {}).get("seat_extra") or {}).get("s_other") or []) for f in (root / "cases").glob("*/runs/*/challenge/wildcard.json"))
    return {"in_words": words, "checkable": len(raised), "settled": len(s), "happened": sum(bool(r["hit"]) for r in s),
            "expected": round(sum(r["p"] for r in s), 2) if s else None}


def scout(root: Path) -> dict:
    n = Counter()
    for run in _runs(root):
        d = _json(run / "scout.json")
        if d:
            n["runs"] += 1
            for k in ("items", "dropped", "suspect"):
                n[k] += len(d.get(k) or [])
    return {**{k: n[k] for k in ("runs", "items", "dropped", "suspect")}, "truth_measured": False}


def editor(root: Path) -> dict:
    n = Counter()
    for run in _runs(root):
        d = _json(run / "editor.json")
        if not d or not isinstance(d.get("reply"), dict):
            continue
        n["read"] += 1
        fixes = len(d["reply"].get("fixes") or [])
        n["fixes"] += fixes
        if d["reply"].get("verdict") == "send_back":
            n["sent_back"] += 1
            a, b = (run / x for x in ("briefing.prev.md", "briefing.md"))
            n["changed"] += a.is_file() and b.is_file() and a.read_text() != b.read_text()
    return {k: n[k] for k in ("read", "sent_back", "fixes", "changed")}


def _last(rows: list[dict], name: str, rnd: int | None = None) -> dict[tuple, dict]:
    """{(case, question): that issuer's row from the case's last run}."""
    out: dict[tuple, dict] = {}
    for r in rows:
        if r["who"] == name and r["status"] == "scored" and r["case"] and (rnd is None or r["round"] == rnd) and r["lead"] != "open" and r["weather"] != "grace":
            k = (r["case"], r["question"])
            if k not in out or r["run"] >= out[k]["run"]:
                out[k] = r
    return out


def step(rows: list[dict], a: str, b: str) -> dict | None:
    """Did going from issuer a's number to b's help, in the same run?"""
    before, after = _last(rows, a), _last(rows, b)
    return gain([(after[k]["spell"], before[k]["p"], after[k]["p"], after[k]["happened"]) for k in after if k in before and before[k]["run"] == after[k]["run"]])


def chief(rows: list[dict]) -> dict:
    team = _last(rows, "desk_team")
    says: dict[tuple, dict[str, tuple[int, float]]] = defaultdict(dict)       # each analyst's last chance in that run
    for r in rows:
        k = (r["case"], r["question"])
        if r["group"] == "analyst" and k in team and r["run"] == team[k]["run"] and (r["who"] not in says[k] or r["round"] >= says[k][r["who"]][0]):
            says[k][r["who"]] = (r["round"], r["p"])
    crowd = [(team[k]["spell"], sum(p for _, p in v.values()) / len(v), team[k]["p"], team[k]["happened"]) for k, v in says.items() if len(v) >= 2]
    return {"against_start": step(rows, "desk_baseline", "desk_team"), "against_draft": step(rows, "draft", "desk_team"), "against_average": gain(crowd)}


def arguing(root: Path, rows: list[dict], done: dict) -> dict:
    """Round two against round one for each forecaster, and the team's number with each forecaster's moves taken out."""
    c, rounds, without = records.cfg(), {}, defaultdict(list)
    pooled: list = []
    for w, info in c["who"].items():
        if info["group"] == "analyst":
            one, two = _last(rows, w, 1), _last(rows, w, 2)
            got = [(two[k]["spell"], one[k]["p"], two[k]["p"], two[k]["happened"]) for k in two if k in one and one[k]["run"] == two[k]["run"]]
            pooled += got
            if g := gain(got):
                rounds[w] = g
    final = {(r["case"], r["question"]): r["run"] for r in _last(rows, "desk_team").values()}
    for run in _runs(root):
        case = run.parents[1].name
        for e in (_json(run / "assembled.json") or {}).get("events") or []:
            r, p = done.get((case, e["event"])), e.get("p_team")
            if r is None or final.get((case, e["event"])) != run.name or not p or not 0 < p < 1:
                continue
            by: dict[str, float] = defaultdict(float)
            for m in e.get("moves") or []:
                by[m["seat"]] += float(m.get("logodds_scaled") or 0)
            for seat, x in by.items():
                if x:
                    without[seat].append((r["spell"], 1 / (1 + math.exp(-(math.log(p / (1 - p)) - x))), p, r["happened"]))
    enough = c["show_from_spells"]                # one forecaster's own line is a small score: from 50 spells, like the rest
    moves = {s: gain(g) for s, g in without.items()}
    return {"all_rounds": gain(pooled), "all_moves": gain([x for g in without.values() for x in g]),
            "rounds": {w: g for w, g in rounds.items() if g["spells"] >= enough}, "moves": {s: g for s, g in moves.items() if g["spells"] >= enough}}


def cost(root: Path) -> dict:
    """{seat: {"runs", "weighted_tokens" and "minutes" a run}} from the runs that saved who did what."""
    from bb import budget
    got: dict[str, list] = defaultdict(list)
    for f in (root / "cases").glob("*/runs/*/seats_used.json"):
        for seat, r in ((_json(f) or {}).get("seats") or {}).items():
            if r.get("models"):
                got[seat].append((budget.weighted({"by_model": r["models"]}), r.get("minutes")))
    out = {}
    for seat, xs in got.items():
        mins = [m for _, m in xs if m is not None]
        out[seat] = {"runs": len(xs), "weighted_tokens": round(sum(t for t, _ in xs) / len(xs)), "minutes": round(sum(mins) / len(mins), 1) if mins else None}
    return out


def report(root: Path, rows: list[dict]) -> dict:
    done = settled(rows)
    return {"red-team": red_team(root, done), "wildcard": wildcard(root), "scout": scout(root), "chief": chief(rows), "standards-editor": editor(root),
            "arguing": arguing(root, rows, done), "cost": cost(root)}
