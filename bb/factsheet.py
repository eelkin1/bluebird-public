"""The fact sheet: every number the Chief may use, as a named placeholder with a preview (level BQ
segment 2, audit fix B2, JC-115).

    build(case_id, run_id, wn3_ref=None, partial_gaps=(), official_ref=None, now=None) -> str
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from bb import case as bbcase
from bb import config, output, refs, render
from bb import skeleton as sk


def _preview(placeholder: str, case_id: str, run_id: str) -> str | None:
    try:
        return render.render(placeholder, case_id, run_id)[0]
    except (refs.RefError, ValueError, KeyError, OSError):
        return None


class _Sheet:
    def __init__(self, case_id: str, run_id: str):
        self.case, self.run = case_id, run_id
        self.lines: list[str] = []

    def h(self, title: str) -> None:
        self.lines += ["", f"## {title}", ""]

    def say(self, text: str) -> None:
        self.lines.append(f"- {text}")

    def ready(self, label: str, text: str) -> None:
        """A sentence code wrote, usable as it is; its placeholders shown filled too."""
        line = f"- Ready line{label}: {text}"
        if refs.PLACEHOLDER.search(text):
            shown = _preview(text, self.case, self.run)
            if shown is None:
                return
            line += f" → \"{shown}\""
        self.lines.append(line)

    def num(self, path: str, fmt: str, meaning: str) -> bool:
        """One named number; left out when it doesn't resolve (lint would refuse it)."""
        ph = sk.ref(path, fmt)
        shown = _preview(ph, self.case, self.run)
        if shown is None:
            return False
        self.lines.append(f"- `{ph}` → \"{shown}\": {meaning}")
        return True


def _about(code: str | None) -> str:
    if not code:
        return "a new mechanism"
    m = (config.load("mechanisms").get("mechanisms") or {}).get(code) or {}
    about = (m.get("about") or "").split(" (")[0].rstrip(".")
    return f"{code.replace('_', ' ').lower()}" + (f": {about}" if about else "")


def _window(ej: dict, now: datetime) -> str:
    w = ej.get("window") or {}
    if not w.get("start_utc"):
        return "no window"
    return f"{bbcase.when(w['start_utc'], now)} to {bbcase.when(w['end_utc'], now)}"


