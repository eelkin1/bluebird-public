"""The desk room of a briefing run (level R1 segment 12): one card, `desk/<case>/<run>` (run id lower-cased).

- **seats**: each staffed seat's last-round memo: its summary (bottom line), its gut call per event, its moves (the
  mechanism, the size code applied, the Red Team's verdict, whether the Chief kept it and why), whether its gut call
  dissents from the team's number, its evidence lines, what would change its mind and its gaps.
- **red_team**: the Red Team's verdict, audit findings and bust stories.
- **chief**: the Chief's decisions on each move (accept.json) and notes.
- **path**: per event, how the number went from the baseline to the team's (each move alone, all together, the cap
  on total change, the team's number).

Every number is rendered here by code (bb.render); seats' `{{ref:...}}` placeholders are filled from the case's data.
A placeholder that no longer resolves shows as "(n/a)" rather than stopping the room.

    python -m bb.deskroom show --case CASE --run RUN
    python -m bb.deskroom card --case CASE --run RUN --batch out/<name>.json [--writer W]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config  # noqa: E402

RUN_DESK = re.compile(r"^d(\d{8}T\d{6}Z)$")


def settings() -> dict:
    return config.load("deskroom")


def _read(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _pct(p) -> int | None:
    from bb import render
    return None if p is None else render.display_pct(float(p))


def text(s: str | None, case: str, run: str, root: Path) -> str:
    """Seat text with its placeholders filled by code; a placeholder that fails shows as (n/a)."""
    from bb import refs, render
    if not s:
        return ""

    def sub(m):
        try:
            val, kind, _ = refs.resolve(m["ref"], case, run, root / "cases")
            f = m["fmt"]
            if f == "pct" and m["ref"].endswith(".share"):
                f = "share"
            return render.fmt(val, f, kind)
        except Exception:  # noqa: BLE001 - one stale reference never hides the room
            return "(n/a)"
    return refs.PLACEHOLDER.sub(sub, str(s))


def mechanism(code: str) -> dict:
    row = (config.load("mechanisms").get("mechanisms") or {}).get(code) or {}
    return {"name": code.replace("_", " ").capitalize(), "about": row.get("about"),
            "registered": bool(row)}


def size(move: dict) -> str | None:
    """The move's size as code applied it (capped), else as the seat proposed it."""
    from bb import units
    form = move.get("form")
    if form == "degF_shift":
        k = move.get("delta_k")
        if k is None and move.get("magnitude") is not None:
            k = float(move["magnitude"]) * 5.0 / 9.0
        return None if k is None else units.render_delta(k)
    if form == "hours_shift":
        s = move.get("shift_s")
        h = s / 3600 if s is not None else move.get("magnitude")
        return None if h is None else f"{float(h):+g} h"
    if form == "spread_change":
        f = move.get("factor", move.get("magnitude"))
        return None if f is None else f"spread ×{float(f):g}"
    if form == "scenario_reweight":
        r = move.get("ratio", move.get("magnitude"))
        return None if r is None else f"odds ×{float(r):g}"
    return None


def _scout_memo(rdir: Path) -> dict | None:
    """The Scout files scout.json (graded outside reports), not a memo. Shown as a one-line summary."""
    sc = _read(rdir / "scout.json")
    if sc is None:
        return None
    n = len(sc.get("items") or [])
    line = (f"Brought {n} outside report{'s' if n != 1 else ''} the feeds miss (unofficial, quoted as written)."
            if n else "Searched for outside reports and expert voices the feeds miss; found nothing worth adding.")
    return {"bottom_line": line}


def _editor_memo(rdir: Path) -> dict | None:
    """The Standards Editor files editor.json (its read of the briefing), not a memo."""
    ed = _read(rdir / "editor.json") or {}
    rep = ed.get("reply") if isinstance(ed.get("reply"), dict) else None
    if not rep:
        return None
    n = len(rep.get("fixes") or [])
    verdict = {"approve": "Approved the briefing", "send_back": "Sent the briefing back"}.get(
        str(rep.get("verdict")), "Read the briefing")
    line = f"{verdict} as you'll read it" + (f", with {n} wording fix{'es' if n != 1 else ''}." if n else ".")
    note = str(rep.get("note") or "").strip()
    return {"bottom_line": line + (" " + note if note else "")}


def _last_memo(rdir: Path, seat: str) -> tuple[dict | None, int]:
    if seat in ("red-team", "wildcard"):     # the challenge seats file under challenge/, not memos/
        m = _read(rdir / "challenge" / f"{seat}.json")
        return m, 1 if m else 0
    if seat == "scout":
        return _scout_memo(rdir), 1
    if seat == "standards-editor":
        return _editor_memo(rdir), 1
    for n in (2, 1):
        m = _read(rdir / "memos" / f"r{n}" / f"{seat}.json")
        if m:
            return m, n
    return None, 0


