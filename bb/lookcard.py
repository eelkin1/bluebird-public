"""The Scorecard's "What each forecaster said" page: every settled event, who said what, what happened and why."""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, lookback, records, units

BESIDE = ("desk_team", "ens_ecmwf", "ens_noaa", "ens_canada", "wn3", "blend", "nws", "wpc")     # shown under the forecasters, in this order
TITLE = {"rain": "Rain", "snow": "Snow", "wind": "Wind", "high": "High temperature", "low": "Low temperature", "storms": "Thunderstorms"}


def _local(t: datetime) -> datetime:
    return t.astimezone(ZoneInfo(records.cfg()["tz"]))


def _date(t: datetime) -> str:
    t = _local(t)
    return f"{t.day} {t:%b}"


def _place(name: str) -> str:
    return name.split(" (")[0]


def _amount(r: dict, value: float) -> str:
    """"2.8 inches", "half an inch", "15°F", "44 mph"."""
    kind = lookback.KIND.get(r["units"])
    if kind != "length":
        return units.render(value, kind) if kind else ""
    n = f"{units.from_si(value, 'length', 'in'):.2f}".rstrip("0").rstrip(".")
    return "half an inch" if n == "0.5" else f"{n} {'inch' if n == '1' else 'inches'}"


def _ask(r: dict) -> str:
    """The question in a few words, from its own line."""
    if r["line"] in ("", None) or r["units"] not in lookback.KIND:
        return ""
    line, w, up = float(r["line"]), lookback._family(r["weather"]), r["op"].startswith(">")
    if w in ("rain", "snow"):
        least = 0.003 if w == "snow" else 0.0003
        return f"Any {w}" if line <= least else f"{_amount(r, line)} or more of {w}"
    if r["units"] == "K":
        return f"{_amount(r, line)} or {'warmer' if up else 'colder'}" if "=" in r["op"] else f"{'Above' if up else 'Below'} {_amount(r, line)}"
    return ("Gusts of " if w == "wind" else "") + f"{_amount(r, line)} or {'more' if up else 'less'}"


def _happened(storm: dict) -> str:
    got = [r for r in storm["rows"] if r["measured"] != "" and r["units"] in lookback.KIND]
    if not got:
        return ""
    r = max(got, key=lambda r: r["end_utc"])
    v, w = float(r["measured"]), storm["weather"]
    if w in ("rain", "snow"):
        got = _amount(r, v)
        return f"{got[0].upper()}{got[1:]} of {w} fell." if v > 0 else f"No {w} fell."
    return {"low": f"It got down to {_amount(r, v)}.", "high": f"It got up to {_amount(r, v)}.", "wind": f"Gusts reached {_amount(r, v)}."}.get(w, "")


def asked(root: Path, storm: dict) -> list[dict]:
    """The storm's questions as small tables: a row for everyone, a column for each day it was asked, the day's last answer in each.
    The same line over the same days is one question, however often it was asked; ones no forecaster answered are left out."""
    seats, by = lookback.cfg()["seats"], defaultdict(list)
    for r in storm["rows"]:
        by[(float(r["line"] or 0), r["op"], _local(lookback._t(r["end_utc"]) - timedelta(hours=1)).date(), r["happened"])].append(r)
    by = {k: rs for k, rs in by.items() if any(r["who"] in seats for r in rs)}
    lines, out = [k[:2] for k in by], []
    for k, rs in sorted(by.items(), key=lambda x: (x[0][0], -len(x[1]))):
        rs.sort(key=lambda r: (r["made_utc"], r["round"]))
        days: dict = {}
        said = defaultdict(dict)
        for r in rs:
            d = _local(lookback._t(r["made_utc"])).date()
            days[d] = {"day": f"{d:%a}", "date": f"{d.day} {d:%b}"}
            said[r["who"]][d] = min(100, max(0, round(100 * r["p"])))
        ds = sorted(days)[-6:]
        rows = [{"who": w, "name": "Bluebird's final number" if w == "desk_team" else lookback._name(w), "forecaster": w in seats, "pct": [said[w].get(d) for d in ds]}
                for w in [*seats, *BESIDE] if any(d in said.get(w, {}) for d in ds)]
        ask = _ask(rs[-1]) or lookback._cut(lookback._wording(root, rs[-1]), 90)       # an amount this can't put in words still shows
        ask = ask[:1].upper() + ask[1:]
        if lines.count(k[:2]) > 1:                   # the same amount asked about two spans of days: say which
            a, b = _local(min(lookback._t(r["start_utc"]) for r in rs)), _local(lookback._t(rs[-1]["end_utc"]) - timedelta(hours=1))
            ask += f", {a:%a} {_date(a)}" + ("" if a.date() == b.date() else f" to {b:%a} {_date(b)}")
        out.append({"ask": ask, "happened": bool(rs[-1]["happened"]), "days": [days[d] for d in ds], "rows": rows})
    return out