def build(case_id: str, run_id: str, wn3_ref: str | None = None, partial_gaps: list[str] | tuple = (),
          official_ref: str | None = None, now: datetime | None = None) -> str:
    rdir = bbcase.run_dir(case_id, run_id)
    q = json.loads((bbcase.case_path(case_id) / "question.json").read_text())
    base = {e["event"]: e for e in (sk._load(rdir / "baseline.json") or {}).get("events", [])}
    asm_doc = sk._load(rdir / "assembled.json") or {}
    asm = {e["event"]: e for e in asm_doc.get("events", [])}
    wn3, attribution = sk._wn3(case_id, wn3_ref)
    off = sk._official(case_id, official_ref)
    now = now or datetime.now(timezone.utc)
    evs = [e["id"] for e in q["events"]]
    numbered = [e for e in evs if (asm.get(e) or {}).get("p_team") is not None]
    tz = bbcase.owner_tz(now)
    s = _Sheet(case_id, run_id)

    s.lines += [f"# Fact sheet: {q.get('question', '').strip()}", "",
                "Every number Owner may see is below as a placeholder. Paste the placeholder (the part in "
                "backticks) into your prose; the quoted preview is what he will see. Never type a preview. "
                "Write the briefing as knowledge/good-briefing.md describes; this sheet is what you may cite, "
                "not an order to cite all of it.",
                "", f"Owner's time zone today: {tz}. Ready times below already show Eastern time and his zone.",
                f"Where Owner is: {bbcase.owner_where(now)}. Say why the answer matters to him there (a trip, "
                "a plan, getting back), or say once that it's general."]

    s.h("The question")
    s.say(f"Asked: \"{q.get('question', '').strip()}\" ({bbcase.when(q['asked_utc'], now) if q.get('asked_utc') else 'time not logged'}).")
    s.say("A plan depends on it: " + (f"yes ({q['plan_id']})." if q.get("plan_id") else
                                       "no plan of his is known for this question."))
    for e, ej in zip(evs, q["events"]):
        s.say(f"{e}: {(ej.get('wording') or 'no wording').rstrip('.')}. Window: {_window(ej, now)}."
              + ("" if e in numbered else " No number came through for this one: answer it in words."))
    _quick_words(s, case_id)

    probs = {e: asm[e].get("p_team") for e in numbered}
    s.h("The answer (the team's number is the headline)")
    for e in numbered:
        a = asm[e]
        s.num(f"asm-{e}.p_team", "pctword", f"the team's number for {e}"
              + ("; the headline" if e == numbered[0] else "")
              + {"forecasters": ". No computer model counts this, so it is the middle of the forecasters' own odds: say so in a few words",
                 "quick_take": ". The models didn't come through this time, so it is the quick take's number: say so in a few words"}
              .get(a.get("basis") or "", ""))
        from bb import events
        stop = events.counted_at(next(x for x in q["events"] if x["id"] == e))
        if stop:
            s.say(f"{e} is counted at {stop}, the likeliest stop on the route. Name that stop beside the number; the chance somewhere "
                  "along the drive is at least as high.")
        s.num(f"q-{e}.line", "line", f"what {e} is the chance of, amount included: the way to write that amount anywhere in the briefing")
        conf = a.get("confidence") or {}
        if conf.get("label"):
            # step 1 F2 1.9: a rounded typical move, never "could still move 9 points" as if it were a limit
            if not s.num(f"asm-{e}.confidence.shift_pts", "count",
                         f"{conf['label']} confidence: a typical move for {e} before he decides, in percentage "
                         "points, either way (say it as \"Confidence is "
                         f"{conf['label']}: the chance often moves about N points either way\", with that word for the confidence and "
                         "no other; it can move more, so never write it as a limit)"):
                s.say(f"{e} confidence: {conf['label']}" + (f" ({conf['why']})" if conf.get("why") else "") + ".")
        if e == (numbered[0] if numbered else None):
            call = sk._call_line(q, probs, now)
            if call:
                s.say(f"Code's plain call, at Owner's own act-at levels: \"{call}\" His phone gets the same call.")
            if sk._quick_changed(case_id, e, a):
                s.say("The quick take gave a different answer: code put a \"Changed from the quick take\" line "
                      "first; say what changed and why.")
    if not numbered:
        s.say("No team number for this question: say so plainly in the first line, then answer in words from the "
              "sources and the team's reading.")
    elif evs[0] not in numbered:
        s.say(f"No number came through for {evs[0]}: answer it plainly in words first, then give {numbered[0]}'s number.")
    if not (numbered and sk._call_line(q, probs, now)):
        s.say(f"Next model runs: \"{sk._check_back(q, now)}\"")

    shut = (sk._load(rdir / "accept.json") or {}).get("closed") or {}       # the numbers no forecaster may change (bb.assemble closed)
    s.h("Model reference (not the headline)")
    if not numbered:
        s.say("None.")
    for e in numbered:
        b, a = base.get(e, {}), asm[e]
        lab = asm_doc.get("label") or a.get("label")
        s.num(f"base-{e}.p_base", "pct", f"the model baseline for {e}"
              + (", uncalibrated (no bias correction yet)" if lab == "uncalibrated" else ""))
        if a.get("backstop_hit"):
            s.num(f"asm-{e}.p_before_backstop", "pctword",
                  f"{e} with the accepted moves in full, before code's limit on moving from the baseline")
        if e in shut:
            s.say(f"{e}'s number is made by code trained on past forecasts. The forecasters explain it and change nothing in it, so don't write that "
                  "they moved it, or that a change was turned down.")
        for line in sk._basis_lines(e, b):
            s.ready(f" ({e})", line)
        if b.get("history_days") and e == next(x for x in numbered if (base.get(x) or {}).get("history_days")):
            s.say(f"If he asked how many days or nights, or how cold or warm it will be, open with {e}'s past counts and typical temperature above: "
                  "say they are past years, not a forecast, and which way this year leans. The chance of it happening once doesn't answer that.")

    _told(s, case_id, now, tz)

    s.h("Other sources")
    n_before = len(s.lines)
    used: set = set()
    for e, ej in zip(evs, q["events"]):
        for line in sk._nws_lines(official_ref, off, ej, used):
            s.ready(f" ({e})", line)
    for e in evs:
        if e in wn3:
            i, row = wn3[e]
            votes = (base.get(e) or {}).get("p_wn3_vote") is not None
            s.num(f"{wn3_ref}.events.{i}.p", "pctword",
                  f"WeatherNext 3 (Google DeepMind's AI model) on its own for {e}; it runs cold on its own; "
                  + ("one of the votes inside the team number" if votes else
                     "not in the team number: " + sk._wn3_why((base.get(e) or {}).get("gaps", [])))
                  + f"; run {sk._et_clock(row.get('init_utc'))}, arrived {sk._et_clock(row.get('arrived_utc')) or 'not logged'}")
    if sk._wn3_lines(wn3_ref, reach := sk._wn3_reach(case_id, wn3_ref), evs, base):
        s.say("The draft already says what WeatherNext gives, in code's line at the end. Say more only where it matters to the answer.")
    for i, r in reach:
        for n, d in enumerate(r["nights"][:7]):
            s.num(f"{wn3_ref}.reach.{i}.nights.{n}.p50_k", "degF", f"WeatherNext 3's {'low' if r['kind'] == 'temp_min' else 'high'} for {sk._day(d['date'])} at {r['place'].upper()}, middle of its range")
    if attribution:
        s.say(f"If any WeatherNext 3 number appears, include this line as it is: \"{attribution}\"")
    for e in evs:
        cen = (base.get(e) or {}).get("centres") or {}
        for k, name in (("noaa", "American ensemble (GEFS)"), ("ecmwf", "European ensemble (ECMWF)"),
                        ("canada", "Canadian ensemble (GEPS)")):
            if (cen.get(k) or {}).get("members"):
                s.num(f"base-{e}.centres.{k}.share", "share", f"{name}: share of members reaching {e}")
                s.num(f"base-{e}.centres.{k}.members", "count", f"{name}: members counted")
    for e in evs:
        for k, fam in ((base.get(e) or {}).get("snow_families") or {}).items():
            if fam.get("p") is not None:
                s.num(f"base-{e}.snow_families.{k}.p", "pctword",
                      f"{fam.get('label') or k}: share of members reaching {e} ("
                      + ("one of the ensembles' equal votes in the starting number" if (base.get(e) or {}).get("snow_blend")
                         else "a second opinion, not in the starting number")
                      + f"; run {sk._et_clock(fam.get('init_utc'))})")
                s.num(f"base-{e}.snow_families.{k}.n", "count", f"{fam.get('label') or k}: members counted")
        for k, fam in ((base.get(e) or {}).get("snow_beside") or {}).items():
            s.num(f"base-{e}.snow_beside.{k}.p", "pctword",
                  f"{fam['label']}: share of members reaching {e} (from Open-Meteo; "
                  + ("snow worked out from its water and temperature, all or nothing in 6-hour blocks, so shaky near "
                     "freezing; " if (base.get(e) or {}).get("kind") == "snow_total" else "")
                  + "shown to compare, never a vote and not in the starting number; "
                  f"run {sk._et_clock(fam.get('init_utc'))})")
            s.num(f"base-{e}.snow_beside.{k}.n", "count", f"{fam['label']}: members counted")
    for e in evs:
        for i, d in enumerate(((base.get(e) or {}).get("nbm_snow") or {}).get("days") or []):
            day = datetime.fromisoformat(d["date"]).strftime("%a %d %b")
            if d.get("p_1in") is not None:
                s.num(f"base-{e}.nbm_snow.days.{i}.p_1in", "share",
                      f"National Blend: chance of 1 in of snow within a 6-hour stretch on {day} ({e}; a daily "
                      "chance, not the window total, so not in the starting number)")
            if d.get("p_4in") is not None and d["p_4in"] > 0:
                s.num(f"base-{e}.nbm_snow.days.{i}.p_4in", "share",
                      f"National Blend: chance of 4 in within a 6-hour stretch on {day} ({e})")
    for line in sk._cpc_lines(official_ref, off):
        s.ready("", line[2:])
    if len(s.lines) == n_before:
        s.say("No other source was fetched for this run.")

    s.h("The team's argument")
    any_move = False
    for e in evs:
        for n, m in enumerate((asm.get(e) or {}).get("moves") or []):
            if m.get("closed"):          # not a change anybody could have made
                continue
            any_move = True
            verdict = "accepted" if m.get("accepted") else f"not accepted ({m.get('reason') or 'no reason logged'})"
            s.say(f"{sk.seat_title(m['seat'])} on {e}: {_about(m.get('mechanism_code'))}; {verdict}; "
                  f"Red Team: {m.get('red_team') or 'no verdict'}.")
            if m.get("delta_k") is not None:
                s.num(f"asm-{e}.moves.{n}.delta_k", "degFdelta", "its temperature shift")
            if m.get("shift_s") is not None:
                s.num(f"asm-{e}.moves.{n}.shift_s", "hours", "its timing shift")
            if m.get("p_alone") is not None:
                s.num(f"asm-{e}.moves.{n}.p_alone", "pctword", "the number with this move alone")
    if not any_move and numbered and all(e in shut for e in numbered):
        s.say("Nobody changes these numbers. The forecasters' reasons for them are in their memos.")
    elif not any_move:
        s.say("No seat proposed a move: the team found no physical reason to depart from the baseline.")

    _failures(s, rdir)
    wild = _wild(rdir)
    if wild:
        s.h("Outside the main story (the Wildcard)")
        import re
        num = re.compile(r"\d+(?:[.,]\d+)?")
        for c in (wild.get("s_other") or [])[:4]:
            if isinstance(c, dict):
                s.say(num.sub("[n]", " ".join(str(c[k]) for k in ("mechanism", "impact", "signpost") if c.get(k))))
            else:
                s.say(num.sub("[n]", str(c)))
        if wild.get("worst_case"):
            s.say(f"Reasonable worst case (the Wildcard's): {num.sub('[n]', str(wild['worst_case']))}")

    scout = _scout(rdir)
    if scout:
        s.h("Outside evidence (the Scout, unofficial)")
        s.say("Unofficial reports, checked by code (bb scout-ingest). To quote one, paste its placeholder: code "
              "prints the source's exact words with its link, labelled unofficial. Never retype its figures.")
        for n, it in enumerate(scout):
            s.say(f"{it['what']} ({it['where']}, {it['when']}; {it['source_host']}, grade {it['grade']}) "
                  f"cite: {{{{ref:scout-{n}|quote}}}}")

    s.h("Dissent (seats' own judgment)")
    any_gut = False
    for e in numbered:
        for seat in sk._gut_seats(rdir, e):
            any_gut |= s.num(f"jdg-{e}.{seat.replace('-', '_')}", "pctword", f"{sk.seat_title(seat)}'s own number for {e}; the same line must say \"Dissent\" or \"judgment\", "
                             "so it can't be read as the team's (the number check sends it back otherwise)")
    if not any_gut:
        s.say("None.")

    s.h("Gaps")
    if partial_gaps:
        for g in partial_gaps:
            s.say(f"Missing: {g}. Say it in plain words only where it matters to the answer.")
    else:
        s.say("None reported by code.")
    return "\n".join(s.lines).strip() + "\n"