def room(case: str, run: str, root: Path | None = None) -> dict:
    root = root or config.ROOT
    c = settings()
    from bb import case as bbcase
    rdir = bbcase.run_dir(case, run, root / "cases")
    if not rdir.is_dir():
        raise FileNotFoundError(f"no run {case}/{run}")
    q = _read(rdir.parent.parent / "question.json") or {}
    staff = _read(rdir / "staff.json") or {}
    asm = _read(rdir / "assembled.json") or _read(rdir / "assembled-provisional.json") or {}
    acc = _read(rdir / "accept.json") or _read(rdir / "accept-provisional.json") or {}
    base = _read(rdir / "baseline.json") or {}
    team = {e["event"]: e.get("p_team", e.get("p_base")) for e in asm.get("events", [])}
    for e in base.get("events", []):
        team.setdefault(e["event"], e.get("p_base"))
    applied = {(m.get("seat"), m.get("mechanism_code"), m.get("event")): m
               for e in asm.get("events", []) for m in e.get("moves", [])}
    decided = {(m.get("seat"), m.get("mechanism_code"), m.get("event")): m for m in acc.get("moves", [])}

    seats = []
    for s in staff.get("seats", []):
        name = s["seat"]
        memo, rnd = _last_memo(rdir, name)
        gut = [{"event": e.get("id"), "pct": _pct((e.get("judgment") or {}).get("p"))}
               for e in (memo or {}).get("events", []) if (e.get("judgment") or {}).get("p") is not None]
        moves = []
        for mv in (memo or {}).get("moves", []):
            key = (name, mv.get("mechanism_code"), mv.get("event"))
            a, d = applied.get(key, {}), decided.get(key, {})
            moves.append({"event": mv.get("event"), "code": mv.get("mechanism_code"),
                          "mechanism": mechanism(mv.get("mechanism_code") or "")["name"],
                          "about": mechanism(mv.get("mechanism_code") or "")["about"],
                          "target": mv.get("target"), "size": size({**mv, **a}),
                          "capped": bool(a.get("capped")), "verdict": d.get("red_team") or a.get("red_team"),
                          "accepted": d.get("accepted", a.get("accepted")), "reason": d.get("reason", a.get("reason")),
                          "status": a.get("status"), "alone_pct": _pct(a.get("p_alone"))})
        dissent = []
        for g in gut:
            t = _pct(team.get(g["event"]))
            if t is not None and g["pct"] is not None and abs(g["pct"] - t) >= int(c["dissent_points"]):
                dissent.append({"event": g["event"], "gut_pct": g["pct"], "team_pct": t})
        ev = [{"eid": e.get("eid"), "kind": e.get("kind"), "ref": e.get("ref"),
               "text": text(e.get("text"), case, run, root)}
              for e in (memo or {}).get("evidence", [])][: int(c["evidence_max"])]
        seats.append({
            "seat": name, "name": c["seat_names"].get(name, name.replace("-", " ").title()),
            "model": s.get("model"), "effort": s.get("effort"), "why_staffed": s.get("why"),
            "role": "red_team" if name == "red-team" else "analyst", "round": rnd, "filed": memo is not None,
            "memo_summary": text((memo or {}).get("bottom_line"), case, run, root),
            "gut": gut, "moves": moves, "dissent": dissent, "evidence": ev,
            "evidence_refs": sorted({e["ref"] for e in ev if e.get("ref")}),
            "what_would_change": [text(w.get("text") if isinstance(w, dict) else w, case, run, root)
                                  for w in (memo or {}).get("what_would_change", [])],
            "gaps": [text(g, case, run, root) for g in (memo or {}).get("gaps", [])]})

    rt = _read(rdir / "challenge" / "red-team.json") or {}
    extra = rt.get("seat_extra") or {}
    red = None if not rt else {
        "verdict": text(rt.get("bottom_line"), case, run, root),
        "audit_findings": [text(x, case, run, root) for x in extra.get("audit_findings", [])],
        "bust_stories": [text(b.get("story") if isinstance(b, dict) else b, case, run, root)
                         for b in extra.get("bust_stories", [])],
        "verdicts": [{"seat": m.get("seat"), "code": m.get("mechanism_code"), "event": m.get("event"),
                      "verdict": m.get("red_team")} for m in acc.get("moves", []) if m.get("red_team")]}
    chief = {"decisions": [{"seat": m.get("seat"), "code": m.get("mechanism_code"), "event": m.get("event"),
                            "accepted": m.get("accepted"), "reason": m.get("reason")} for m in acc.get("moves", [])],
             "notes": [str(n) for n in acc.get("notes", [])]}

    words = {e["id"]: e.get("wording") for e in q.get("events", [])}
    path = []
    for e in asm.get("events", []) or [{"event": b["event"], "p_base": b.get("p_base")} for b in base.get("events", [])]:
        steps = [{"label": "Baseline", "pct": _pct(e.get("p_base")), "kind": "baseline"}]
        for m in e.get("moves", []):
            if m.get("status") == "applied" or m.get("accepted"):
                steps.append({"label": f"{mechanism(m.get('mechanism_code') or '')['name']} "
                                       f"({c['seat_names'].get(m.get('seat'), m.get('seat'))}), alone",
                              "pct": _pct(m.get("p_alone")), "kind": "move"})
        if len(e.get("moves", [])) > 1 and e.get("p_before_backstop") is not None:
            steps.append({"label": "All moves together", "pct": _pct(e["p_before_backstop"]), "kind": "together"})
        if e.get("backstop_hit"):
            steps.append({"label": "Cap on total change", "pct": _pct(e.get("p_team")), "kind": "cap"})
        steps.append({"label": "Team", "pct": _pct(e.get("p_team", e.get("p_base"))), "kind": "team"})
        path.append({"event": e["event"], "wording": words.get(e["event"]), "label": e.get("label"),
                     "steps": [s for s in steps if s["pct"] is not None]})

    m = RUN_DESK.match(run)
    issued = None if not m else datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").strftime("%Y-%m-%dT%H:%M:%SZ")
    from bb import seatlive
    fl = seatlive.follows_of(case, root)
    return {"follows": None if not fl else {k: fl.get(k) for k in ("case", "run", "seats", "kind", "text")},
            "case": case, "run_id": run, "question": q.get("question"), "tier": staff.get("tier") or q.get("tier"),
            "night_desk": bool(staff.get("night_desk")), "issued_utc": issued,
            "events": [{"event": k, "wording": v, "team_pct": _pct(team.get(k))} for k, v in words.items()],
            "seats": seats, "red_team": red, "chief": chief, "path": path}


