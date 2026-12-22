"""The context pack (level R1 segment 2): the small, code-picked view of the Record every agent starts from.

It also builds the app cards behind them: `context/pack/core` (the text the page's quick assistant sends) and
`knows/<group>/list` (the "What Bluebird knows" sheet: where, plans, prefs, said).

    python -m bb.pack core [--now UTC]
    python -m bb.pack slice plan:<id> | case:<id> | query:<words> [--now UTC]
    python -m bb.pack cards --writer SLOT [--batch out/cards_batch.json] [--now UTC]
    python -m bb.pack eval [--cases evals/knows/cases.yaml] [--now UTC]   (the "knows everything" eval)

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import cards, memory, plans, settings, whereabouts

ROOT = Path(__file__).resolve().parents[1]
CORE_CAP = 2400          # characters, about 600 tokens at most; aim ~500
SLICE_CAP = 6000         # characters, about 1,500 tokens
PLAN_DAYS = 21           # plans starting within this many days go on the core card
RECENT_SAID_DAYS = 7
OPEN_CASE_DAYS = 14
RECENT_BRIEF_DAYS = 3
SAID_LINE_CAP = 160
STALE_HOURS = 26
# section budgets, in the order they are filled
BUDGETS = (("where", 260), ("facts", 1500), ("plans", 520), ("cases", 360), ("said", 560))


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _short(text: str, cap: int) -> str:
    text = " ".join(str(text).split())
    if len(text) <= cap:
        return text
    cut = text[:cap - 1].rsplit(" ", 1)[0]
    return cut + "…"


def _cap(text: str, cap: int) -> str:
    """Keep whole lines (newlines kept) up to cap characters."""
    if len(text) <= cap:
        return text
    cut = text[:cap - 30].rsplit("\n", 1)[0]
    return cut + "\n... cut to fit; narrow the ask."


def _fit(title: str, lines: list[str], budget: int, more_hint: str) -> str:
    """Title plus as many whole lines as fit the budget, then '+N more (hint)'."""
    if not lines:
        return ""
    out, used = [], len(title) + 1
    for i, line in enumerate(lines):
        rest = len(lines) - i - 1
        tail = len(f"\n+{rest} more ({more_hint})") if rest else 0
        if used + len(line) + 1 + tail > budget:
            out.append(f"+{len(lines) - i} more ({more_hint})")
            break
        out.append(line)
        used += len(line) + 1
    return title + "\n" + "\n".join(out)


# ---------------------------------------------------------------- what goes in

def _cases(root: Path) -> list[dict]:
    out = []
    for q in sorted((root / "cases").glob("*/question.json")):
        try:
            d = json.loads(q.read_text())
            ph = json.loads((q.parent / "phase.json").read_text()) if (q.parent / "phase.json").exists() else {}
        except ValueError:
            continue
        if q.parent.name.startswith("chat-"):       # a chat question's saved forecast, not a briefing (bb.chatcast)
            continue
        if not isinstance(d, dict) or not d.get("question") or not memory.UTC_RE.fullmatch(str(d.get("asked_utc"))):
            continue
        out.append({"case": d.get("case") or q.parent.name, "question": d["question"], "asked_utc": d["asked_utc"],
                    "phase": ph.get("phase") or "asked", "updated_utc": ph.get("updated_utc") or d["asked_utc"],
                    "fallback": (q.parent / "fallback.json").is_file()})
    return out


def _sun_line(now: datetime, root: Path) -> str:
    """"""
    try:
        h = whereabouts.here(now, root=root)
    except Exception:   # the sun line never breaks the core card
        return ""
    s = h.get("sun") or {}
    if s.get("polar"):
        return f" Polar {s['polar']}: no sunrise today."
    if not s.get("next_sunrise") or not s.get("next_sunset"):
        return ""
    z = ZoneInfo(h["tz"])

    def hm(t: str) -> str:
        x = _parse(t).astimezone(z)
        return f"{(x.hour % 12) or 12}:{x.minute:02d} {'am' if x.hour < 12 else 'pm'}"
    up, down = s["next_sunrise"], s["next_sunset"]
    return f" Sun {'down' if down < up else 'up'} {hm(min(up, down))}, {'up' if down < up else 'down'} {hm(max(up, down))}."


def sections(now: datetime, root: Path | None = None) -> dict[str, list[str]]:
    root = root or ROOT
    here = whereabouts.at(now, root=root)
    tz = here["tz"]
    local = now.astimezone(ZoneInfo(tz))
    zone = "ET" if tz == "America/New_York" else tz.split("/")[-1].replace("_", " ")
    where = [f"Now {local:%a} {local.day} {local:%b} {local:%H:%M} {zone}. Owner is "
             f"{whereabouts.describe(now, root=root)}.{_sun_line(now, root)}"]

    facts = sorted(memory.active_facts(root).values(), key=lambda f: (f["group"] != "prefs", f["since"]))
    fact_lines = [f"- {f['text']}" for f in facts] + [f"- Setting: {i['text']}" for i in settings.items(root)]

    soon = [p for p in plans.upcoming(now, root) if _parse(p["start"]) <= now + timedelta(days=PLAN_DAYS)]
    plan_lines = [f"- {plans.describe(p, p.get('tz') or tz)} [plan:{p['id']}]" for p in soon]
    plan_lines += [f"- Found in {plans.found_in(p)}, waiting for his yes, not a plan yet: {plans.describe(p, p.get('tz') or tz)} [plan:{p['id']}]"
                   for p in plans.waiting(now, root)]
    from bb import watchspots
    plan_lines += [f"- Watching {s['name']}, no dates{' (also for ' + ', '.join(s['also']) + ')' if s.get('also') else ''} [place:{s['id']}]" for s in watchspots.active(root)]

    case_lines = []
    for c in sorted(_cases(root), key=lambda c: c["updated_utc"], reverse=True):
        age = now - _parse(c["updated_utc"])
        if c["fallback"] and c["phase"] != "published" and age <= timedelta(days=OPEN_CASE_DAYS):
            case_lines.append(f"- Team didn't finish; code's answer shown: {_short(c['question'], 90)} [case:{c['case']}]")
        elif c["phase"] != "published" and age <= timedelta(days=OPEN_CASE_DAYS):
            case_lines.append(f"- No briefing on record: {_short(c['question'], 100)} (stopped at {c['phase']}) [case:{c['case']}]")
        elif c["phase"] == "published" and age <= timedelta(days=RECENT_BRIEF_DAYS):
            case_lines.append(f"- Briefed {c['updated_utc'][:10]}: {_short(c['question'], 110)} [case:{c['case']}]")

    since = _utc(now - timedelta(days=RECENT_SAID_DAYS))
    said = sorted((r for r in memory.iter_records("said", root) if r.get("at_utc", "") >= since),
                  key=lambda r: r["at_utc"], reverse=True)
    said_lines = [f"- {r['at_utc'][5:10]} ({r.get('door')}): {_short(r['text'], SAID_LINE_CAP)}" for r in said]
    return {"where": where, "facts": fact_lines, "plans": plan_lines, "cases": case_lines, "said": said_lines}


TITLES = {"where": "", "facts": "Standing facts (his words; follow them):", "plans": f"Plans, next {PLAN_DAYS} days:",
          "cases": "Questions:", "said": f"He said lately (last {RECENT_SAID_DAYS} days, newest first):"}
HINTS = {"facts": "bb.memory facts", "plans": "bb.pack slice plan:<id>", "cases": "bb.pack slice case:<id>",
         "said": "bb.pack slice query:<words>"}


def core(now: datetime | None = None, root: Path | None = None) -> str:
    """The core card: never over CORE_CAP characters."""
    now = now or datetime.now(timezone.utc)
    sec = sections(now, root)
    parts = []
    for name, budget in BUDGETS:
        if name == "where":
            parts.append(_short(sec["where"][0], budget))
            continue
        block = _fit(TITLES[name], sec[name], budget, HINTS[name])
        if block:
            parts.append(block)
    parts.append("Ask for more only when the question needs it: bb.pack slice plan:<id> | case:<id> | query:<words>.")
    text = "\n\n".join(parts)
    return _cap(text, CORE_CAP)


SEAT_CAP = 2200   # characters: the seat card every forecasting seat, the Editor and the Scorekeeper get


def seat_card(now: datetime | None = None, root: Path | None = None) -> str:
    """Who the forecast is for"""
    now = now or datetime.now(timezone.utc)
    sec = sections(now, root)
    parts = [_short(sec["where"][0], 260)]
    for name, budget in (("facts", 1500), ("plans", 420)):
        block = _fit(TITLES[name], sec[name], budget, "the Chief can look these up")
        if block:
            parts.append(block)
    return _cap("\n\n".join(parts), SEAT_CAP)


def forecaster_card(now: datetime | None = None, root: Path | None = None) -> str:
    """For forecasting seats"""
    now = now or datetime.now(timezone.utc)
    root = root or ROOT
    here = whereabouts.at(now, root=root)
    rows = whereabouts._rows(whereabouts._cfg(None))
    cur = whereabouts.home_base(now, None)
    nxt = []
    for r in (rows[rows.index(cur) + 1:] if cur in rows else []):
        if r.get("place") not in nxt and r.get("place") != cur.get("place"):
            nxt.append(r.get("place"))
    where = (f"Owner is on a trip to {here['place']}" if here["source"] == "trip" else f"Owner is in {here['place']}")
    where += (f"; next {', then '.join(nxt[:2])}." if nxt else ".")
    soon = [p for p in plans.upcoming(now, root) if _parse(p["start"]) <= now + timedelta(days=PLAN_DAYS)]
    lines = []
    for p in soon[:5]:
        dest = f" to {p['to']['name']}" if p.get("to") else ""
        lines.append(f"- {plans.TYPE_WORDS[p['type']]}: {p['place']['name']}{dest}")
    text = where + ("\nHis plans in the next three weeks:\n" + "\n".join(lines) if lines else "")
    text += "\nThe Chief holds the rest (his standing preferences and what he asked lately)."
    return "".join(ch for ch in text if not ch.isdigit())


# ---------------------------------------------------------------- slices

def bottom_line(case_dir: Path) -> str | None:
    """The bottom-line section of the case's newest briefing.md, or None."""
    runs = sorted(case_dir.glob("runs/*/briefing.md"))
    if not runs:
        return None
    text = runs[-1].read_text()
    m = re.search(r"^##[^\n]*Bottom line[^\n]*\n(.*?)(?=^## |\Z)", text, re.S | re.M | re.I)
    return " ".join((m.group(1) if m else text[:1500]).split()) or None


