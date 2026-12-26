"""Each forecaster learns how its own forecasts turned out (JC-LB-1 to 3; ops/prereg/lookback.md).

- **Why** (`review_section`, `file_reviews`): once a storm's questions are settled, the morning run asks the Scorekeeper what each
  forecaster argued, what held up and what didn't, for good forecasts as well as bad ones. It also says how the storm bears on the
  ideas about the models that forecasters wrote in their memos' `lessons`. One file a storm, words only: reports/lookback/<id>.json.
- **Told** (`section`): every briefing's brief carries that forecaster's own results on the past storms most like today's: what it
  said, what it argued, what the others and the models said, what happened, and why. Picked for likeness, never for being misses.

    python -m bb.lookback show --seat local-analyst --case CASE     what that brief would carry
    python -m bb.lookback due                                       storms waiting for a reason
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, records, units

UTC = timezone.utc
OUT = "reports/lookback"
IDEAS = OUT + "/words/ideas.json"
REF = re.compile(r"\{\{ref:[^}]*\}\}")
KIND = {"K": "temperature", "m": "length", "m/s": "speed", "m s-1": "speed"}
VERDICTS = ("held", "failed", "doesn't apply")


def cfg() -> dict:
    return config.load("lookback")


def _t(s: str) -> datetime:
    return records._t(s)


def _pct(p) -> str:
    return f"{min(100, max(0, round(float(p) * 100)))}%"


def _day(t: datetime) -> str:
    t = t.astimezone(ZoneInfo(records.cfg()["tz"]))
    return f"{t:%a} {t.day} {t:%b}"


def _name(who: str) -> str:
    return (records.cfg()["who"].get(who) or {}).get("name", who)


def _json(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _cut(text: object, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "..."


# ----- the settled storms ---------------------------------------------------------------------------
def rows(root: Path | None = None) -> list[dict]:
    """The saved record (bb.records, rebuilt each morning), chances that have settled. K-ville's own nights stay out."""
    out = []
    for f in sorted(((root or config.ROOT) / records.cfg()["out_dir"]).glob("*.csv")):
        with open(f, newline="") as fh:
            for r in csv.DictReader(fh):
                if r["status"] == "scored" and r["p"] and r["case"] and r["weather"] != "grace" and r["lead"] != "open":
                    out.append({**r, "p": float(r["p"]), "happened": int(r["happened"]), "round": int(r["round"] or 0)})
    return out


def _family(weather: str) -> str:
    return "rain" if weather == "heavy_rain" else weather


def storms(rs: list[dict]) -> list[dict]:
    """Briefing questions grouped into storms: one place, one kind of weather, hours that overlap. Newest first."""
    seats, gap = set(cfg()["seats"]), timedelta(hours=cfg()["gap_h"])
    by = defaultdict(list)
    for r in rs:
        if r["question"].startswith("E") and r["end_utc"]:
            by[(r["point"] or r["place"], _family(r["weather"]))].append(r)
    out = []
    for (place, weather), got in by.items():
        got.sort(key=lambda r: r["start_utc"])
        groups: list[list[dict]] = []
        end = None
        for r in got:
            if end is None or _t(r["start_utc"]) > end + gap:
                groups.append([])
                end = _t(r["end_utc"])
            groups[-1].append(r)
            end = max(end, _t(r["end_utc"]))
        for g in groups:
            if not any(r["who"] in seats for r in g):
                continue
            # named by its first hours: the id must not move when the storm is asked about again
            sid = re.sub(r"[^a-z0-9]+", "-", f"{place} {weather} {g[0]['start_utc'][:10]}".lower()).strip("-")
            out.append({"id": sid, "place": g[-1]["place"], "point": place, "weather": weather, "area": g[0]["area"], "rows": g,
                        "start": _t(g[0]["start_utc"]), "end": max(_t(r["end_utc"]) for r in g), "cases": sorted({r["case"] for r in g})})
    return sorted(out, key=lambda s: s["end"], reverse=True)


def _wording(root: Path, r: dict) -> str:
    q = _json(root / "cases" / r["case"] / "question.json") or {}
    return next((str(e.get("wording", "")).rstrip(". ") for e in q.get("events", []) if e["id"] == r["question"]), r["question"])