def event(root: Path, storm: dict) -> dict:
    v = lookback.review(root, storm)
    plain = v.get("plain") or {}
    each = plain.get("forecasters") or v.get("forecasters") or {}
    last = _local(storm["end"] - timedelta(hours=1))
    first = _local(storm["start"])
    if storm["weather"] == "low":                      # a night belongs to the morning it ends on
        first = last
    obvious = all(abs(r["p"] - r["happened"]) <= lookback.cfg()["review"]["plain"] for r in storm["rows"] if r["who"] in lookback.cfg()["seats"])
    return {"id": storm["id"], "title": f"{TITLE.get(storm['weather'], storm['weather'].title())}, {_place(storm['place'])}",
            "when": _date(first) if first.date() == last.date() else f"{_date(first)} to {_date(last)}", "result": _happened(storm), "questions": asked(root, storm),
            "why": plain.get("why") or v.get("why") or ("Every forecaster was sure of this one, and right." if obvious else "The reasons are written the morning after it ends."),
            "said": [{"who": w, "name": lookback._name(w), "line": each[w]} for w in lookback.cfg()["seats"] if each.get(w)]}


def ideas(root: Path) -> list[dict]:
    """The forecasters' ideas about the models, and how each has done. The event an idea came from never counts as a test."""
    words, done, out = lookback.plain_ideas(root), lookback.tests(root), []
    for h in lookback.hunches(root):
        got = done.get(h["id"], [])
        real, own = [t for t in got if not t["own"]], next((t for t in got if t["own"]), None)
        held = sum(t["verdict"] == "held" for t in real)
        status = f"Held {held} of {len(real)}" if real else "Not tested yet"
        first = f"It {'fit' if own['verdict'] == 'held' else 'did not fit'} the event it came from." if own else ""
        out.append({"id": h["id"], "name": lookback._name(h["seat"]), "idea": words.get(h["id"]) or f"When {h['setup'].rstrip('.')}, then {h['effect'].rstrip('.')}.",
                    "made": _date(datetime.strptime(h["made"], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)) if h["made"] else "", "status": status, "tests": len(real), "first": first, "at": h["made"]})
    out.sort(key=lambda x: (x["tests"], bool(x["first"]), x["at"]), reverse=True)
    return [{k: v for k, v in x.items() if k != "at"} for x in out]


def payload(root: Path) -> dict:
    events, got = [event(root, s) for s in lookback.storms(lookback.rows(root))], ideas(root)
    events = [e for e in events if e["questions"]]
    n = len(events)
    return {"line": f"{n} {'event' if n == 1 else 'events'} checked so far." if n else "Nothing has been checked yet.",
            "caution": f"That is far too few to say who is better. Scores open at {records.cfg()['show_from_spells']} separate stretches of weather.",
            "events": events, "ideas": got,
            "how": "Each number is a chance, as it stood at the end of that day. A 45% chance isn't wrong because the thing happened: what counts is the reasoning, "
                   "and how such chances turn out over many events. The Scorekeeper writes the reasons the morning after an event ends, and every forecaster reads its own "
                   "before the next similar forecast. No idea changes a number by itself."}


def card(now: datetime, root: Path, version: str | None = None, writer: str = "lookcard") -> dict:
    from bb import scoretab
    return scoretab._card("scorecard/lookback/latest", payload(root), now, version, writer)


def main() -> int:
    print(json.dumps(card(datetime.now(timezone.utc), config.ROOT)["payload"], indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