def _failures(s: "_Sheet", rdir) -> None:
    """How the forecast could fail, with signs code can check (bb.failsigns; only with the forecasters' new jobs on)."""
    import re
    rows = (sk._load(rdir / "failures.json") or {}).get("failures") or []
    if not rows:
        return
    s.h("How this could go wrong")
    s.say("The first one is the one code's line in the draft is about.")
    plain = lambda t: re.sub(r"\b(?>\d+(?:[.,:]\d+)*)(?!\s*[ap]m\b)", "[n]", t or "").rstrip(".")  # noqa: E731
    for i, r in enumerate(rows):
        s.say(f"{sk.seat_title(r['seat'])}, on {r['event']}: {plain(r['how'])}." + (f" What to do then: {plain(r['do'])}." if r.get("do") else ""))
        if r.get("line"):
            s.num(f"fail-{i}.sign", "line", "its first sign")


def _quick_words(s: "_Sheet", case_id: str) -> None:
    """"""
    import re
    hits = sorted((bbcase.case_path(case_id) / "runs").glob("i*/quick_take.md"), key=lambda p: p.parent.name)
    text = re.sub(r"\s+", " ", hits[-1].read_text()).strip() if hits else ""
    if not text:
        return
    text = re.sub(r"\d+(?:[.,:]\d+)*", "[n]", text if len(text) <= 900 else text[:900].rsplit(" ", 1)[0] + " ...")
    s.say(f"He has already read this quick take: \"{text}\" If the team's advice is different (another day, another time, yes for no), "
          "say near the top that it changed from the quick take, and why, in a few words. If it is the same, there is nothing to say about it.")