def _memo(root: Path, r: dict) -> dict:
    return _json(root / "cases" / r["case"] / r["source"]) or {}


def questions(storm: dict) -> list[list[dict]]:
    """The storm's rows by the line asked about, lowest amount first."""
    by = defaultdict(list)
    for r in storm["rows"]:
        by[(float(r["line"] or 0), r["op"], r["happened"])].append(r)
    return [sorted(by[k], key=lambda r: (r["made_utc"], r["round"])) for k in sorted(by)]


def _said(rs: list[dict]) -> str:
    """One forecaster's chances on one question over time"""
    runs: dict[str, dict[int, dict]] = {}
    for r in rs:
        runs.setdefault(r["run"], {})[r["round"]] = r
    out = []
    for got in runs.values():
        first, last = got[min(got)], got[max(got)]
        changed = f" ({_pct(last['p'])} after the challenge)" if _pct(last["p"]) != _pct(first["p"]) else ""
        out.append(f"{_pct(first['p'])}{changed} on {_day(_t(first['made_utc']))}")
    return ", then ".join(out)


def _measured(r: dict) -> str:
    if r["measured"] == "" or r["units"] not in KIND:
        return ""
    return f" ({units.render(float(r['measured']), KIND[r['units']])})"


def _others(q: list[dict], me: str | None) -> str:
    """What everyone else said the last time `me` answered this question (the last time anyone did, with no `me`)."""
    seats = cfg()["seats"]
    mine = [r for r in q if (r["who"] == me if me else r["who"] in seats)]
    if not mine:
        return ""
    last = {r["who"]: r for r in q if r["run"] == mine[-1]["run"]}
    order = ("analyst", "after", "model", "official", "team")
    shown = [w for g in order for w in records.cfg()["who"] if w in last and w != me and last[w]["group"] == g
             and w not in ("models", "desk_team_without_novel", "desk_team_full", "desk_team_flat_limit", "draft")]
    return ", ".join(f"{_name(w)} {_pct(last[w]['p'])}" for w in shown)


# ----- why: the reviewer's part -----------------------------------------------------------------------
def path(root: Path, sid: str) -> Path:
    return root / OUT / f"{sid}.json"


def review(root: Path, storm: dict) -> dict:
    return _json(path(root, storm["id"])) or {}


def due(now: datetime, root: Path, rs: list[dict] | None = None) -> list[dict]:
    """Settled storms nobody has explained yet, the oldest first so none ages out behind newer ones."""
    c = cfg()["review"]
    rs = rows(root) if rs is None else rs

    def plain(s: dict) -> bool:                    # everyone was sure and right: the numbers say it all
        return all(abs(r["p"] - r["happened"]) <= c["plain"] for r in s["rows"] if r["who"] in cfg()["seats"])
    late = [s for s in storms(rs) if not plain(s) and not review(root, s) and now - timedelta(days=c["back_days"]) <= s["end"] <= now]
    return late[::-1][:c["max_per_run"]]


def hunches(root: Path) -> list[dict]:
    """The ideas about the models that forecasters wrote in `lessons`, each once a case, as it last put it."""
    out: dict[tuple, dict] = {}
    for f in sorted((root / "cases").glob("*/runs/*/memos/r[12]/*.json")) + sorted((root / "cases").glob("*/runs/*/challenge/*.json")):
        case = f.relative_to(root / "cases").parts[0]
        if f.name.endswith(".check.json") or case.startswith("kville"):
            continue
        m = _json(f)
        for n, x in enumerate((m if isinstance(m, dict) else {}).get("lessons") or []):
            if isinstance(x, dict) and x.get("setup") and x.get("effect"):
                stamp = re.search(r"\d{8}T\d{6}", str(f))
                seat = m.get("seat", f.stem)
                q = _json(root / "cases" / case / "question.json") or {}
                kinds = {_family(e["weather"]) for ev in q.get("events", []) if (e := records._event_meta(ev))}
                out[(case, seat, n)] = {"id": f"{seat}:{case}:{n}", "seat": seat, "case": case, "made": stamp.group(0) if stamp else "",
                                        "weather": sorted(kinds), "setup": x["setup"], "effect": x["effect"]}
    return list(out.values())


