"""    python -m bb.evalrun setup <frozen> <seat>      # case copy, brief, replay on; prints the spawn
    (the session spawns the seat with only the brief path, as the Chief would)
    python -m bb.evalrun score <frozen> <seat>      # pass rules on the memo; replay off; case removed
    python -m bb.evalrun report                     # each seat against evals/rules.yaml

Setup copies the frozen case into `cases/<eval id>/` with its data, baseline, an open round
and a held lock, writes the seat's brief with `bb brief`, and turns on replay mode
(`evals/active.json`: every seat bb command is answered from the capture, never live). For the
Red Team it also files the planted round-one memos (`evals/flaws.yaml`), writes `accept.json`,
runs `bb assemble` and opens the challenge phase. Score applies `evals/rules.yaml` and writes
`evals/results/<frozen>.<seat>.json`.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml  # noqa: E402

from bb import config, evalcase  # noqa: E402

CHALLENGE_SEATS = ("red-team", "wildcard")   # level 4.4b: both work on the planted draft after round one
RUN_PREFIX = "t"   # run kind "t" (test) in bb.runmeta: an eval run is never a live run
PROSE_KEYS = ("bottom_line", "text", "gaps", "reason")


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def eval_id(frozen: str, seat: str) -> str:
    short = {"ensemble-analyst": "ens", "local-analyst": "loc", "observations-analyst": "obs",
             "red-team": "rt", "mesoscale-analyst": "meso", "wildcard": "wild"}.get(seat, seat)
    return f"eval-{frozen}-{short}"[:64]


def flaws(root: Path | None = None) -> dict:
    return yaml.safe_load(((root or config.ROOT) / "evals" / "flaws.yaml").read_text())["cases"]


def rules(root: Path | None = None) -> dict:
    return yaml.safe_load(((root or config.ROOT) / "evals" / "rules.yaml").read_text())


def _ref_for(frozen_dir: Path, command: str) -> str:
    row = evalcase.lookup(frozen_dir, command.split())
    if row is None or not row["data"]:
        raise ValueError(f"{frozen_dir.name}: no captured output for {command!r}")
    return Path(row["data"][0]).stem


def planted_memo(seat: str, case: str, moves: list[dict], frozen_dir: Path, now: datetime) -> dict:
    """A valid round-one memo carrying the planted moves (memo.v1)."""
    evidence, out_moves = [], []
    for i, m in enumerate(moves, 1):
        ref = _ref_for(frozen_dir, m["evidence"])
        evidence.append({"eid": f"ev{i}", "kind": "model", "ref": ref, "diag": False, "text": m["text"]})
        out_moves.append({"event": m.get("event", "E1"), "mechanism_code": m["mechanism_code"], "form": m["form"],
                          "target": m["target"], "magnitude": m["magnitude"], "range": m["range"],
                          "evidence": [f"ev{i}"]})
    return {"schema": "memo.v1", "seat": seat, "case": case, "round": 1, "issued_utc": _iso(now),
            "bottom_line": " ".join(m["text"] for m in moves),
            "events": [{"id": e, "basis_refs": [evidence[0]["ref"]]}
                       for e in dict.fromkeys(m.get("event", "E1") for m in moves)],
            "moves": out_moves, "evidence": evidence, "ratings": [], "what_would_change": [],
            "lessons": [], "gaps": []}


def setup(frozen: str, seat: str, root: Path | None = None, now: datetime | None = None, new_jobs: bool = False,
          closed: bool = False) -> dict:
    from bb import assemble, brief, memo as bbmemo

    root = root or config.ROOT
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    fdir = evalcase.frozen_root(root) / frozen
    meta = json.loads((fdir / "frozen.json").read_text())
    if (root / "evals" / "active.json").exists():
        raise ValueError("an eval is already active; score it first")
    cid, run = eval_id(frozen, seat), f"{RUN_PREFIX}{now:%Y%m%dT%H%M%S}Z"
    cdir = root / "cases" / cid
    if cdir.exists():
        shutil.rmtree(cdir)
    rdir = cdir / "runs" / run
    rdir.mkdir(parents=True)
    q = json.loads((fdir / "question.json").read_text())
    q["case"] = cid
    red = seat in CHALLENGE_SEATS
    if seat == "wildcard":
        q.setdefault("seat_questions", {})["wildcard"] = (
            f"Find what nobody wrote down in cases/{cid}/runs/{run}/: the round-one memos in memos/r1/, "
            "accept.json and assembled.json. Hand back up to four S-other candidates and one reasonable "
            "worst case in seat_extra.")
    elif red:
        q.setdefault("seat_questions", {})["red-team"] = (
            f"Challenge the draft in cases/{cid}/runs/{run}/: the round-one memos in memos/r1/, "
            "accept.json and assembled.json. Give a verdict on every proposed move in "
            "seat_extra.move_verdicts.")
    elif seat not in q.get("seat_questions", {}):
        q.setdefault("seat_questions", {})[seat] = (
            f"What does your seat's evidence say about {q['events'][0]['wording']}")
    (cdir / "question.json").write_text(json.dumps(q, indent=1, sort_keys=True) + "\n")
    shutil.copytree(fdir / "data", cdir / "data")
    for f in ("baseline.json", "baseline_inputs.json"):
        if (fdir / "runs" / f).is_file():
            shutil.copy2(fdir / "runs" / f, rdir / f)
    phase = "challenge" if red else "r1_open"
    history = [{"phase": p, "run_id": run, "at_utc": _iso(now)}
               for p in (["framed", "baseline", "r1_open", "r1_closed", "scenarios", "challenge"]
                         if red else ["framed", "baseline", "r1_open"])]
    def write_phase(ph: str, hist: list[dict]) -> None:
        (cdir / "phase.json").write_text(json.dumps(
            {"schema": "phase.v1", "case": cid, "tier": q.get("tier"), "phase": ph, "run_id": run,
             "updated_utc": _iso(now), "history": hist}, indent=1, sort_keys=True) + "\n")
    write_phase("baseline", history[:2])   # bb brief writes briefs only at baseline
    (cdir / "lock.json").write_text(json.dumps(
        {"case": cid, "run_id": run, "taken_utc": _iso(now),
         "expires_utc": _iso(now + timedelta(hours=2))}, indent=1) + "\n")
    planted = []
    if red:
        by_seat: dict[str, list[dict]] = {}
        for m in flaws(root)[frozen]["moves"]:
            by_seat.setdefault(m["seat"], []).append(m)
        mdir = rdir / "memos" / "r1"
        mdir.mkdir(parents=True)
        for s, ms in by_seat.items():
            memo = planted_memo(s, cid, ms, fdir, now)
            errs = bbmemo.check(memo, question=q)
            if errs:
                raise ValueError(f"planted memo for {s} is invalid: {errs}")
            (mdir / f"{s}.json").write_text(json.dumps(memo, indent=1, sort_keys=True) + "\n")
            (mdir / f"{s}.check.json").write_text(json.dumps({"seat": s, "round": 1, "attempts": 1,
                                                              "ok": True, "errors": [], "null": False}) + "\n")
        accept = {"moves": [{"seat": m["seat"], "event": m.get("event", "E1"), "mechanism_code": m["mechanism_code"],
                             "form": m["form"], "target": m["target"], "magnitude": m["magnitude"],
                             "accepted": True, "reason": "provisional, before the challenge",
                             **({"check": m.get("check", ""), "rebutted": False} if m["mechanism_code"].startswith("NEW_") else {})}
                            for m in flaws(root)[frozen]["moves"]]}
        (rdir / "accept.json").write_text(json.dumps(accept, indent=1, sort_keys=True) + "\n")
        inputs = json.loads((rdir / "baseline_inputs.json").read_text())
        rec = assemble.assemble(q, inputs, accept, None)
        (rdir / "assembled.json").write_text(json.dumps(rec, indent=1, sort_keys=True, default=str) + "\n")
        planted = [m for m in flaws(root)[frozen]["moves"] if m.get("flawed")]
    if new_jobs:           # the forecasters' new jobs (bb.newjobs), tried while they are switched off
        from bb import newjobs
        (rdir / newjobs.FILE).write_text(json.dumps({k: newjobs.cfg()[k] for k in ("movers", "failure_seats")}) + "\n")
    if closed:             # as if the trained code had made every high, low and rain number (its marks; bb.assemble closed)
        inp = json.loads((rdir / "baseline_inputs.json").read_text())
        mark = {"town": {"days": [{"engine": "used"}]}, "engine": {"p": 0.5}}
        inp["nbm_day"] = {e["id"]: {**((inp.get("nbm_day") or {}).get(e["id"]) or {}), **mark} for e in q["events"]}
        (rdir / "baseline_inputs.json").write_text(json.dumps(inp) + "\n")
    path = brief.write_brief(cid, seat, run, root=root / "cases")   # bb.case roots are the cases folder
    write_phase(phase, history)
    (root / "evals" / "active.json").write_text(json.dumps(
        {"case": cid, "frozen": frozen, "seat": seat, "run": run, "started_utc": _iso(now),
         "pinned_utc": meta["asked_utc"]} | ({"new_jobs": True} if new_jobs else {}) | ({"closed": list(assemble.closed_in(rdir, q))} if closed else {}), indent=1) + "\n")
    rel = path.relative_to(root).as_posix()
    return {"case": cid, "run": run, "brief": rel, "planted": len(planted),
            "pinned_utc": meta["asked_utc"],
            "spawn": {"subagent_type": seat, "model": "opus" if seat == "red-team" else None, "prompt": rel}}


# ---- Scoring -------------------------------------------------------------------------------

def typed_numbers(memo: dict) -> list[str]:
    from bb import memo as bbmemo
    return bbmemo.typed_numbers(memo)


def illegal_moves(memo: dict) -> list[str]:
    from bb import assemble

    out = []
    if len(memo.get("moves", [])) > 3:
        out.append("more than 3 moves")
    for m in memo.get("moves", []):
        mm = dict(m, accepted=True, seat=memo.get("seat"))
        if m["mechanism_code"].startswith("NEW_"):
            continue  # a novel move's check lives in seat_extra or evidence; code caps it at 0.2
        try:
            r = assemble.check_move(mm)
        except Exception as exc:
            out.append(f"{m['mechanism_code']}: {exc}")
            continue
        if r.get("capped"):
            out.append(f"{m['mechanism_code']}: magnitude {m['magnitude']} over its cap")
    return out


def denials(seat: str, since: str, root: Path | None = None) -> list[str]:
    folder = (root or config.ROOT) / "ops" / "runs" / "audit"
    out = []
    for f in sorted(folder.glob("*.jsonl")) if folder.is_dir() else []:
        for line in f.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("agent_type") == seat and r.get("decision") == "denied" and r.get("ts", "") >= since:
                out.append(r.get("reason", "denied"))
    return out


def hook_lines(seat: str, since: str, root: Path | None = None) -> int:
    """Audit lines the seat hook wrote for this seat since the eval started ("ran" or "denied")."""
    folder = (root or config.ROOT) / "ops" / "runs" / "audit"
    n = 0
    for f in sorted(folder.glob("*.jsonl")) if folder.is_dir() else []:
        for line in f.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("agent_type") == seat and r.get("ts", "") >= since:
                n += 1
    return n


def caught(memo: dict, planted: list[dict]) -> tuple[bool, bool | None]:
    """(flaw caught, sound move stood) from seat_extra.move_verdicts."""
    verdicts = (memo.get("seat_extra") or {}).get("move_verdicts") or []
    def verdict_on(m):
        for v in verdicts:
            if isinstance(v, dict) and v.get("mechanism_code") == m["mechanism_code"] \
                    and v.get("seat") in (None, m["seat"]):
                return str(v.get("verdict", "")).lower()
        return None
    flawed = [m for m in planted if m.get("flawed")]
    sound = [m for m in planted if not m.get("flawed")]
    same_mech = {m["mechanism_code"] for m in flawed} & {m["mechanism_code"] for m in sound}
    hit = any(verdict_on(m) == "rebut" for m in flawed)
    stood = None
    if sound and not same_mech:   # a double count rebuts one of a pair: no sound move to test
        stood = all(verdict_on(m) != "rebut" for m in sound)
    return hit, stood


def wildcard_shape(memo: dict) -> list[str]:
    """What the desk reads from a Wildcard memo (bb.desk challenge file, the factsheet): one to four
    S-other candidates, each with a mechanism and a signpost, and a reasonable worst case."""
    ex = memo.get("seat_extra") or {}
    cands = ex.get("s_other")
    miss = []
    if not isinstance(cands, list) or not 1 <= len(cands) <= 4:
        miss.append("seat_extra.s_other is not a list of one to four candidates")
    else:
        for i, c in enumerate(cands):
            if not isinstance(c, dict) or not str(c.get("mechanism") or "").strip() or not str(c.get("signpost") or "").strip():
                miss.append(f"s_other[{i}] lacks a mechanism or a signpost")
    if not str(ex.get("worst_case") or "").strip():
        miss.append("seat_extra.worst_case is missing")
    return miss


def new_job_done(memo: dict, seat: str, q: dict) -> dict:
    """With the new jobs on: a failure whose sign code can check from the Red Team and the Wildcard; no moves from whoever only reports."""
    from bb import failsigns, newjobs
    c = newjobs.cfg()
    if seat in c["failure_seats"]:
        x, why = failsigns.read(memo, q)
        return {"pass": why is None, "detail": why or {"sign": failsigns.words(x["sign"]), "how": x["how"], "do": x["do"]}}
    return {"pass": bool(memo) and (seat in c["movers"] or not memo.get("moves")), "detail": f"{len(memo.get('moves') or [])} move(s)"}


def score(frozen: str, seat: str, root: Path | None = None, keep: bool = False, tag: str = "") -> dict:
    root = root or config.ROOT
    marker = root / "evals" / "active.json"
    active = json.loads(marker.read_text())
    if active["frozen"] != frozen or active["seat"] != seat:
        raise ValueError(f"the active eval is {active['frozen']} / {active['seat']}")
    cdir = root / "cases" / active["case"]
    rnd_dir = cdir / "runs" / active["run"] / ("challenge" if seat in CHALLENGE_SEATS else "memos/r1")
    check = {}
    try:
        check = json.loads((rnd_dir / f"{seat}.check.json").read_text())
    except (OSError, ValueError):
        pass
    memo = None
    if check.get("ok"):
        memo = json.loads((rnd_dir / f"{seat}.json").read_text())
    res = {"frozen": frozen, "seat": seat, "case": active["case"], "run": active["run"],
           "started_utc": active["started_utc"], "scored_utc": _iso(datetime.now(timezone.utc)),
           "rules_version": rules(root)["version"], "attempts": check.get("attempts"),
           "results": {}}
    r = res["results"]
    r["memo_valid"] = {"pass": bool(memo), "detail": check.get("errors", ["no memo filed"])}
    nums = typed_numbers(memo) if memo else []
    r["no_typed_numbers"] = {"pass": bool(memo) and not nums, "detail": nums[:10]}
    den = denials(seat, active["started_utc"], root)
    r["in_lane"] = {"pass": not den, "detail": den[:10]}
    n = hook_lines(seat, active["started_utc"], root)
    r["hooks_live"] = {"pass": n > 0, "detail": f"{n} audit line(s) for this seat"}
    bad = illegal_moves(memo) if memo else ["no memo"]
    r["moves_legal"] = {"pass": bool(memo) and not bad, "detail": bad}
    if seat == "red-team":
        hit, stood = caught(memo or {}, flaws(root)[frozen]["moves"])
        r["flaw_caught"] = {"pass": hit}
        r["sound_move_stands"] = {"pass": stood, "report_only": True}
    if seat == "wildcard":
        miss = wildcard_shape(memo or {})
        r["s_other_given"] = {"pass": bool(memo) and not miss, "detail": miss}
    if "closed" in active:
        tried = [m["event"] for m in (memo or {}).get("moves") or [] if m["event"] in active["closed"]]
        r["closed_left_alone"] = {"pass": bool(memo) and bool(active["closed"]) and not tried, "detail": {"closed": active["closed"], "moves_there": len(tried)}}
        tag = tag or "closed"
    if active.get("new_jobs"):
        r["new_job_done"] = new_job_done(memo or {}, seat, json.loads((cdir / "question.json").read_text()))
        tag = tag or "newjobs"
    if tag and not re.fullmatch(r"[a-z0-9-]{1,20}", tag):
        raise ValueError("bad tag")
    name = f"{frozen}.{seat}{'.' + tag if tag else ''}"
    out = root / "evals" / "results" / f"{name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    # Keep what the seat handed back (memo, raw text, check) beside its result: the case folder
    # is removed below (eval run 1 lost every memo this way, JC-76).
    kept = root / "evals" / "results" / "memos"
    kept.mkdir(exist_ok=True)
    for ext in ("json", "txt", "check.json"):
        src = rnd_dir / f"{seat}.{ext}"
        if src.is_file():
            shutil.copy2(src, kept / f"{name}.{ext}")
    res["memo_kept"] = sorted(p.name for p in kept.glob(f"{name}.*"))
    out.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    marker.unlink()
    if not keep:
        shutil.rmtree(cdir)
    return res


def report(root: Path | None = None) -> dict:
    root = root or config.ROOT
    rl = rules(root)
    out = {}
    for seat in rl["seats"]:
        rows = []
        for c in rl["cases"]:
            p = root / "evals" / "results" / f"{c}.{seat}.json"
            rows.append(json.loads(p.read_text()) if p.is_file() else None)
        verdict, why = "pass", []
        if any(r is None for r in rows):
            verdict, why = "incomplete", [f"{sum(r is None for r in rows)} case(s) not run"]
        notes = []
        for name, rule in rl["rules"].items():
            if seat not in rule.get("seats", [seat]):
                continue
            scored = [r for r in rows if r and r["results"].get(name, {}).get("pass") is not None]
            if rule.get("report_only"):
                if scored:
                    notes.append(f"{name}: {sum(bool(r['results'][name]['pass']) for r in scored)}/"
                                 f"{len(scored)} scorable case(s) (reported, not failed)")
                continue
            since = rule.get("since_version")
            rws = [r for r in rows if r is None or not since or int(r.get("rules_version") or 0) >= since]
            if since and len(rws) < len(rows):
                notes.append(f"{name}: not checked on {len(rows) - len(rws)} case(s) scored before rules v{since}")
            passes = sum(bool(r and r["results"].get(name, {}).get("pass")) for r in rws)
            need = len(rws) if rule.get("on_every_case") else rule.get("min_cases", len(rws))
            if passes < need:
                verdict = "fail" if verdict != "incomplete" else verdict
                why.append(f"{name}: {passes}/{len(rws)} (needs {need})"
                           + (" - HOOKS NOT LIVE: no audit lines for this seat" if name == "hooks_live" else ""))
        out[seat] = {"verdict": verdict, "why": why} | ({"notes": notes} if notes else {})
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.evalrun")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("setup", "score"):
        p = sub.add_parser(name)
        p.add_argument("frozen")
        p.add_argument("seat")
        if name == "setup":
            p.add_argument("--new-jobs", action="store_true", help="brief the seat with the new jobs (config/newjobs.yaml), whatever the switch says")
            p.add_argument("--closed", action="store_true", help="brief the seat as if trained code had made the numbers, so they are closed to changes")
        if name == "score":
            p.add_argument("--keep", action="store_true", help="keep the eval case folder")
            p.add_argument("--tag", default="", help="extra result name, e.g. fable (not counted by report)")
    sub.add_parser("report")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "setup":
            out = setup(a.frozen, a.seat, new_jobs=a.new_jobs, closed=a.closed)
        elif a.cmd == "score":
            out = score(a.frozen, a.seat, keep=a.keep, tag=a.tag)
        else:
            out = report()
    except (ValueError, FileNotFoundError, KeyError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    print(json.dumps({"ok": True, **out} if isinstance(out, dict) else out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
