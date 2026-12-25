"""bb alert: decide, word and record pushes (Product Document sections 19 and 22; level 2.6).

Code decides every push, rations it (quiet hours, the K-ville daily cap, "Pause pushes 24 h",
"I'm tenting this season"), deduplicates it and words it from a template. Alerts are
at-most-once: `alerts/<id>.json` is committed with status `sending` before the agent's single
`PushNotification` call, then updated to `sent` or `failed`.

    python -m bb.alert outlook --run RUN --slot SLOT [--batch out/cards_batch.json]
                               [--appstate out/appstate.json] [--at UTC] [--no-commit]
    python -m bb.alert done --run RUN --alert ALERT_ID --result sent|failed [--no-commit]
    python -m bb.alert proof           # the done-when count: on-time outlook pushes by day

`outlook` prints `PUSH: <line>` and exits 0 when a push is due and its record is on the remote;
otherwise it prints `NO PUSH: <reason>` and exits 10 (nothing due) or 3 (the record could not
be committed, so nothing may be sent). Standard library and repo code only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import cards, config, safety

SENT, NOTHING, REFUSED, FAILED, PROOF_STOPPED = 0, 10, 2, 3, 4
OUTLOOK = "kville_outlook"
PCT = re.compile(r"(\d{1,3})\s*%")


def settings() -> dict:
    return config.load("alerts")


def _tz(cfg: dict) -> ZoneInfo:
    return ZoneInfo(cfg["tz"])


def _hm(text: str) -> time:
    hh, mm = (int(x) for x in str(text).split(":"))
    return time(hh, mm)


def in_quiet_hours(now: datetime, cfg: dict) -> bool:
    t = now.astimezone(_tz(cfg)).time()
    start, end = _hm(cfg["quiet_hours"]["start"]), _hm(cfg["quiet_hours"]["end"])
    return (start <= t < end) if start < end else (t >= start or t < end)


# --- inputs ------------------------------------------------------------------------------

def grace_nights(batch: dict) -> list[dict]:
    """The K-ville night cards in this run's batch, lead order: the numbers the app shows."""
    out = []
    for w in batch.get("writes", []):
        c = w.get("data", {})
        if re.fullmatch(r"kville/grace/night[1-7]", c.get("card_id", "")):
            p = c["payload"]
            out.append({"lead": p["lead"], "night": p.get("night_date") or p.get("night"),
                        "label": p.get("night"), "status": p.get("status", "ok"),
                        "pct": p.get("display_pct"), "word": p.get("word"), "why": p.get("why")})
    return sorted(out, key=lambda n: n["lead"])


def load_history(root: Path, cfg: dict) -> list[dict]:
    d = root / cfg["state_dir"]
    if not d.is_dir():
        return []
    out = []
    for f in sorted(d.glob("*.json")):
        try:
            out.append(json.loads(f.read_text()))
        except ValueError:
            continue
    return out


def _local_date(rec: dict, key: str, cfg: dict) -> date | None:
    t = rec.get(key)
    return cards.parse_utc(t, key).astimezone(_tz(cfg)).date() if t else None


def is_on_time(rec: dict, cfg: dict) -> bool:
    if rec.get("status") != "sent" or not rec.get("sent_utc"):
        return False
    local = cards.parse_utc(rec["sent_utc"], "sent_utc").astimezone(_tz(cfg))
    return local.time() <= _hm(cfg["kville"]["outlook"]["on_time_by_local"])


def report(day: str, cfg: dict) -> dict | None:
    """"""
    v = (cfg["kville"]["proof"].get("delivered") or {}).get(day)
    if v is None:
        return None
    return {"arrived": bool(v)} if isinstance(v, bool) else dict(v)


def delivered(day: str, cfg: dict) -> bool | None:
    r = report(day, cfg)
    return None if r is None else bool(r.get("arrived"))


def day_result(rec: dict, cfg: dict) -> str:
    """"""
    if not is_on_time(rec, cfg):
        return "miss"
    r = report(rec["local_date"], cfg)
    if r is None:
        return "pending"
    if not r.get("arrived"):
        return "miss"
    at = r.get("at")
    if at is None:
        return "pending"                 # arrived, but the time on the notification is missing
    return "ok" if _hm(at) <= _hm(cfg["kville"]["outlook"]["on_time_by_local"]) else "miss"


