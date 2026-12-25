"""The Scorecard's Team tab (level P2): who is good at what, and how sure we are.

`scorecard/records/latest` turns bb.standings' answer (reports/scorecard/standings.json, made by the morning run) into
sentences. It scores nothing. A result is said only when there is enough evidence for it: until then the card says how much
there is and how much it takes. The rules are ops/prereg/forecaster-records.md; a "spell" is "a stretch of weather" here.
"Better" and "worse" come only from claims that held up.
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from bb import config, records, standings

CUTS = [("area", "Place"), ("weather", "Weather"), ("lead", "Days ahead")]


def _n(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def _stretches(n: int) -> str:
    return _n(n, "stretch of weather", "stretches of weather")


def label(cut: str, value: str) -> str:
    c = records.cfg()
    if cut == "lead":
        return next(b["name"] for b in c["leads"] if b["id"] == value)
    if " x " in value:
        a, w = value.split(" x ")
        return f"{c['weather'].get(w, w)}, {c['areas'].get(a, a).lower()}"
    return c["areas"].get(value) or c["weather"].get(value) or value


def _where(cut: str, value: str) -> str:
    return "" if cut == "all" else ": " + label(cut, value).lower()


def _names(ns: list[str]) -> str:
    return " or ".join(filter(None, [", ".join(ns[:-1]), ns[-1]]))


def rival(name: str, after: bool = False) -> str:
    return records.cfg()["rivals"][name] if name != "others" else "the draft it read" if after else "the other forecasters"


def _on(weather: list[str]) -> str:
    """" on rain or snow": said when a comparison rests on one or two kinds of weather only."""
    names = records.cfg()["weather"]
    return f" on {_names([names[w].lower() for w in weather])}" if 0 < len(weather) < 3 else ""


def _strength(x: dict, after: bool = False) -> dict:
    word, c = "Better" if x["better"] else "Worse", records.cfg()["claim"]
    what = f"{word} than {rival(x['rival'], after=after)}" + (_on(x["weather"]) if x["cut"] == "all" else _where(x["cut"], x["value"]))
    line = f"Noticed {_date(x['since'])}. " + {"held up": "It held up on the weather after that.", "did not hold up": "It didn't hold up on later weather, so it was probably luck.",
            "early sign": f"Not proven. It gets one test, after {c['later_spells']} more stretches of weather."}[x["state"]]
    if x["state"] == "held up" and x["cut"] != "all":
        line += " Its lead is clearly larger here than elsewhere." if x["only_here"] else " It may simply be better in general: its lead isn't clearly larger here than elsewhere."
    return {"what": what, "state": x["state"], "since": x["since"], "line": line}


def _date(d: str) -> str:
    return f"{date.fromisoformat(d):%-d %b}"


def _model(m: str) -> str:
    """"claude-opus-5-6" -> "Opus 5.6"."""
    parts = m.removeprefix("claude-").split("-")
    return f"{parts[0].title()} {'.'.join(parts[1:])}".strip()


def forecaster(f: dict) -> dict:
    out = {"who": f["who"], "name": f["name"], "answered": f["answered"], "checked": f["scored"], "waiting": f["waiting"], "stretches": f["spells"],
           "needs": f["needs"], "shown": f["shown"],
           "line": f"{_n(f['scored'], 'answer')} checked" + (f", {f['waiting']} waiting." if f["waiting"] else ".")}
    if f["models"]:
        m = f["models"][-1]
        out["model"] = f"{_model(m['to'])} since {_date(m['from'])}." + (f" Instructions changed {_date(f['instructions'][-1]['from'])}." if len(f["instructions"]) > 1 else "")
    if f["shown"]:
        after = f["group"] != "analyst"
        proven = {x["rival"] for x in f["claims"] if x["cut"] == "all" and x["state"] == "held up"}
        open_ = [rival(b, after=after) + _on(f["weather"][b]) for b in f["against"] if b not in proven]
        near = f["echo"]["nws"]
        out |= {"results": [f"Not proven better or worse than {_names(open_)}."] if open_ else [],
                "strengths": [_strength(x, after) for x in f["claims"]],
                "echo": None if near is None else f"Its chances sit {round(100 * near)} points from the Weather Service's on average. Near zero would mean it is only repeating them."}
    return out


def cuts(fs: list[dict], points: dict[str, list[str]]) -> list[dict]:
    """For each way of cutting the record, how much each forecaster has in it. A result appears only where a claim held up."""
    c, out = records.cfg(), []
    order = {"area": list(c["areas"]), "weather": list(c["weather"]), "lead": [b["id"] for b in c["leads"]]}
    for cut, title in CUTS:
        rows = []
        for v in order[cut]:
            got = []
            for f in fs:
                if n := (f["evidence"].get(cut) or {}).get(v):
                    x = next((x for x in f.get("claims") or [] if (x["rival"], x["cut"], x["value"], x["state"]) == ("others", cut, v, "held up")), None)
                    got.append({"who": f["who"], "name": f["name"], "stretches": n,
                                "result": x and f"{'Better' if x['better'] else 'Worse'} than {'the others' if f['group'] == 'analyst' else 'the draft'}."})
            wait = sum((f["to_come"].get(cut) or {}).get(v, 0) for f in fs)
            if got or wait:
                rows.append({"id": v, "label": label(cut, v), "places": ", ".join(points.get(v) or []) if cut == "area" else "", "waiting": wait,
                             "who": sorted(got, key=lambda x: (-x["stretches"], x["name"]))})
        out.append({"id": cut, "title": title, "rows": rows})
    return out


def _enough(g: dict | None) -> bool:
    return bool(g and g.get("margin")) and g["spells"] >= records.cfg()["show_from_spells"]


def _gain(g: dict | None, better: str, worse: str) -> str:
    """A change that should have helped: counts, then a verdict only with the evidence for one."""
    if not g:
        return "none checked yet."
    same = g["n"] - g["helped"] - g["hurt"]
    out = f"{better} {_n(g['helped'], 'time')}, {worse} {g['hurt']}" + (f", no real difference {same}." if same else ".")
    m = g.get("margin")
    if not _enough(g):
        return out
    return out + (" On the whole it helped." if m[0] > 0 else " On the whole it hurt." if m[1] < 0 else " On the whole, no clear difference.")


def roles(r: dict) -> list[dict]:
    rt, w, s, c, e, a = r["red-team"], r["wildcard"], r["scout"], r["chief"], r["standards-editor"], r["arguing"]
    n = rt["moves"]
    out = [{"id": "red-team", "name": "Red Team", "job": "Attacks the draft forecast.", "early": not (_enough(rt["let_stand"]) and _enough(rt["objected_to"])), "lines": [
        f"It objected to {n.get('objected', 0)} of {_n(sum(n.values()), 'change')} the forecasters proposed.",
        "Changes it let stand: " + _gain(rt["let_stand"], "better", "worse"),
        "Changes it objected to: " + _gain(rt["objected_to"], "better", "worse")]},
        {"id": "wildcard", "name": "Wildcard", "job": "Looks for what nobody asked about.", "lines": [
            f"It raised {_n(w['in_words'] + w['checkable'], 'what-if')}. " + (f"{w['settled']} of the {w['checkable']} that can be checked are settled: {w['happened']} happened, and its own odds expected about {w['expected']:g}."
                                                             if w["settled"] else f"{w['checkable']} of them can be checked, still waiting." if w["checkable"] else "They were in words that can't be checked. From 24 Dec it writes them so they can be.")]},
        {"id": "chief", "name": "Chief", "job": "Makes the final number.", "early": not all(_enough(g) for g in c.values()), "lines": [
            "Against the computers' starting number: " + _gain(c["against_start"], "closer", "further off"),
            "Against the draft, before the Red Team: " + _gain(c["against_draft"], "closer", "further off"),
            "Against a plain average of the forecasters: " + _gain(c["against_average"], "closer", "further off")]},
        {"id": "scout", "name": "Scout", "job": "Finds reports the data feeds miss.", "lines": [
            f"{_n(s['items'], 'report')} kept and {s['dropped']} thrown out, because the page it named didn't back them up, over {_n(s['runs'], 'briefing')}.",
            "Whether a report was true isn't measured."]},
        {"id": "standards-editor", "name": "Standards Editor", "job": "Reads each briefing before you do.", "lines": [
            f"It sent back {e['sent_back']} of {_n(e['read'], 'briefing')} with {_n(e['fixes'], 'fix', 'fixes')}. The text changed after {e['changed']} of them."]}]
    names = {k: v["name"] for k, v in records.cfg()["who"].items()}
    second = ["Everyone's second answers: " + _gain(a["all_rounds"], "closer than the first", "further off")]
    second += [f"{names[k]}'s second answers: " + _gain(g, "closer than the first", "further off") for k, g in a["rounds"].items()]
    moved = ["Changes to the final number: " + _gain(a["all_moves"], "helped", "hurt")]
    moved += [f"{names.get(k, k)}'s changes: " + _gain(g, "helped", "hurt") for k, g in a["moves"].items()]
    return out + [{"id": "arguing", "name": "Does arguing help?", "job": "The forecasters answer, read each other, then answer again.",
                   "early": not (_enough(a["all_rounds"]) and _enough(a["all_moves"])), "lines": second + moved}]


def cost(c: dict) -> dict:
    names = records.cfg()["who"]
    rows = sorted(((names.get(k) or {}).get("name", k.replace("-", " ").title()), v) for k, v in c.items())
    total = sum(v["weighted_tokens"] for _, v in rows)
    return {"line": "What each one uses in a briefing, on average. Minutes run from its first step to its last, waiting for the others included." if rows else "What each one costs is saved from the 24 Dec briefing on.",
            "rows": [{"name": n, "share_pct": round(100 * v["weighted_tokens"] / total) if total else 0,
                      "minutes": None if v["minutes"] is None else round(v["minutes"])} for n, v in sorted(rows, key=lambda x: -x[1]["weighted_tokens"])]}


def _others(ss: list[dict]) -> list[dict]:
    out = []
    for s in ss:
        bits = [f"{_n(s['chances'], 'chance')} checked"] if s["chances"] else []
        if s["amounts"]:                        # how far off is on the Forecasts tab, where everyone is set beside the same days
            bits.append(f"{_n(s['amounts'], 'high or low', 'highs and lows')} checked")
        held = [x for x in s.get("claims") or [] if x["state"] == "held up"]
        out.append({"name": s["name"], "line": ", ".join([*bits, _stretches(s["spells"])]) + ".",
                    "beside": " ".join(f"{'Better' if x['better'] else 'Worse'} than the National Blend{_on(x['weather'])}, and it held up." for x in held) or None})
    return out


def payload(s: dict) -> dict:
    fs = s["forecasters"]
    analysts = [f for f in fs if f["group"] == "analyst"]
    ready = [f for f in fs if f["shown"]]
    held = [x for f in ready for x in f["claims"] if x["state"] == "held up" and x["better"]]
    most, needs = max(f["spells"] for f in fs), fs[0]["needs"]
    if ready:
        lead = (f"{_n(len(held), 'strength has', 'strengths have')} held up so far." if held else "No forecaster has a proven strength yet.")
    else:
        lead = "Too early to say who is best at anything."
    by = max((f["ready_by"] for f in analysts if f["ready_by"]), default=None)
    why = (f"A forecaster's scores show once it has been checked on {needs} separate stretches of weather. The most any has is {most}."
           + (f" At one briefing a day, that is about {date.fromisoformat(by):%B %Y}." if by and not all(f["shown"] for f in analysts) else ""))
    done = s["record"]["status"]
    return {"title": "Who is good at what", "lead": lead, "why": why,
            "record": f"{s['record']['rows']:,} forecasts saved since {date.fromisoformat(s['first_day']):%-d %B}, from everyone and every model. {done.get('scored', 0):,} have been checked against what happened.",
            "forecasters": [forecaster(f) for f in fs], "cuts": cuts(fs, s["points"]), "roles": roles(s["roles"]), "cost": cost(s["roles"]["cost"]), "others": _others(s["sources"]),
            "note": "A stretch of weather is one part of the country over three days, however many questions were asked in it, because those answers are right or "
                    "wrong together. Two parts of the country are followed, so 50 stretches are about 25 three-day blocks, and one large storm can count in both. "
                    "With this many comparisons some look good by luck. So a strength is looked for once a month, tested once on later weather, and the result stands."}


def card(now: datetime, root: Path, version: str | None = None, writer: str = "recordcard") -> dict | None:
    from bb import scoretab
    try:
        s = json.loads((root / standings.OUT).read_text())
    except (OSError, ValueError):
        return None
    return scoretab._card("scorecard/records/latest", payload(s), now, version, writer)


def main() -> int:
    c = card(datetime.now(timezone.utc), config.ROOT)
    print(json.dumps(c and c["payload"], indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