def slice_text(topic: str, now: datetime | None = None, root: Path | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    root = root or ROOT
    kind, _, key = topic.partition(":")
    key = key.strip()
    if not key:
        raise ValueError("slice needs plan:<id>, case:<id> or query:<words>")
    if kind == "plan":
        p = plans.read_registry(root).get(key)
        if not p:
            return f"No plan {key}."
        tz = p.get("tz") or whereabouts.at(now, root=root)["tz"]
        head = [plans.describe(p, tz), f"status {p.get('status')}; from {', '.join(p.get('sources') or []) or '?'}"]
        for f in ("wants", "notes"):
            if p.get(f):
                head.append(f"{f}: {p[f]}")
        hits = [h for h in memory.search("", limit=500, root=root) if h.get("refs", {}).get("plan") == key]
        hits += memory.search(p["place"].get("name", ""), limit=15, root=root)
        body = memory.render(list({h["id"]: h for h in hits}.values()), SLICE_CAP - 400)
        return _cap("\n".join(head) + "\n\nOn record:\n" + body, SLICE_CAP)
    if kind == "case":
        c = next((c for c in _cases(root) if c["case"] == key), None)
        if not c:
            return f"No case {key}."
        head = f"Case {key}: {c['question']} (asked {c['asked_utc']}, now {c['phase']}, updated {c['updated_utc']})"
        bl = bottom_line(root / "cases" / key)
        if bl:
            head += "\n\nLatest briefing, bottom line:\n" + _short(bl, 1500)
        hits = [h for h in memory.search("", limit=500, root=root) if h.get("refs", {}).get("case") == key]
        return _cap(head + "\n\nOn record:\n" + memory.render(hits, SLICE_CAP - len(head) - 20), SLICE_CAP)
    if kind == "query":
        return memory.render(memory.search(key, limit=30, root=root), SLICE_CAP)
    raise ValueError(f"unknown slice kind {kind!r}")


# ---------------------------------------------------------------- app cards

def _card(card_id: str, writer: str, now: datetime, payload: dict, version: str | None) -> dict:
    return cards.validate_card({
        "card_id": card_id, "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
        "stale_after_utc": _utc(now + timedelta(hours=STALE_HOURS)), "desk_version": version or cards.desk_version(),
        "writer": writer, "model_runs": [], "payload": payload})


def knows_items(now: datetime, root: Path | None = None) -> dict[str, list[dict]]:
    root = root or ROOT
    here = whereabouts.at(now, root=root)
    groups: dict[str, list[dict]] = {g: [] for g in memory.FACT_GROUPS}
    groups["where"].append({"kind": "about", "text": "You are " + whereabouts.describe(now, root=root) + ".",   # second person on screen (2.7)
                            "source": "calendar flights and config/whereabouts.yaml", "since": None,
                            "change_id": None, "fact_id": None})
    for p in plans.upcoming(now, root):
        groups["plans"].append({"kind": "plan", "text": plans.describe(p, p.get("tz") or here["tz"]),
                                "source": ", ".join(p.get("sources") or []) or "plans registry",
                                "since": p.get("first_seen_utc"), "change_id": None, "fact_id": p["id"]})
    for f in sorted(memory.active_facts(root).values(), key=lambda f: f["since"]):
        groups[f["group"]].append({"kind": f["kind"], "text": f["text"], "source": f["source"], "since": f["since"],
                                   "change_id": f["change_id"], "fact_id": f["fact_id"]})
    groups["prefs"].extend(settings.items(root))
    return groups


def build_cards(writer: str, now: datetime | None = None, root: Path | None = None,
                version: str | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    text = core(now, root)
    out = [_card("context/pack/core", writer, now, {"text": text, "chars": len(text),
                                                     "approx_tokens": round(len(text) / 4), "built_utc": _utc(now)},
                 version)]
    for group, items in knows_items(now, root).items():
        out.append(_card(f"knows/{group}/list", writer, now, {"group": group, "items": items}, version))
    return out


# ---------------------------------------------------------------- the "knows everything" eval

EVAL_CASES = ROOT / "evals" / "knows" / "cases.yaml"


def run_eval(cases_path: Path | None = None, now: datetime | None = None, root: Path | None = None) -> dict:
    """Each case's words must sit in the core card or its one slice; every standing fact must reach the core
    and seat cards whole; the cards keep their size caps; the forecaster card carries no digit. Report only."""
    import yaml
    now = now or datetime.now(timezone.utc)
    root = root or ROOT
    spec = yaml.safe_load(Path(cases_path or EVAL_CASES).read_text()) or {}
    core_text, seat, fore = core(now, root), seat_card(now, root), forecaster_card(now, root)
    results = []
    for c in spec.get("cases") or []:
        where = str(c.get("in") or "core")
        hay = core_text if where == "core" else slice_text(where, now, root)
        missing = [w for w in c.get("expect") or [] if str(w).lower() not in hay.lower()]
        results.append({"id": c.get("id"), "in": where, "ok": not missing, "missing": missing, "chars": len(hay),
                        "over_cap": where != "core" and len(hay) > SLICE_CAP})
    facts = [f["text"] for f in memory.active_facts(root).values()]
    lost = {"core": [t for t in facts if t not in core_text], "seat": [t for t in facts if t not in seat]}
    tokens = -(-len(core_text) // 4)
    sizes = {"core_chars": len(core_text), "core_cap": CORE_CAP, "core_tokens": tokens,
             "token_budget": int(spec.get("token_budget") or 600), "seat_chars": len(seat), "seat_cap": SEAT_CAP,
             "forecaster_chars": len(fore), "forecaster_digits": sum(ch.isdigit() for ch in fore)}
    size_ok = (sizes["core_chars"] <= CORE_CAP and tokens <= sizes["token_budget"] and len(seat) <= SEAT_CAP
               and sizes["forecaster_digits"] == 0)
    ok = size_ok and all(r["ok"] and not r["over_cap"] for r in results) and not lost["core"] and not lost["seat"]
    return {"ok": ok, "passed": sum(r["ok"] for r in results), "cases": len(results), "sizes": sizes,
            "size_ok": size_ok, "facts": len(facts), "facts_lost": lost,
            "failed": [r for r in results if not r["ok"] or r["over_cap"]], "now_utc": _utc(now)}


def _now(s: str | None) -> datetime:
    return _parse(s) if s else datetime.now(timezone.utc)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.pack")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("core")
    c.add_argument("--now")
    s = sub.add_parser("slice")
    s.add_argument("topic")
    s.add_argument("--now")
    k = sub.add_parser("cards")
    k.add_argument("--writer", required=True)
    k.add_argument("--batch", default=str(cards.DEFAULT_BATCH))
    k.add_argument("--now")
    e = sub.add_parser("eval")
    e.add_argument("--cases", default=str(EVAL_CASES))
    e.add_argument("--now")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "core":
            print(core(_now(a.now)))
        elif a.cmd == "slice":
            print(slice_text(a.topic, _now(a.now)))
        elif a.cmd == "eval":
            out = run_eval(Path(a.cases), _now(a.now))
            print(json.dumps(out, indent=1))
            return 0 if out["ok"] else 1
        else:
            path = Path(a.batch)
            path.parent.mkdir(parents=True, exist_ok=True)
            for card in build_cards(a.writer, _now(a.now)):
                cards.add_to_batch(path, card)
            print(json.dumps({"batch": str(path), "cards": len(memory.FACT_GROUPS) + 1}))
    except (ValueError, cards.Invalid) as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
