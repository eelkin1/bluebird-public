"""Walks the recorded runs in time order with a simulated push history: every briefing at the time its push went out (its
own saved numbers), every 7:12 am screen, every hourly record. Decisions are the live code's (bb.briefing push_words,
bb.watchpush decide and hourly, bb.pushtable). Reads the repo only; sends and writes nothing but the report."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from bb import briefing, cards, config, planpush, pushofficial, pushtable, watchpush

TZ = planpush.TZ


def _stamp(f: Path) -> datetime:
    return datetime.strptime(f.stem[1:], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def sent(root: Path, a: date, b: date) -> list[dict]:
    """The real pushes of those days, oldest first."""
    out = [h for h in watchpush.history(root) if h.get("status") == "sent" and planpush._at(h)
           and a <= planpush._at(h).astimezone(TZ).date() <= b]
    return sorted(out, key=planpush._at)


def replay(root: Path, a: date, b: date) -> tuple[list[dict], list[dict]]:
    """(pushes that would have gone, pushes held back with the reason)."""
    w = config.load("tripwires")["watch"]
    todo: list[tuple[datetime, str, object]] = [(planpush._at(h), "record", h) for h in sent(root, a, b)]
    for folder, kind in ((w["out_dir"], "screen"), (w["refresh"]["out_dir"], "hour")):
        todo += [(_stamp(f), kind, f) for f in (root / folder).glob("*.json") if a <= _stamp(f).astimezone(TZ).date() <= b]
    pushofficial.READ = lambda lat, lon: []        # today's alerts say nothing about a past day's
    hist: list[dict] = []
    held: list[dict] = []

    def send(p: dict, at: datetime) -> None:
        hist.append({**p, "status": "sent", "sending_utc": cards.utc_text(at), "sent_utc": cards.utc_text(at)})

    prev = None
    for at, kind, x in sorted(todo, key=lambda t: (t[0], t[1])):
        if kind == "record":
            if x["kind"] in ("briefing_ready", "briefing_failed"):
                failed = x["kind"] == "briefing_failed"
                says = briefing.push_words(x["case"], x["run_id"], at, hist, root, models=failed)
                line = says.pop("line", None)
                if failed:
                    line = briefing.fail_line(x.get("reason") or "other", config.load("alerts"), line)[1]
                ok, why = pushtable.check(x["kind"], hist, at, root, key=x["case"] if failed else x["run_id"], awaited=True)
                p = {"kind": x["kind"], "case": x["case"], "request": x["run_id"], "line": line or x["line"], **says}
                send(p, at) if ok else held.append({**p, "at": at, "why": why})
            elif x["kind"] not in ("trip_daily", "sw_heads_up", "sw_changed"):
                send(x, at)                                     # K-ville, look-ahead and self-check pushes as they were
            continue
        rec = json.loads(x.read_text())
        due = watchpush.decide(rec, prev, hist, at, root) if kind == "screen" else watchpush.hourly(rec, hist, at, root)
        prev = rec if kind == "screen" else prev
        for p in due:
            if p.get("log_only"):
                continue
            send(p, at) if p["ok"] else held.append({**p, "at": at})
    return hist, held


def report(root: Path, a: date, b: date) -> str:
    got, (would, held) = sent(root, a, b), replay(root, a, b)

    def lines(hs: list[dict], d: date) -> list[str]:
        return [f"- {planpush._at(h).astimezone(TZ):%-I:%M %p}: {h['line']}" for h in hs
                if planpush._at(h).astimezone(TZ).date() == d] or ["- nothing"]
    txt = [f"# Pushes, {a:%-d %b} to {b:%-d %b %Y}: what he got, and what he would have got", "",
           "Written by `python -m bb.pushreplay`. Real records, today's rules. Times are Eastern.", ""]
    for i in range((b - a).days + 1):
        d = date.fromordinal(a.toordinal() + i)
        txt += [f"## {d:%A %-d %B}", "", "He got:", *lines(got, d), "", "He would have got:", *lines(would, d), ""]
        hs = {(h["kind"], h["case"], h["why"]): h for h in held if h["at"].astimezone(TZ).date() == d}
        if hs:
            txt += ["Held back:", *(f"- {h['line']} ({h['why']})" for h in hs.values()), ""]
    txt += [f"Total: {len(got)} pushes sent, {len(would)} under the new rules.", ""]
    return "\n".join(txt)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.pushreplay", description=__doc__.splitlines()[0])
    ap.add_argument("--from", dest="a", required=True, type=date.fromisoformat)
    ap.add_argument("--to", dest="b", required=True, type=date.fromisoformat)
    ap.add_argument("--write", action="store_true")
    x = ap.parse_args(argv)
    text = report(config.ROOT, x.a, x.b)
    if x.write:
        (config.ROOT / "reports" / "pushreplay.md").write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