def card_id(case: str, run: str) -> str:
    """`desk/<case>/<run>`, the run id lower-cased (card ids are lower case; the payload keeps the real run id)."""
    return f"desk/{case}/{run.lower()}"


def card(case: str, run: str, now: datetime, root: Path | None = None, version: str | None = None,
         writer: str = "desk-briefing") -> dict:
    return cards.validate_card({
        "card_id": card_id(case, run), "version": cards.CONTRACT_VERSION,
        "issued_utc": cards.utc_text(now), "stale_after_utc": cards.utc_text(now + timedelta(days=3650)),
        "desk_version": version or cards.desk_version(), "writer": writer, "model_runs": [],
        "payload": room(case, run, root)})


def desk_runs(root: Path, now: datetime, days: int) -> list[tuple[str, str]]:
    """(case, run) of every desk run started in the last `days`, newest first."""
    since = now - timedelta(days=days)
    out = []
    for d in (root / "cases").glob("*/runs/d*"):
        m = RUN_DESK.match(d.name)
        if not m or not (d / "staff.json").is_file():
            continue
        t = datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        if since <= t <= now:
            out.append((t, d.parent.parent.name, d.name))
    return [(c, r) for _, c, r in sorted(out, reverse=True)]


def written(root: Path) -> set[tuple[str, str]]:
    out = set()
    for f in (root / "ops" / "runs" / "sweep").glob("*.jsonl"):
        for line in f.read_text().splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("action") == "desk_room" and d.get("ok"):
                out.add((d.get("case"), d.get("desk_run")))
    return out


def due(root: Path, now: datetime) -> list[tuple[str, str]]:
    c = settings()
    done = written(root)
    return [x for x in desk_runs(root, now, int(c["backfill_days"])) if x not in done][: int(c["backfill_per_hour"])]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.deskroom", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("show", "card"):
        s = sub.add_parser(name)
        s.add_argument("--case", required=True)
        s.add_argument("--run", required=True)
        if name == "card":
            s.add_argument("--batch", required=True)
            s.add_argument("--writer", default="desk-briefing")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "show":
            print(json.dumps(room(a.case, a.run), indent=1, ensure_ascii=False))
            return 0
        if not re.fullmatch(r"out/[a-z0-9_.-]+\.json", a.batch):
            raise ValueError("--batch must be out/<name>.json")
        c = card(a.case, a.run, datetime.now(timezone.utc), writer=a.writer)
        cards.add_to_batch(config.ROOT / a.batch, c)
        print(json.dumps({"ok": True, "card_id": c["card_id"], "seats": len(c["payload"]["seats"])}))
        return 0
    except (FileNotFoundError, cards.Invalid, ValueError, KeyError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
