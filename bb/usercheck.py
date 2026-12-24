"""Quiet first (config `quiet_until`): it records ops/runs/usercheck/<run>.json and the run's closing names the problems;
no push. Standard library only, plus bb.cards for the contract.

    python -m bb.usercheck run --run RUN [--batch PATH ...]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import cards, config


def cfg() -> dict:
    return config.load("usercheck")


def _t(s) -> datetime | None:
    try:
        return datetime.strptime(str(s), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def live_cards(listing_dir: Path, batches: list[Path]) -> list[dict]:
    """The cards as the page sees them: the listing, with each written card replacing its document."""
    by: dict[str, dict] = {}
    for d in cards.load_listing_dir(listing_dir):
        c = d.get("data") if isinstance(d, dict) and isinstance(d.get("data"), dict) else d
        if isinstance(c, dict) and isinstance(c.get("card_id"), str):
            by[c["card_id"]] = c
        elif isinstance(d, (dict, str)):
            by[f"?{len(by)}"] = {"_unreadable": d}
    for b in batches:
        try:
            for w in json.loads(Path(b).read_text()).get("writes") or []:
                c = w.get("data")
                if isinstance(c, dict) and isinstance(c.get("card_id"), str):
                    by[c["card_id"]] = c
        except (OSError, ValueError, AttributeError):
            continue
    return list(by.values())


def _quotes(x, out: list, card_id: str) -> None:
    """Every {question_id, shown} pair a payload carries, at any depth."""
    if isinstance(x, dict):
        qid = x.get("question_id")
        shown = x.get("shown")
        if isinstance(shown, dict):
            shown = shown.get("p")
        if isinstance(qid, str) and isinstance(shown, str):
            out.append((qid, shown, card_id))
        for v in x.values():
            _quotes(v, out, card_id)
    elif isinstance(x, list):
        for v in x:
            _quotes(v, out, card_id)


def problems(cs: list[dict], now: datetime, c: dict | None = None) -> list[dict]:
    c = c or cfg()
    out = []
    ids = {x.get("card_id") for x in cs}
    for need in c.get("must_have") or []:
        if need not in ids:
            out.append({"key": f"missing:{need}", "kind": "missing", "what": f"{need} is not on the page", "cards": [need]})
    for x in cs:
        if "_unreadable" in x:
            out.append({"key": "unreadable:listing", "kind": "unreadable", "what": "a listed document isn't a card",
                        "cards": []})
            continue
        try:
            cards.validate_card(x)
        except (cards.Invalid, ValueError, KeyError, TypeError) as e:
            out.append({"key": f"unreadable:{x.get('card_id')}", "kind": "unreadable",
                        "what": f"{x.get('card_id')} fails the card contract: {str(e)[:120]}", "cards": [x.get("card_id")]})
            continue
        if isinstance(x.get("payload"), dict) and x["payload"].get("ended"):
            continue                    # a finished trip or flight is history: its card is meant to stop changing
        for pre, h in (c.get("fresh") or {}).items():
            if str(x["card_id"]).startswith(pre):
                st = _t(x.get("stale_after_utc"))
                if st and now > st + timedelta(hours=float(h)):
                    out.append({"key": f"old:{x['card_id']}", "kind": "old",
                                "what": f"{x['card_id']} shows as old (stale since {x['stale_after_utc']})",
                                "cards": [x["card_id"]]})
                break
    for x in cs:
        pay = x.get("payload") if isinstance(x.get("payload"), dict) else {}
        an = pay.get("answer") or {}
        if not str(x.get("card_id", "")).startswith("trips/"):
            continue
        if an.get("p") is None:
            t0, t1 = _t(pay.get("start")), _t(pay.get("end"))
            if pay.get("days") and not pay.get("ended") and t0 and t1 and t0 <= now < t1:
                out.append({"key": f"no_answer:{x['card_id']}", "kind": "no_answer",
                            "what": f"{x['card_id']}: a trip under way has no snow answer", "cards": [x["card_id"]]})
            continue
        for d in pay.get("days") or []:
            sn = d.get("snow") or {}
            if sn.get("p") is not None and an.get("line_m") is not None and sn.get("line") is not None \
                    and abs(float(sn["line"]) - float(an["line_m"])) < 1e-6 and float(sn["p"]) > float(an["p"]) + 0.005:
                out.append({"key": f"day_above_stay:{x['card_id']}:{d.get('date')}", "kind": "day_above_stay",
                            "what": f"{x['card_id']}: {d.get('date')} shows a higher snow chance than the whole stay",
                            "cards": [x["card_id"]]})
    q: list = []
    for x in cs:
        if "_unreadable" not in x:
            _quotes(x.get("payload"), q, x.get("card_id"))
    seen: dict[str, dict] = {}
    for qid, shown, cid in q:
        seen.setdefault(qid, {}).setdefault(shown, set()).add(cid)
    for qid, vals in sorted(seen.items()):
        if len(vals) > 1:
            out.append({"key": f"two_numbers:{qid}", "kind": "two_numbers",
                        "what": f"{qid} shows " + " and ".join(sorted(vals)),
                        "cards": sorted({c for s in vals.values() for c in s})})
    return out


def run(run_id: str, now: datetime, root: Path | None = None, batches: list[Path] | None = None) -> dict:
    root = root or config.ROOT
    c = cfg()
    if not c.get("enabled"):
        return {"result": "off"}
    ld = root / c["listing_dir"]
    if not ld.is_dir():
        return {"result": "no listing"}
    cs = live_cards(ld, batches or [])
    ps = problems(cs, now, c)
    quiet = now.date().isoformat() < str(c.get("quiet_until") or "")
    rec = {"schema": "usercheck.v1", "run": run_id, "checked_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
           "cards": len(cs), "problems": ps, "quiet": quiet}
    p = root / c["out_dir"] / f"{run_id}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")
    return {"result": f"{len(ps)} problem(s)" if ps else "clean", "problems": ps, "quiet": quiet,
            "record": str(p.relative_to(root))}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.usercheck")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--run", required=True)
    r.add_argument("--batch", action="append", type=Path, default=[])
    a = ap.parse_args(argv)
    out = run(a.run, datetime.now(timezone.utc), batches=a.batch)
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