def proof_state(history: list[dict], cfg: dict) -> dict:
    """Pre-season test pushes"""
    p = cfg["kville"]["proof"]
    tests = sorted((h for h in history if h.get("kind") == OUTLOOK and h.get("proof")),
                   key=lambda h: h["local_date"])
    on_time = sorted({_local_date(h, "sent_utc", cfg).isoformat() for h in tests if is_on_time(h, cfg)})
    results = [(h["local_date"], day_result(h, cfg)) for h in tests]
    seen = {d for d, _ in results}
    for d, v in (p.get("delivered") or {}).items():
        r = report(d, cfg)
        if d not in seen and r is not None and not r.get("arrived") and tests and d > tests[0]["local_date"]:
            results.append((d, "miss"))
    results.sort()
    run = best = 0
    for _, r in results:
        if r == "ok":
            run += 1
            best = max(best, run)
        elif r == "miss":
            run = 0
    waived = p.get("waived")
    passed = best >= p["on_time_needed"] or bool(waived)
    stopped = not passed and len(tests) >= p["max_pushes"]
    active = bool(p["enabled"]) and not passed and not stopped
    return {"test_pushes": len(tests), "on_time_days": on_time, "results": results,
            "counted_days": [d for d, r in results if r == "ok"], "streak": run, "best_streak": best,
            "passed": passed, "waived": waived, "stopped": stopped, "active": active}


# --- the decision ------------------------------------------------------------------------

def swap_advice(nights: list[dict], shifts: dict, margin: int, leads: list[int]) -> dict | None:
    """Close-in swap"""
    lo, hi = leads
    ok = [n for n in nights if n["status"] == "ok" and lo <= n["lead"] <= hi and n["pct"] is not None]
    mine = [n for n in ok if shifts.get(n["night"]) == "night"]
    free = [n for n in ok if shifts.get(n["night"]) != "night"]
    best = None
    for m in mine:
        for f in free:
            gain = f["pct"] - m["pct"]
            if gain >= margin and (best is None or gain > best["gain"]):
                best = {"from": m, "to": f, "gain": gain}
    return best


def _short(n: dict) -> str:
    return "tonight" if n["lead"] == 1 else n["label"]


def outlook_text(tonight: dict | None, swap: dict | None, notable: list[dict], shift_tonight: bool,
                 proof: bool, cfg: dict, kv_safety: dict | None = None) -> tuple[str, list[int]]:
    """The one outlook template. Returns the text and the percentages it carries, in order."""
    prefix = (kv_safety or config.load("kville")["safety"])["push_prefix"]
    parts, nums = [], []
    if tonight is not None and (shift_tonight or proof or swap is None):
        who = "Tonight (your night shift)" if shift_tonight else "Tonight"
        # G-3 / section 17: a number travels with its word (the card's own word, learning cap included).
        w = tonight.get("word")
        odds = f"{w} ({tonight['pct']}%)" if w else f"{tonight['pct']}% chance"
        parts.append(f"{who}: {odds} of grace before the shift starts. {tonight['why']}")
        nums.append(tonight["pct"])
    if swap is not None:
        parts.append(f"Swap worth a look: your {_short(swap['from'])} shift {swap['from']['pct']}% "
                     f"vs {_short(swap['to'])} {swap['to']['pct']}%.")
        nums += [swap["from"]["pct"], swap["to"]["pct"]]
    if notable:
        parts.append("Next nights: " + ", ".join(f"{n['label']} {n['pct']}%" for n in notable) + ".")
        nums += [n["pct"] for n in notable]
    if proof:
        parts.append(cfg["kville"]["proof"]["suffix"])
    return f"{prefix} " + " ".join(parts), nums


def gap_text(cfg: dict, kv_safety: dict | None = None) -> str:
    prefix = (kv_safety or config.load("kville")["safety"])["push_prefix"]
    text = f"{prefix} {cfg['kville']['outlook']['gap_line']}"
    if PCT.search(text):
        raise safety.Unsafe("the gap line must carry no number")
    return text