def plain_ideas(root: Path) -> dict[str, str]:
    """{idea id"""
    return _json(root / IDEAS) or {}


def tests(root: Path) -> dict[str, list[dict]]:
    """{hunch id: [{storm, verdict, because, own}]} from every reviewed storm. `own`: the storm the idea was written about, which
    shows how it fared but never counts as a test of it."""
    out = defaultdict(list)
    for f in sorted((root / OUT).glob("*.json")):
        d = _json(f) or {}
        for h in d.get("hunches") or []:
            if h["verdict"] != "doesn't apply":
                out[h["id"]].append({**h, "storm": d["storm"], "what": d["what"]})
    return out


def _hunches_for(root: Path, storm: dict) -> list[dict]:
    """Ideas worth asking about: the same kind of weather, written before the storm was over."""
    end = storm["end"].strftime("%Y%m%dT%H%M%S")
    got = [h for h in hunches(root) if storm["weather"] in h["weather"] and h["made"] < end]
    got.sort(key=lambda h: (h["case"] in storm["cases"], h["made"]), reverse=True)
    return got[:cfg()["review"]["hunches_max"]]


def _nearby(storm: dict, get) -> list[str]:
    """Snow measured by every official and volunteer station around the place over the storm's days."""
    if storm["weather"] != "snow":
        return []
    from urllib.parse import urlencode
    from bb.officiallog import km
    at = next((m["at"] for r in storm["rows"] if (m := _meta(r, storm["root"]))), None)
    if at is None:
        return []
    tz, near = ZoneInfo(records.cfg()["tz"]), cfg()["review"]["near_km"]
    d0, d1 = storm["start"].astimezone(tz).date(), (storm["end"] - timedelta(minutes=1)).astimezone(tz).date() + timedelta(days=1)   # volunteers report the next morning
    dy, dx = near / 111, near / 80
    ask = {"bbox": f"{at[1] - dx:.3f},{at[0] - dy:.3f},{at[1] + dx:.3f},{at[0] + dy:.3f}", "sdate": d0.isoformat(), "edate": d1.isoformat(),
           "elems": [{"name": "snow"}, {"name": "pcpn"}], "meta": "name,ll,elev"}
    base = config.load("outcomes")["acis_url"].rsplit("/", 1)[0] + "/MultiStnData?"
    got = json.loads(get(base + urlencode({"params": json.dumps(ask)}), None).decode()).get("data") or []

    def total(days, i):
        v = [d[i] for d in days]
        nums = [0.0 if x == "T" else float(x) for x in v if re.fullmatch(r"T|\d+(\.\d+)?", x)]
        return (sum(nums), len(v) - len(nums)) if nums else None
    out = []
    for s in got:
        snow, wet = total(s["data"], 0), total(s["data"], 1)
        if snow is None or snow[1] > len(s["data"]) / 3 or not s["meta"].get("ll"):
            continue
        far = km(at[0], at[1], s["meta"]["ll"][1], s["meta"]["ll"][0])
        gaps = f", {snow[1]} of {len(s['data'])} days missing" if snow[1] else ""
        out.append((far, f"{s['meta']['name'].title()}, {far:.0f} km away, {float(s['meta'].get('elev') or 0):.0f} ft up: {snow[0]:.1f} in of snow"
                         + (f", {wet[0]:.2f} in of water" if wet and not wet[1] else "") + gaps))
    return [t for _, t in sorted(out)[:14]]


def _meta(r: dict, root: Path) -> dict | None:
    q = _json(root / "cases" / r["case"] / "question.json") or {}
    e = next((e for e in q.get("events", []) if e["id"] == r["question"]), None)
    return records._event_meta(e) if e else None