def _told(s: "_Sheet", case_id: str, now: datetime, tz: str) -> None:
    """"""
    from bb import told
    try:
        ref = told.save(case_id, now)
    except Exception:  # noqa: BLE001 - an unreadable screen leaves the section out, never the sheet
        ref = None
    if not ref:
        return
    data = output.load(case_id, ref)["data"]
    s.h("What Owner already has for this trip")
    s.say(f"Bluebird's trip card (and the morning trip push) showed these, from code's screen of "
          f"{bbcase.when(data['screen_utc'], now)}. Give each day its number from here in the day-by-day part. "
          "Where the team's number for the same thing differs, name his earlier number and say in one plain line "
          "why it moved (newer model runs, a different window or amount, or the team's correction). These are shown "
          "as he saw them.")
    lo = "1 inch"
    if data.get("stay"):
        s.num(f"told-{ref}.stay.p_1in", "pct", f"trip card: chance of {lo} or more over the whole stay "
              "(snow adding up across the days)")
    for i, d in enumerate(data.get("days") or []):
        day = datetime.fromisoformat(d["date"]).strftime("%a %d %b")
        s.num(f"told-{ref}.days.{i}.p_1in", "pct", f"trip card: chance of {lo} or more on {day} (1 am to 1 am Eastern)")
        if (d.get("p_4in") or 0) > 0:
            s.num(f"told-{ref}.days.{i}.p_4in", "pct", f"trip card: chance of a major storm (4 in) on {day}")
    words = {"cold": "hard cold (the trip's cold line)", "snow": "snow", "wind": "strong wind", "rain": "heavy rain",
             "ice": "ice"}
    words |= {g: told.watch_line(g) for g in told.GROUP_VAR if told.watch_line(g)}
    for i, w in enumerate(data.get("watch") or []):
        day = datetime.fromisoformat(w["date"]).strftime("%a %d %b")
        s.num(f"told-{ref}.watch.{i}.p", "pct",
              f"Standing Watch card: chance of {words.get(w['group'], w['group'])} on {day}")
        if w.get("line"):
            s.num(f"told-{ref}.watch.{i}.line", "line", "what that number is the chance of, amount included: write it beside the number, he can't place it without")
    names = {"noaa": "American", "ecmwf": "European", "canada": "Canadian"}
    for i, w in enumerate(data.get("storms") or []):
        a, b = (datetime.fromisoformat(w[k]).strftime("%a %d %b") for k in ("first", "last"))
        used = [names.get(f, f) for f in w["used"]]
        s.num(f"told-{ref}.storms.{i}.p", "pct", f"heavy rain card: chance of {w['line']}, {a if a == b else f'{a} to {b}'}")
        s.num(f"told-{ref}.storms.{i}.line", "line", "what that number is the chance of")
        s.say(f"The heavy rain card's number averages the {' and '.join(used) or 'available'} models"
              f"{', a way of counting that held up on past storms' if w['tested'] else ''}; the team's can count others. When the briefing gives a "
              "chance for the same rain and it isn't the same number, name the card's beside it and say in a few words which models each one counts.")