def check_numbers(text: str, expected: list[int], kv_safety: dict | None = None,
                  cfg: dict | None = None) -> str:
    """Safety check plus: every percentage in the push equals a card number, in order. The one
    push without a number is the fixed gap line, matched exactly."""
    kv_safety = kv_safety or config.load("kville")["safety"]
    if not expected and cfg is not None and text == gap_text(cfg, kv_safety):
        safety.check_text(text, kv_safety)
        return text
    if not expected:
        raise safety.Unsafe("push carries no number")
    safety.check_push(text, expected[0], kv_safety)
    found = [int(x) for x in PCT.findall(text)]
    if found != expected:
        raise safety.Unsafe(f"push numbers {found} differ from the cards {expected}")
    return text


def decide_outlook(nights: list[dict], appstate: dict, history: list[dict], now: datetime,
                   cfg: dict, prefs: dict, first_night: date, kv_safety: dict | None = None) -> dict:
    """Whether the evening outlook pushes now, and its record. Pure: no I/O."""
    tz = _tz(cfg)
    today = now.astimezone(tz).date()
    aid = f"kv-outlook-{today:%Y%m%d}"
    base = {"alert_id": aid, "kind": OUTLOOK, "family": "kville", "local_date": today.isoformat()}

    def no(reason: str) -> dict:
        return {**base, "push": False, "reason": reason}

    if in_quiet_hours(now, cfg):
        return no("quiet hours")
    if any(h.get("alert_id") == aid for h in history):
        return no(f"{aid} already recorded")
    todays = [h for h in history if h.get("family") == "kville" and h.get("status") in ("sending", "sent")
              and h.get("local_date") == today.isoformat()]
    if len(todays) >= cfg["kville"]["daily_cap"]:
        return no(f"K-ville daily cap reached ({len(todays)})")
    if appstate.get("pushes_paused"):
        return no(f"pushes paused until {appstate.get('paused_until_utc')}")
    if not appstate.get("tenting", True):
        return no("not tenting this season")
    shifts = appstate.get("shifts", {})
    by_lead = {n["lead"]: n for n in nights}
    tonight = by_lead.get(1)
    oc = cfg["kville"]["outlook"]
    if tonight is None or tonight["status"] != "ok" or tonight["pct"] is None:
        if shifts.get(today.isoformat()) == "night":
            text = gap_text(cfg, kv_safety)
            return {**base, "push": True, "reason": "night shift tonight, data gap", "line": text,
                    "numbers": [], "proof": False, "night": today.isoformat(), "swap": None}
        return no("tonight's card has no number (guidance gap); the card says so")
    shift_tonight = shifts.get(tonight["night"]) == "night"
    swap = swap_advice(nights, shifts, int(prefs["kville"]["swap_margin_points"]), oc["swap_leads"])
    proof = (not shift_tonight and swap is None and today < first_night
             and proof_state(history, cfg)["active"])
    if not (shift_tonight or swap or proof):
        return no("no night shift tonight and no swap worth making")
    notable = [n for n in nights if 2 <= n["lead"] <= 3 and n["status"] == "ok" and n["pct"] is not None
               and (shifts.get(n["night"]) == "night" or n["pct"] >= oc["notable_pct"])
               and not (swap and n["night"] in (swap["from"]["night"], swap["to"]["night"]))]
    text, nums = outlook_text(tonight, swap, notable, shift_tonight, proof, cfg, kv_safety)
    check_numbers(text, nums, kv_safety, cfg)
    why = "night shift tonight" if shift_tonight else ("swap recommended" if swap else "pre-season test")
    return {**base, "push": True, "reason": why, "line": text, "numbers": nums, "proof": proof,
            "night": tonight["night"], "swap": None if swap is None else
            {"from": swap["from"]["night"], "to": swap["to"]["night"], "gain_points": swap["gain"]}}


# --- recording (at most once) --------------------------------------------------------------

def _record_path(root: Path, cfg: dict, aid: str) -> Path:
    return root / cfg["state_dir"] / f"{aid}.json"


def _commit(root: Path, path: Path, message: str, cfg: dict, run: str, slot: str,
            ok: tuple[str, ...] = ("pushed",)) -> bool:
    from bb import commit
    git = commit.make_git(root)
    res = commit.commit_and_push([str(path.relative_to(root))], message, cfg["state_branch"], git)
    if res.status not in ok:
        commit.record_failure(res, run, slot, message, [str(path.relative_to(root))], root / "out")
        return False
    return True