def _argued(root: Path, storm: dict) -> list[str]:
    """Each forecaster's newest reasoning, and the run in the last three days that was furthest off, quoted, so the reviewer needs few reads."""
    def quote(w: str, m: dict, src: str) -> str:
        text = " ".join(filter(None, [m.get("bottom_line"), m.get("revision")]))
        return f"{w}, `{src}`: \"{_cut(REF.sub('[number]', text), cfg()['review']['argued_chars'])}\""
    out = []
    for w in cfg()["seats"]:
        mine = [r for r in storm["rows"] if r["who"] == w]
        runs = [(r["case"], r["run"]) for r in storm["rows"]]
        if mine:
            last = max(mine, key=lambda r: (r["made_utc"], r["round"]))
            off = max((r for r in mine if float(r["lead_h"]) < 84), key=lambda r: (abs(r["p"] - r["happened"]), r["round"]), default=last)
            if off["run"] != last["run"]:
                out.append(quote(f"{w} at its furthest off ({_pct(off['p'])} on {_day(_t(off['made_utc']))})", _memo(root, off), f"cases/{off['case']}/{off['source']}"))
            m, src = _memo(root, last), f"cases/{last['case']}/{last['source']}"
        elif w == "red-team":                      # its challenge counts also when it gave no chance of its own
            src = next((f"cases/{c}/runs/{r}/challenge/red-team.json" for c, r in reversed(runs)
                        if (root / "cases" / c / "runs" / r / "challenge" / "red-team.json").is_file()), "")
            m = _json(root / src) if src else None
        else:
            continue
        if m:
            out.append(quote(w, m, src))
    return out


def review_section(now: datetime, root: Path, get=None, picked: list[dict] | None = None) -> str:
    """The Scorekeeper's second job, added to its brief: the settled storms, who said what, and what to hand back. "" for none."""
    picked = due(now, root) if picked is None else picked
    if not picked:
        return ""
    c = cfg()["review"]
    out = ["## Look back at what the forecasters said", "",
           "Each forecaster reads your answer before its next similar forecast, so this is how the team gets better. For each storm below, read the "
           "memos and say what decided the outcome, which arguments held up and which didn't, and what was knowable at the time. A good forecast "
           "deserves the same care as a bad one: say whether the reasoning was right or the result was lucky.", "",
           "- **Be fair.** A 45% chance isn't wrong because the event happened. The fault, when there is one, is in the reasoning: a source counted "
           "twice, an effect assumed and not checked, a warning set aside.",
           "- **Don't turn one storm into a rule.** Say what to check next time, not which way to lean.",
           "- **Check the claim against the ground.** Where a forecaster said the place would differ from its surroundings, compare the stations.",
           "- Write in plain sentences. Digits are fine here; copy them, never work them out.",
           "- Your turns are few. What each argued is quoted below, so open only the memos that settle a question, several in one turn, and hand "
           "back with what you have rather than run out.", ""]
    for s in picked:
        out += [f"### {s['id']}", ""]
        for q in questions(s):
            last = q[-1]
            out.append(f"- **{_wording(root, last)}**: {'it happened' if last['happened'] else 'it did not happen'}{_measured(last)}.")
            for w in cfg()["seats"]:
                if mine := [r for r in q if r["who"] == w]:
                    out.append(f"  - {w}: {_said(mine)}")
            if o := _others(q, None):
                out.append(f"  - Everyone at the last briefing with the forecasters: {o}")
        runs = sorted({(r["made_utc"], f"cases/{r['case']}/runs/{r['run']}") for r in s["rows"] if r["who"] in cfg()["seats"]})
        out += ["- What each argued:", *[f"  - {x}" for x in _argued(root, s)]]
        out.append("- Every run's memos, oldest first (`memos/r1`, `memos/r2`, `challenge` in each): " + ", ".join(dict.fromkeys(f"`{p}`" for _, p in runs)) + ".")
        try:
            from bb import grib
            near = _nearby({**s, "root": root}, get or grib.http_get)
        except Exception as e:  # noqa: BLE001 - a gap in the brief, not a failed run
            near = [f"not available ({type(e).__name__})"]
        if near:
            out += ["- Snow measured around it over those days:", *[f"  - {x}" for x in near]]
        if hs := _hunches_for(root, s):
            out += ["- Ideas about the models written before it was over. Does this storm fit the setup, and did the effect show?",
                    *[f"  - `{h['id']}`: when {h['setup'].rstrip('.')}, then {h['effect'].rstrip('.')}." for h in hs]]
        out.append("")
    new = [h for h in hunches(root) if h["id"] not in plain_ideas(root)][-c["hunches_max"]:]
    if new:
        out += ["### Ideas Owner can't read yet", "", *[f"- `{h['id']}`: when {h['setup'].rstrip('.')}, then {h['effect'].rstrip('.')}." for h in new], ""]
    sample = {"lookbacks": [{"storm": picked[0]["id"], "why": "...", "forecasters": {cfg()["seats"][1]: "..."},
                             "plain": {"why": "...", "forecasters": {cfg()["seats"][1]: "..."}},
                             "hunches": [{"id": "...", "verdict": " | ".join(VERDICTS), "because": "..."}]}]}
    if new:
        sample["ideas"] = {new[0]["id"]: "..."}
    out += ["Add this to the same JSON object you hand back (with an empty `explanations` list when no miss is listed above):", "",
            "```json", json.dumps(sample, indent=1), "```", "",
            f"`why`: up to {c['why_chars']} characters on what decided it. `forecasters`: for each one that answered, up to {c['seat_chars']} characters, "
            "spoken to it (\"You...\"): what was sound, what wasn't, and what to check next time. Leave out a storm you can't explain.",
            f"`plain`: the same for Owner's Scorecard, up to {c['plain_why_chars']} and {c['plain_seat_chars']} characters. Owner is not a forecaster and reads it in seconds: everyday words, no "
            "abbreviations or model jargon, about the forecaster and not to it (\"Assumed the valley would get less, without checking\"). It says why each "
            "one landed where it did, and never that one is better than another."
            + (f" `ideas`: each idea listed above in one such sentence, up to {c['plain_seat_chars']} characters." if new else ""), ""]
    return "\n".join(out)