def _wild(rdir) -> dict | None:
    """The Wildcard's S-other candidates and worst case (level 4.4b), if it filed a valid memo."""
    p = rdir / "challenge" / "wildcard.json"
    chk = rdir / "challenge" / "wildcard.check.json"
    if not p.is_file() or (chk.is_file() and not json.loads(chk.read_text()).get("ok")):
        return None
    ex = (json.loads(p.read_text()).get("seat_extra") or {})
    return ex if (ex.get("s_other") or ex.get("worst_case")) else None


def _scout(rdir) -> list[dict]:
    """The Scout's kept items (level 4.4b), digits masked: a quoted figure is the source's, not a
    number code can trace, so it never reaches the briefing as a figure."""
    import re
    p = rdir / "scout.json"
    if not p.is_file():
        return []
    num = re.compile(r"\d+(?:[.,]\d+)?")
    out = []
    for it in (json.loads(p.read_text()).get("items") or [])[:12]:
        out.append({k: num.sub("[n]", str(it.get(k, ""))) for k in ("what", "where", "when")}
                   | {"source_host": it.get("source_host", ""), "grade": it.get("grade", "")})
    return out


def write(case_id: str, run_id: str, **kw) -> Path:
    from bb.output import atomic_write
    kw = {k: v for k, v in kw.items() if k in ("wn3_ref", "partial_gaps", "official_ref", "now")}
    out = bbcase.run_dir(case_id, run_id) / "factsheet.md"
    atomic_write(out, build(case_id, run_id, **kw).encode())
    return out


if __name__ == "__main__":  # pragma: no cover - debugging aid
    import sys
    print(build(sys.argv[1], sys.argv[2], wn3_ref=sys.argv[3] if len(sys.argv) > 3 else None))