def outlook(run: str, slot: str, batch: Path, appstate_path: Path, now: datetime, root: Path,
            do_commit: bool = True) -> tuple[int, str]:
    cfg = settings()
    if (root / "ops" / "PAUSE").exists():          # level 5.1: the kill switch stops every push (section 25)
        return NOTHING, "NO PUSH: ops/PAUSE exists"
    kv = config.load("kville")
    nights = grace_nights(json.loads(batch.read_text())) if batch.exists() else []
    st = json.loads(appstate_path.read_text()) if appstate_path.exists() else {}
    if not st:
        return NOTHING, "NO PUSH: no app state (taps step did not run); pushes need the pause and shift state"
    d = decide_outlook(nights, st, load_history(root, cfg), now, cfg, config.load("preferences"),
                       date.fromisoformat(kv["first_tenting_night"]), kv["safety"])
    if not d["push"]:
        ps = proof_state(load_history(root, cfg), cfg)
        today = now.astimezone(_tz(cfg)).date()
        if ps["stopped"] and today < date.fromisoformat(kv["first_tenting_night"]):
            return PROOF_STOPPED, (f"NO PUSH: pre-season test stopped: {ps['test_pushes']} pushes without "
                                   f"{cfg['kville']['proof']['on_time_needed']} confirmed in a row; the builder must ask Owner")
        return NOTHING, f"NO PUSH: {d['reason']}"
    rec = {k: v for k, v in d.items() if k != "push"}
    rec.update({"run_id": run, "slot": slot, "status": "sending", "sending_utc": cards.utc_text(now)})
    path = _record_path(root, cfg, d["alert_id"])
    cards.write_json(path, rec)
    if do_commit and not _commit(root, path, f"Alert {d['alert_id']} sending ({run})", cfg, run, slot):
        path.unlink(missing_ok=True)
        return FAILED, f"NO PUSH: could not commit {path.relative_to(root)} before sending"
    return SENT, f"PUSH: {d['line']}"


KV_FAIL = "kville_failed"


def kv_fail_line(reason: str, cfg: dict) -> tuple[str, str]:
    """(reason code actually used, push line) for a failed K-ville run. Unknown codes become
    `other`, so a run can never put its own words on the lock screen."""
    f = cfg["kville"]["failed"]
    code = reason if reason in f["reasons"] else "other"
    return code, f["line"].format(reason=f["reasons"][code])


def kv_fail(run: str, slot: str, reason: str, now: datetime, root: Path, do_commit: bool = True) -> tuple[int, str]:
    """One code-worded push when a K-ville run fails (desk reliability rule B2, level 4.1; JC-99).
    At most one per local day (the first failure is the news; later ones show on the cards), never
    after that slot's own outlook push, never in quiet hours or under ops/PAUSE or the app's pause.
    Family `ops`, so it never uses up the K-ville forecast cap."""
    cfg = settings()
    if (root / "ops" / "PAUSE").exists():
        return NOTHING, "NO PUSH: ops/PAUSE exists"
    if in_quiet_hours(now, cfg):
        return NOTHING, "NO PUSH: quiet hours (midnight to 7 am ET)"
    st_path = root / "out" / "appstate.json"
    try:
        st = json.loads(st_path.read_text()) if st_path.exists() else {}
    except ValueError:
        st = {}
    if st.get("pushes_paused"):
        return NOTHING, f"NO PUSH: pushes paused until {st.get('paused_until_utc')}"
    today = now.astimezone(_tz(cfg)).date().isoformat()
    for h in load_history(root, cfg):
        if h.get("kind") == KV_FAIL and h.get("local_date") == today and h.get("status") in ("sending", "sent"):
            return NOTHING, f"NO PUSH: a K-ville failure push was already sent today ({h.get('alert_id')})"
        if h.get("kind") == OUTLOOK and h.get("slot") == slot and h.get("status") in ("sending", "sent"):
            return NOTHING, "NO PUSH: this slot's outlook push already went out"
    aid = f"kv-fail-{slot}-{run}"
    path = _record_path(root, cfg, aid)
    if path.exists():
        return NOTHING, f"NO PUSH: {aid} already recorded"
    code, line = kv_fail_line(reason, cfg)
    safety.check_text(line, config.load("kville")["safety"])
    rec = {"alert_id": aid, "kind": KV_FAIL, "family": "ops", "reason": code, "line": line,
           "local_date": today, "run_id": run, "slot": slot, "status": "sending",
           "sending_utc": cards.utc_text(now)}
    cards.write_json(path, rec)
    if do_commit and not _commit(root, path, f"Alert {aid} sending ({run})", cfg, run, slot):
        path.unlink(missing_ok=True)
        return FAILED, f"NO PUSH: could not commit {path.relative_to(root)} before sending"
    return SENT, f"PUSH: {line}\nALERT: {aid}"