def file_reviews(rep: dict, run: str, root: Path, now: datetime | None = None) -> dict:
    """Save the reviewer's words. Returns {"filed": [...], "refused": [{"event", "why"}]}; a refusal is asked again, not lost."""
    c, filed, refused = cfg()["review"], [], []
    got = rep.get("lookbacks")
    if not isinstance(got, list):
        return {"filed": [], "refused": []}
    known = {s["id"]: s for s in storms(rows(root))}
    ideas = {h["id"]: h for h in hunches(root)}
    for x in got:
        x = x if isinstance(x, dict) else {}
        s = known.get(x.get("storm")) if isinstance(x.get("storm"), str) else None
        why = " ".join(str(x.get("why") or "").split())
        if s is None or not why:
            refused.append({"event": x.get("storm"), "why": "each look-back needs a storm from the brief and a why"})
            continue
        said = x.get("forecasters") if isinstance(x.get("forecasters"), dict) else {}
        checks = []
        for h in x.get("hunches") if isinstance(x.get("hunches"), list) else []:
            if isinstance(h, dict) and h.get("id") in ideas and h.get("verdict") in VERDICTS:
                checks.append({"id": h["id"], "verdict": h["verdict"], "because": _cut(h.get("because"), c["seat_chars"]), "own": ideas[h["id"]]["case"] in s["cases"]})
        from bb.output import atomic_write
        doc = {"schema": "lookback.v1", "storm": s["id"], "what": f"{records.cfg()['weather'].get(s['weather'], s['weather']).lower()} at {s['place']}, {_day(s['start'])}",
               "why": _cut(why, c["why_chars"]), "forecasters": {w: _cut(t, c["seat_chars"]) for w, t in said.items() if w in cfg()["seats"] and isinstance(t, str) and t.strip()},
               "plain": _plain(x.get("plain"), c), "hunches": checks, "run": run, "written_utc": (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")}
        p = path(root, s["id"])
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(p, (json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode())
        filed.append(s["id"])
    words = {k: _cut(v, c["plain_seat_chars"]) for k, v in (rep["ideas"] if isinstance(rep.get("ideas"), dict) else {}).items() if k in ideas and isinstance(v, str) and v.strip()}
    if words:
        from bb.output import atomic_write
        (root / IDEAS).parent.mkdir(parents=True, exist_ok=True)
        atomic_write(root / IDEAS, (json.dumps({**plain_ideas(root), **words}, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode())
    return {"filed": filed, "refused": refused}


def _plain(x: object, c: dict) -> dict | None:
    """"""
    if not isinstance(x, dict) or not isinstance(x.get("why"), str) or not x["why"].strip():
        return None
    said = x.get("forecasters") if isinstance(x.get("forecasters"), dict) else {}
    return {"why": _cut(x["why"], c["plain_why_chars"]), "forecasters": {w: _cut(t, c["plain_seat_chars"]) for w, t in said.items() if w in cfg()["seats"] and isinstance(t, str) and t.strip()}}


# ----- told: the forecaster's part --------------------------------------------------------------------
def _today(q: dict, side: dict | None) -> list[dict]:
    """The weather, place and lead of what this case asks: the events, then the standing questions."""
    at = _t(q["asked_utc"]) if q.get("asked_utc") else datetime.now(UTC)
    metas = [m for e in q.get("events", []) if (m := records._event_meta(e))]
    out = []
    for m, main in [(m, True) for m in metas] + [(records._question_meta(k), False) for k in (side or {}).get("questions") or []]:
        ar, _, point = records.area(*m["at"])
        out.append({"weather": _family(m["weather"]), "area": ar, "point": point or m["place"], "lead": records.lead_band((m["start"] - at).total_seconds() / 3600), "main": main})
    return out


def alike(storm: dict, today: list[dict], seat: str) -> int:
    """How much a past storm is like today's questions: the same weather is a must, then the place, the kind of place, how far ahead."""
    leads = {r["lead"] for r in storm["rows"] if r["who"] == seat}
    return max((4 * (t["point"] == storm["point"]) + 2 * (t["area"] == storm["area"]) + (t["lead"] in leads) + 1
                for t in today if t["main"] and t["weather"] == storm["weather"]), default=0)


def _storm_lines(root: Path, storm: dict, seat: str) -> list[str]:
    head = records.cfg()["weather"].get(storm["weather"], storm["weather"])
    out = [f"### {head} at {storm['place']}, {_day(storm['start'])} to {_day(storm['end'])}", ""]
    mine: list[dict] = []
    for q in questions(storm):
        got = [r for r in q if r["who"] == seat]
        if not got:
            continue
        mine += got
        out.append(f"- **{_wording(root, q[-1])}**: {'it happened' if q[-1]['happened'] else 'it did not happen'}{_measured(q[-1])}. You said {_said(got)}."
                   + (f" The others then: {o}." if (o := _others(q, seat)) else ""))
    last = max(mine, key=lambda r: (r["made_utc"], r["round"]))
    if argued := _memo(root, last).get("bottom_line"):
        out.append(f"- You argued: \"{_cut(REF.sub('[number]', argued), cfg()['argued_chars'])}\" (`cases/{last['case']}/{last['source']}`)")
    rv = review(root, storm)
    if rv.get("why"):
        out.append(f"- Why it went that way: {rv['why']}")
    if (rv.get("forecasters") or {}).get(seat):
        out.append(f"- About your forecast: {rv['forecasters'][seat]}")
    return out + [""]


def lean(rs: list[dict], seat: str, weather: str) -> str:
    """How this forecaster's chances ran against what happened, for one kind of weather; only the count until there is enough."""
    c = cfg()
    best: dict[tuple, dict] = {}
    for r in rs:                                  # one answer a question and day, its last word that day
        if r["who"] == seat and _family(r["weather"]) == weather:
            k = (r["place"], r["start_utc"], r["end_utc"], r["line"], r["made_utc"][:10])
            if k not in best or (r["made_utc"], r["round"]) >= (best[k]["made_utc"], best[k]["round"]):
                best[k] = r
    got = list(best.values())
    n = len({r["spell"] for r in got})
    if not n:
        return ""
    name = records.cfg()["weather"].get(weather, weather)
    head = f"- **{name}**: {len(got)} settled answer{'s' * (len(got) != 1)} from {n} separate stretch{'es' * (n != 1)} of weather"
    if n < c["lean_from"]:
        return head + ", too few to show which way you lean."
    bits = []
    for a, b in zip(c["bands"], c["bands"][1:]):
        if band := [r for r in got if a <= r["p"] < b]:
            bits.append(f"when you said {_pct(a)} to {_pct(min(b, 1))} ({len(band)}), you averaged {_pct(sum(r['p'] for r in band) / len(band))} "
                        f"and it happened {_pct(sum(r['happened'] for r in band) / len(band))} of the time")
    return head + ": " + "; ".join(bits) + "."


def _hunch_lines(root: Path, seat: str, weather: set[str]) -> list[str]:
    done, out = tests(root), []
    for h in hunches(root):
        got = done.get(h["id"], [])
        if not weather & set(h["weather"]) or not got:
            continue
        real = [t for t in got if not t["own"]]
        held = sum(t["verdict"] == "held" for t in real)
        tally = f"tested on {len(real)} later storm{'s' * (len(real) != 1)}: held on {held}" if real else "not tested on a later storm yet"
        own = next((t for t in got if t["own"]), None)
        if own:
            tally += f"; on the storm it was written about it {'held' if own['verdict'] == 'held' else 'failed'}"
        whose = "Yours" if h["seat"] == seat else _name(h["seat"])
        out.append(((h["seat"] == seat, len(real), h["made"]), f"- {whose}: when {h['setup'].rstrip('.')}, then {h['effect'].rstrip('.')}. **{tally[0].upper() + tally[1:]}.** {got[-1]['because']}".rstrip()))
    return [t for _, t in sorted(out, reverse=True)[:cfg()["hunches_max"]]]


def section(q: dict, seat: str, side: dict | None = None, root: Path | None = None) -> str:
    """"How your past forecasts turned out", for one forecaster's brief ("" when it has none like today's)."""
    c, root = cfg(), root or config.ROOT
    if not c["enabled"] or seat not in c["seats"] or str(q.get("case", "")).startswith("kville"):
        return ""
    asked = _t(q["asked_utc"]) if q.get("asked_utc") else datetime.now(UTC)
    rs = [r for r in rows(root) if _t(r["end_utc"] or r["start_utc"]) <= asked and r["case"] != q.get("case")]
    today = _today(q, side)
    past = [(alike(s, today, seat), s["end"], s) for s in storms(rs) if any(r["who"] == seat for r in s["rows"])]
    past = [s for n, _, s in sorted((x for x in past if x[0]), key=lambda x: x[:2], reverse=True)[:c["show_max"]]]
    kinds = list(dict.fromkeys(t["weather"] for t in today))
    leans = [x for w in kinds if (x := lean(rs, seat, w))]
    if not past and not leans:
        return ""
    out = ["", "## How your past forecasts turned out", "",
           "This is here to make today's number better, not to have you answer for the last one. One storm shows how a miss can happen, not which way to "
           "lean: a 30% chance should come in about three times in ten. Use what fits today's setup, and trust a pattern only as far as the number of "
           "separate storms behind it. If something here changes your view, say so in your evidence.", ""]
    if past:
        out += ["The settled storms most like today's questions, picked for likeness and not for being misses:", ""]
        for s in past:
            out += _storm_lines(root, s, seat)
    if leans:
        out += ["Your settled answers so far:", "", *leans, ""]
    if hs := _hunch_lines(root, seat, {t["weather"] for t in today if t["main"]}):
        out += ["Ideas the team wrote down about the models, and how they have done. None changes a number by itself:", "", *hs, ""]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.lookback", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show")
    s.add_argument("--seat", required=True)
    s.add_argument("--case", required=True)
    sub.add_parser("due")
    a = ap.parse_args(argv)
    if a.cmd == "due":
        print("\n".join(x["id"] for x in due(datetime.now(UTC), config.ROOT)) or "none")
        return 0
    from bb import skillq
    d = config.ROOT / "cases" / a.case
    print(section(json.loads((d / "question.json").read_text()), a.seat, skillq.read(d)) or "nothing like it yet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