def done(run: str, aid: str, result: str, now: datetime, root: Path, do_commit: bool = True) -> tuple[int, str]:
    cfg = settings()
    path = _record_path(root, cfg, aid)
    if not path.exists():
        return REFUSED, f"{aid} has no record; not changed"
    rec = json.loads(path.read_text())
    if rec.get("run_id") != run or rec.get("status") != "sending":
        return REFUSED, f"{aid} is not this run's sending alert; not changed"
    rec.update({"status": result, f"{result}_utc": cards.utc_text(now)})
    cards.write_json(path, rec)
    if do_commit and not _commit(root, path, f"Alert {aid} {result} ({run})", cfg, run, rec.get("slot", "?"),
                                ("pushed", "nothing")):
        return FAILED, f"could not record {aid} as {result}"
    return SENT, f"recorded {aid} as {result}"


def told(out: str) -> list[str]:
    """A push step's own lines, from its PUSH or NO PUSH on."""
    lines = out.strip().splitlines()
    return next((lines[i:] for i, x in enumerate(lines) if x.startswith(("PUSH: ", "NO PUSH"))), lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.alert", description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=Path("."))
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("outlook", help="decide the evening outlook; PUSH: line or NO PUSH")
    o.add_argument("--run", required=True)
    o.add_argument("--slot", required=True)
    o.add_argument("--batch", type=Path, default=cards.DEFAULT_BATCH)
    o.add_argument("--appstate", type=Path, default=Path("out/appstate.json"))
    o.add_argument("--at", help="UTC time instead of now (tests and replays)")
    o.add_argument("--no-commit", action="store_true")
    d = sub.add_parser("done", help="record the push result")
    d.add_argument("--run", required=True)
    d.add_argument("--alert", required=True)
    d.add_argument("--result", required=True, choices=("sent", "failed"))
    d.add_argument("--no-commit", action="store_true")
    sub.add_parser("proof", help="on-time outlook pushes so far (level 2.6 done-when)")
    a = ap.parse_args(argv)
    now = cards.parse_utc(a.at, "--at") if getattr(a, "at", None) else datetime.now(timezone.utc)
    if a.cmd == "outlook":
        code, msg = outlook(a.run, a.slot, a.batch, a.appstate, now, a.root, not a.no_commit)
    elif a.cmd == "done":
        code, msg = done(a.run, a.alert, a.result, now, a.root, not a.no_commit)
    else:
        cfg = settings()
        hist = [h for h in load_history(a.root, cfg) if h.get("kind") == OUTLOOK]
        for h in sorted(hist, key=lambda h: h["alert_id"]):
            r = report(h["local_date"], cfg) or {}
            print(f"{h['alert_id']}  {h.get('status'):<8} sent {h.get('sent_utc', '-')}  "
                  f"{'on time' if is_on_time(h, cfg) else 'NOT on time'}  arrived {r.get('arrived', '?')} "
                  f"at {r.get('at', '-')}  -> {day_result(h, cfg)}  {r.get('cause', '')}")
        ps = proof_state(hist, cfg)
        need = cfg["kville"]["proof"]["on_time_needed"]
        print(f"streak {ps['streak']}, best {ps['best_streak']} of {need} in a row; "
              f"{ps['test_pushes']} of {cfg['kville']['proof']['max_pushes']} test pushes; "
              f"{('PASSED by decision' if ps.get('waived') else 'PASSED') if ps['passed'] else 'STOPPED: ask Owner' if ps['stopped'] else 'continuing'}")
        return 0
    print(msg)
    return code


if __name__ == "__main__":
    sys.exit(main())
