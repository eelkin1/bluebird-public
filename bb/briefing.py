"""Publishing a desk briefing (level 3.3; Product Document sections 13, 17, 22 and 25).

Three code steps the `desk-briefing` run calls after `bb render` and `bb lint` pass:

    python -m bb.briefing card --case CASE --run RUN [--batch out/briefing_batch.json] [--partial]
        the Briefings card (`briefings/<case>/latest`, writer `desk-briefing`): question,
        status, the events with team and baseline odds (SI fractions; the page rounds and words
        them), scenario bars, and the rendered nine-part briefing. Numbers come only from the
        run's assembled.json / baseline.json; text only from the run's briefing.md.
        --show-from UTC: written now, kept off the page until then (a briefing done before 7:00).
    python -m bb.briefing alert --case CASE --run RUN [--at UTC]
        the briefing's push: its answer in one line (`push_words`; step 4 Q2), recorded as
        alerts/brief-<case>-<run>.json (status sending, today's local date) and committed to main
        before it prints `PUSH: LINE`, so the seat-policy hook will allow exactly that push.
        Quiet hours (midnight to 7 am ET) and ops/PAUSE: exit 10, NO PUSH (the card still stands).
        Record the result with `python -m bb.alert done --run RUN --alert ID --result sent|failed`.
    python -m bb.briefing fail-alert --case CASE --run RUN --reason CODE [--at UTC]
        the "briefing didn't finish" push (desk reliability addendum D3): a line from
        config/alerts.yaml `briefing_failed`: the models' answer (no answer, no push), recorded as
        alerts/brief-fail-<case>-<run>.json and committed before `PUSH: LINE`. At most one per case
        per local day and never after this run's own briefing push; quiet hours and ops/PAUSE:
        exit 10, NO PUSH.
    python -m bb.briefing ledger --case CASE --run RUN
        every issuer for every event (bb.ledger.desk_lines: baseline, team, team without novel,
        each gut call) plus the quick take's number, appended to this run's ledger file.

Exit codes: 0 done (or PUSH), 10 no push, 2 alert refused, 1 other refusal, 3 could not commit the record.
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

from bb import alert, cards, config, ledger, output, pushtable, subjects  # noqa: E402
from bb import case as bbcase  # noqa: E402
from bb import render as _render  # noqa: E402

WRITER = "desk-briefing"
STALE_H = 24


def _read(path: Path) -> dict | None:
    return json.loads(path.read_text()) if path.is_file() else None


def bottom_line(md: str) -> str:
    """The opening of a rendered briefing, at most 400 characters: since level BQ (JC-116) the text
    above the fold (`## Details`) without the title; for older nine-part briefings, part 1."""
    m = re.search(r"^#+\s*(?:1\.\s*)?\**Bottom line\**:?\s*$(.*?)(?=^#+\s)", md, re.M | re.S | re.I)
    if m:
        text = m.group(1)
    else:
        body = [ln for ln in md.split("\n## ")[0].splitlines() if not ln.startswith("# ")]
        text = "\n".join(body).strip() or md.strip().split("\n\n")[0]
    text = re.sub(r"\s+", " ", text.strip())
    if len(text) <= 400:
        return text
    return text[:399].rsplit(" ", 1)[0].rstrip(",;:") + "…"   # level R1 seg 7: never cut mid-word


def what(ev: dict) -> str:
    """The event in a few words ("3 inches or more of rain")"""
    from bb import pushwords
    return pushwords.phrase(ev)[:80]


def card(case_id: str, run_id: str, now: datetime | None = None, partial: bool = False) -> dict:
    now = now or datetime.now(timezone.utc)
    cdir, rdir = bbcase.case_path(case_id), bbcase.run_dir(case_id, run_id)
    q = json.loads((cdir / "question.json").read_text())
    md_path = rdir / "briefing.md"
    if not md_path.is_file():
        raise bbcase.CaseError("no rendered briefing.md in this run (run bb render and bb lint first)")
    md = md_path.read_text()
    asm, base = _read(rdir / "assembled.json"), _read(rdir / "baseline.json")
    partial = partial or bool((_read(rdir / "baseline_inputs.json") or {}).get("partial"))
    if base is None:
        raise bbcase.CaseError("no baseline.json in this run")
    by_base = {e["event"]: e for e in base["events"]}
    by_asm = {e["event"]: e for e in (asm or {}).get("events", [])}
    evs, blank = [], []
    for e in q["events"]:
        b, a = by_base.get(e["id"], {}), by_asm.get(e["id"], {})
        pt = a.get("p_team", b.get("p_base"))
        best = b.get("p_base") if pt is None else pt
        if best is None:
            blank.append(e["wording"].rstrip("."))
            continue
        shown = _render.display_pct(best)
        evs.append({"event": e["id"], "wording": e["wording"], "what": what(e), "p_base": b.get("p_base"),
                    "display_pct": shown, "word": _render.word(shown),
                    "basis": a.get("basis") or b.get("basis"), "p_team": pt,
                    "scenarios": [{"name": s.get("name"), "share": s.get("moved", s.get("share"))}
                                  for s in (a.get("scenarios") or []) if isinstance(s, dict)],
                    "sigma_move": a.get("sigma_move")})
    wo = not evs
    if blank:                                      # said in words, never a dash where a number should be
        md = md.rstrip() + "\n\n**No odds yet for:** " + "; ".join(blank) + ". No model or forecaster could put a number on it.\n"
    payload = {"case": case_id, "run_id": run_id, "question": q["question"], "playbook": q["playbook"],
               "tier": q["tier"], "status": "partial" if partial else "published",
               "label": (config.load("lint")["words_only"]["label"] if wo
                                                       else base.get("label")),
               "words_only": wo, "bottom_line": bottom_line(md), "events": evs,
               "briefing_md": md, **subjects.safe(q, cdir.parent.parent)}
    from bb import designer
    page = designer.index_of(case_id, run_id)     # the designed page, once every part of it is in the app
    if page:
        payload["design"] = page
    from bb import seatlive                       # level R1 segment 15: an update of an earlier briefing
    fl = seatlive.follows_of(case_id, cdir.parent.parent)
    if fl:
        payload["follows"] = {k: fl.get(k) for k in ("case", "run", "request_id", "seats", "kind", "text")}
    return cards.validate_card({
        "card_id": f"briefings/{case_id}/latest", "version": cards.CONTRACT_VERSION,
        "issued_utc": cards.utc_text(now), "stale_after_utc": cards.utc_text(now + timedelta(hours=STALE_H)),
        "desk_version": cards.desk_version(), "writer": WRITER, "model_runs": [], "payload": payload})


def simple_card(case_id: str, run_id: str, now: datetime | None = None) -> dict:
    """"""
    now = now or datetime.now(timezone.utc)
    q = _read(bbcase.case_path(case_id) / "question.json") or {}
    p = bbcase.run_dir(case_id, run_id) / "briefing.md"
    md = p.read_text() if p.is_file() else "# Your briefing\n\nThis briefing has no new answer. The quick take stands.\n"
    return cards.validate_card({
        "card_id": f"briefings/{case_id}/latest", "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(hours=STALE_H)), "desk_version": cards.desk_version(),
        "writer": WRITER, "model_runs": [],
        "payload": {"case": case_id, "run_id": run_id, "question": q.get("question") or case_id, "playbook": q.get("playbook") or "general",
                    "tier": q.get("tier") or "full", "status": "partial", "label": "uncalibrated", "words_only": True,
                    "bottom_line": bottom_line(md), "events": [], "briefing_md": md}})


def _held(c: dict, show_from: str | None) -> dict:
    """A card the page keeps off every screen until `show_from` (step 4 Q1; app/src/js/00-core.js `showing`)."""
    if show_from:
        cards.parse_utc(show_from, "show_from_utc")
        c["payload"]["show_from_utc"] = show_from
    return c


VOTE_NAMES = {"noaa": "American", "ecmwf": "European", "canada": "Canadian", "wn3": "WeatherNext"}


def early_card(case_id: str, run_id: str, show_from: str, late_after: str, now: datetime | None = None,
               partial: bool = False) -> dict | None:
    """The early edition (step 4 Q1, JC-S4-2): the models' numbers from this run's own baseline, worded by code, for
    the minutes when the forecasters are still working. None when no event has a number. The finished briefing
    replaces it (same card). Every percent is code's; no forecaster has touched one."""
    now = now or datetime.now(timezone.utc)
    cdir, rdir = bbcase.case_path(case_id), bbcase.run_dir(case_id, run_id)
    q = json.loads((cdir / "question.json").read_text())
    base = _read(rdir / "baseline.json") or {}
    by = {e["event"]: e for e in base.get("events") or []}
    evs, numbered, unnumbered = [], [], []
    for e in q["events"]:
        b = by.get(e["id"]) or {}
        pb = b.get("p_base")
        shown = None if pb is None else _render.display_pct(pb)
        word = None if shown is None else _render.word(shown)
        evs.append({"event": e["id"], "wording": e["wording"], "what": what(e), "p_base": pb, "display_pct": shown, "word": word,
                    "basis": b.get("basis"), "p_team": None, "scenarios": [], "sigma_move": None})
        (unnumbered if pb is None else numbered).append((e, b, shown, word))
    if not numbered:
        return None
    lines = []
    for i, (e, b, shown, word) in enumerate(numbered):
        text = f"**{e['wording'].rstrip('.')}: {word} ({shown}%).**"
        votes = {k: v for k, v in ((b.get("snow_blend") or {}).get("votes") or {}).items()
                 if k in VOTE_NAMES and isinstance(v, (int, float))}
        seen = [*votes.values(), *(x["p"] for x in (b.get("snow_beside") or {}).values())]
        if len(votes) > 1 and len({_render.display_pct(v) for v in seen}) > 1:
            text += " By model: " + ", ".join(f"{VOTE_NAMES[k]} {_render.pct_text(v)}" for k, v in votes.items())
            side = ((b.get("snow_beside") or {}).get("google") or {}).get("p")
            text += "." if side is None else f"; WeatherNext {_render.pct_text(side)}, not counted."
        if i == 0:
            text += _card_differs(e, shown, now)
        lines.append(text)
    if unnumbered:
        lines.append("No number yet for: " + "; ".join(e["wording"].rstrip(".") for e, *_ in unnumbered) + ".")
    if partial:
        lines.append("Some model data didn't arrive in time for this edition.")
    md = f"# {q['question']}\n\n" + "\n\n".join(lines) + "\n"
    payload = {"case": case_id, "run_id": run_id, "question": q["question"], "playbook": q["playbook"], "tier": q["tier"],
               "status": "team_meeting", "label": config.load("morningbrief")["early"]["label"], "words_only": False,
               "bottom_line": lines[0].replace("**", ""), "events": evs, "briefing_md": md,
               "fallback_source": "baseline", "late_after_utc": late_after, **subjects.safe(q, cdir.parent.parent)}
    return _held(cards.validate_card({
        "card_id": f"briefings/{case_id}/latest", "version": cards.CONTRACT_VERSION,
        "issued_utc": cards.utc_text(now), "stale_after_utc": cards.utc_text(now + timedelta(hours=STALE_H)),
        "desk_version": cards.desk_version(), "writer": WRITER, "model_runs": [], "payload": payload}), show_from)


def _card_differs(ev: dict, shown: int, now: datetime) -> str:
    """One line when the trip card shows another number for the same question, so two figures never sit on screen
    unexplained (step 3's "one number per question")."""
    from bb import answers
    try:
        a = answers.quoted(ev, now)
    except Exception:  # noqa: BLE001 - the edition stands without it
        a = None
    if not a or a["shown"] in (None, f"{shown}%"):
        return ""
    at = cards.parse_utc(a["issued_utc"], "issued_utc").astimezone(alert._tz(alert.settings()))
    return (f" Your trip card's {a['shown']} is from {at:%-I:%M %p} ET, before this fuller pull; it catches up after "
            "the finished briefing.").replace(" AM ET", " am ET").replace(" PM ET", " pm ET")


def _appstate() -> dict | None:
    """"""
    from bb import pushtaps
    return _read(config.ROOT / pushtaps.APPSTATE)


def alert_id(case_id: str, run_id: str) -> str:
    return f"brief-{case_id}-{run_id}"


def make_alert(case_id: str, run_id: str, now: datetime, root: Path, do_commit: bool = True,
               requested: bool = False, appstate: dict | None = None) -> tuple[int, str]:
    cfg = alert.settings()
    bbcase.case_path(case_id)
    aid = alert_id(case_id, run_id)
    path = alert._record_path(root, cfg, aid)
    if path.exists():
        return alert.REFUSED, f"NO PUSH: {aid} already recorded"
    ok, why = pushtable.check("briefing_ready", alert.load_history(root, cfg), now, root, cfg, key=run_id,
                              appstate=appstate, awaited=requested)
    if not ok:
        return alert.NOTHING, f"NO PUSH: {why}; the card is published"
    says = push_words(case_id, run_id, now, alert.load_history(root, cfg), root)
    line = says.pop("line", None) or cfg["briefing_ready"]["line"]
    rec = {"alert_id": aid, "kind": "briefing_ready", "case": case_id, "line": line,
           "local_date": now.astimezone(alert._tz(cfg)).date().isoformat(), "run_id": run_id, "request": run_id,
           "slot": run_id, "status": "sending", "sending_utc": cards.utc_text(now), **says}
    cards.write_json(path, rec)
    if do_commit and not alert._commit(root, path, f"Alert {aid} sending ({run_id})", cfg, run_id, run_id):
        cards.write_json(path, rec | {"status": "not_sent", "why": "record could not be pushed before sending"})
        return alert.FAILED, f"NO PUSH: could not commit {path.relative_to(root)} before sending"
    return alert.SENT, f"PUSH: {line}\nALERT: {aid}"


def fail_alert_id(case_id: str, run_id: str) -> str:
    return f"brief-fail-{case_id}-{run_id}"


def fail_line(reason: str, cfg: dict, call: str | None = None) -> tuple[str, str | None]:
    """(reason code for the record, push line). The line is the models' answer (`call`), or None when there isn't one.
    Unknown codes become `other`, so a run can never put its own words on the record."""
    bf = cfg["briefing_failed"]
    return reason if reason in bf["reasons"] else "other", bf["line"].format(call=call) if call else None


def opening(rdir: Path, sentences: int = 1) -> dict:
    """{line}: the briefing's opening for a push, its first sentence, then up to `sentences` in all if they fit; {} with no text."""
    from bb import pushwords, render
    md = rdir / "briefing.md"
    page = md.read_text().replace(render.words_only_banner(), "").lstrip() if md.is_file() else ""      # a push says the answer, not how it was made
    text = re.sub(r"[*_`#]+", "", re.sub(r"\s+", " ", bottom_line(page) if page else "")).strip()
    said = re.split(r"(?<=[.!?])\s+(?=[A-Z])", text)
    line = pushwords.fit([pushwords.first_sentence(text)], said[1:sentences]) if text else ""
    return {"line": line} if line else {}


NOW_OR_WHY = re.compile(r"\b(?:right now|currently|at the moment)\b|^\W*(?:why|what(?:'s| is) (?:causing|happening))\b", re.I)


HOW_MANY = re.compile(r"\bhow (?:many (?:days|nights|mornings|times)|often|cold|warm|hot|mild)\b|\bnumber of (?:days|nights|mornings)\b|\bshaping up\b", re.I)


def advises(rdir: Path) -> bool | str:
    """"""
    from bb import pushwords
    md = rdir / "briefing.md"
    m = re.search(r"\*\*What to do[:.]?\*\*[:.]?[ \t]*(\S.*)((?:\n+[-*] .*)*)", md.read_text()) if md.is_file() else None
    if not m:
        return False
    named = pushwords.watch_for(re.findall(r"^[-*] \*\*(.+?)\*\*", m.group(2), re.M))
    return named or not re.match(r"(?:nothing|no need)\b", m.group(1), re.I)


def wettest(ev: dict, cdir: Path, now: datetime) -> dict | None:
    """{start_utc, end_utc, light}: the hours that carry the chance of rain in what is left of the window, from the newest rain record the
    desk pulled for that point (`bb rain`, the National Blend's own 6-hour steps). None when no stretch of at most `PEAK_H` hours stands out."""
    from bb import pushwords
    pl, w = ev.get("place") or {}, ev.get("window") or {}
    if pl.get("lat") is None or not (w.get("start_utc") and w.get("end_utc")):
        return None
    t = lambda s: cards.parse_utc(s, "time")  # noqa: E731
    a, b = max(t(w["start_utc"]), now), t(w["end_utc"])
    best = None
    for f in (cdir / "data").glob("*.json"):
        r = _read(f) or {}
        d = r.get("data") or {}
        if r.get("command") != "bb rain" or len(d.get("covers") or []) != 2 or t(d["covers"][0]) > a or t(d["covers"][1]) < b:
            continue
        try:
            la, lo = (float(x) for x in str(d.get("place")).split(","))
        except ValueError:
            continue                              # a station's own record
        if max(abs(la - float(pl["lat"])), abs(lo - float(pl["lon"]))) < 0.02 and r.get("retrieved_utc", "") > (best or {}).get("retrieved_utc", ""):
            best = r
    steps = [x for x in ((best or {}).get("data") or {}).get("buckets") or [] if x.get("pop") is not None and t(x["end_utc"]) > a and t(x["start_utc"]) < b]
    top = max((x["pop"] for x in steps), default=0.0)
    wet = [i for i, x in enumerate(steps) if x["pop"] > top / 2]
    if len(steps) < 3 or pushwords.unlikely(top) or wet != list(range(wet[0], wet[-1] + 1)):
        return None
    s, e = t(steps[wet[0]]["start_utc"]), t(steps[wet[-1]]["end_utc"])
    if e - s > timedelta(hours=PEAK_H):
        return None
    most = next(top_ for top_, said in config.load("column")["why"]["intensity_mm_h"] if said == "light")
    # the wet end of the Blend's range, as an average over each step: at most the rate Bluebird calls light
    rate = [x["qpf_m"]["90"] * 1000 / ((t(x["end_utc"]) - t(x["start_utc"])).total_seconds() / 3600) for x in steps if (x.get("qpf_m") or {}).get("90") is not None]
    return {"start_utc": cards.utc_text(max(s, a)), "end_utc": cards.utc_text(e), "light": len(rate) == len(steps) and max(rate) <= most}


PEAK_H = 12          # a longer spell than this isn't an hour to name


def push_words(case_id: str, run_id: str, now: datetime, hist: list[dict], root: Path, models: bool = False) -> dict:
    """What the briefing's push says (step 4 Q2, bb.pushwords): {line, plan_id, p, lead_event, events, likely_utc, do}.
    From the team's numbers, or with `models` from the run's own baseline (the team didn't finish). A words-only
    briefing gives its opening sentence; {} when there is nothing to say, and the caller's fixed line goes out."""
    from bb import planpush, plans, pushofficial, pushwords
    try:
        cdir, rdir = bbcase.case_path(case_id), bbcase.run_dir(case_id, run_id)
        q = json.loads((cdir / "question.json").read_text())
        rows = {e["event"]: e for e in (_read(rdir / ("baseline.json" if models else "assembled.json")) or {}).get("events") or []}
        evs = [(e, (rows.get(e["id"]) or {}).get("p_base" if models else "p_team")) for e in q["events"]]
        own_odds = not models and bool(evs) and evs[0][1] is not None and (rows.get(evs[0][0]["id"]) or {}).get("basis") == "forecasters"
        his = pushwords.his_question(evs[0][0]) if own_odds else None
        if his:
            evs[0] = (his, evs[0][1])
        pid = q.get("plan_id")
        plan = plans.read_registry(root).get(pid) or {} if pid else {}
        kind = q.get("plan_type") or (plan.get("type") or "trip" if pid else None)
        # the plan's own question: 1 in of snow to the end of the plan (one day of it is another question)
        own = next((e for e, p in evs if p is not None and e.get("variable") == planpush.SNOW
                    and abs(e["threshold"]["value"] - planpush.group_line("snow")) < 1e-6 and plan.get("end")
                    and abs((cards.parse_utc(e["window"]["end_utc"], "end") - cards.parse_utc(plan["end"], "end")).total_seconds())
                    <= 3 * 3600), None)
        row = planpush.newest_row(pid, now, root) if own else None
        begins, when = planpush.starts(row), planpush.inch(row, now)
        screen = planpush.newest(now, root, carry_h=12) if pid else None
        evs = [(planpush.rain_only(e, pid, screen), p) if e is not own else (e, p) for e, p in evs]
        official = pushofficial.standing(evs, now)
        c = pushwords.call(evs, now, kind, starts_utc=begins, fallen=when,
                           before=planpush.before(hist, pid, own, now) if own else None, official=official,
                           there=bool(plan.get("start")) and cards.parse_utc(plan["start"], "start").astimezone(planpush.TZ).date() < now.astimezone(planpush.TZ).date(),
                           briefed=not models and advises(rdir), also=["That's the forecasters' own estimate."] if his else [],
                           likeliest=planpush.likeliest(evs, pid, screen),
                           wettest=next((wettest(e, cdir, now) for e, p in evs if p is not None and pushwords._any_rain(e)), None))
        if c is None:
            if models:
                return {}
            return opening(rdir)
        if not models and not pid and any((e.get("place") or {}).get("kind") == "route" for e, _ in evs):
            c = c | opening(rdir, 2)             # a yes-or-no question is answered by the briefing's first sentence, not by rain odds
        elif not models and not pid and not own_odds and HOW_MANY.search(q.get("question") or "") and (said := opening(rdir)):
            c = c | {"line": said["line"], "do": "", "said": []}
        elif not models and not pid and NOW_OR_WHY.search(q.get("question") or "") and (said := opening(rdir, 2)):
            told = advises(rdir)
            tail = told if isinstance(told, str) else pushwords.IN_BRIEFING if told else ""
            c = c | {"line": pushwords.fit([said["line"]], [tail]), "do": "", "said": []}
        elif not models and pid and not his and official == []:
            calm = pushwords.quiet(c, evs, opening(rdir).get("line"), [(x or {}).get("name") for x in (plan.get("place"), plan.get("to"), plan, *(e.get("place") for e, _ in evs))], now)
            # the trip's own snow chance is what tomorrow's push is compared with, so it is always said
            c = calm if not own or next(i for i, (e, _) in enumerate(evs) if e is own) in calm["said"] else c
        lead = own or evs[c["lead"]][0]
        return {"line": c["line"], "do": c["do"], "plan_id": pid if own else None, "p": next(p for e, p in evs if e is lead), "likely_utc": begins,
                "inch_utc": (when or {}).get("likely_utc"),
                "lead_event": planpush.event_note(lead, None), "events": [planpush.event_note(*evs[i]) for i in c["said"]]}
    except Exception as e:  # noqa: BLE001
        return {"words_error": f"{type(e).__name__}: {str(e)[:120]}"}


def make_fail_alert(case_id: str, run_id: str, reason: str, now: datetime, root: Path,
                    do_commit: bool = True, ration: bool = True, appstate: dict | None = None) -> tuple[int, str]:
    """The models' answer as a push when the forecasters couldn't meet. Never a bare "it failed": a briefing that arrived,
    or has no answer yet, sends nothing here (the hourly run runs it again or answers it)."""
    from bb import carryon
    cfg = alert.settings()
    case_dir = bbcase.case_path(case_id)
    if carryon._read(case_dir / "phase.json").get("phase") == "published":
        return alert.NOTHING, f"NO PUSH: the briefing for {case_id} is out"
    ok, why = pushtable.check("briefing_failed", [], now, root, cfg, key=case_id, appstate=appstate)   # its cap is below
    if not ok:
        return alert.NOTHING, f"NO PUSH: {why}"
    today = now.astimezone(alert._tz(cfg)).date().isoformat()
    if _read(alert._record_path(root, cfg, alert_id(case_id, run_id))) is not None:
        return alert.NOTHING, "NO PUSH: this run already sent its briefing push"
    if ration:
        for f in sorted((root / cfg["state_dir"]).glob(f"brief-fail-{case_id}-*.json")):
            r = _read(f) or {}
            if r.get("local_date") == today and r.get("case") == case_id:
                return alert.NOTHING, f"NO PUSH: a failure push for {case_id} was already sent today"
    aid = fail_alert_id(case_id, run_id)
    path = alert._record_path(root, cfg, aid)
    if path.exists():
        return alert.NOTHING, f"NO PUSH: {aid} already recorded"
    says = push_words(case_id, run_id, now, alert.load_history(root, cfg), root, models=True)
    code, line = fail_line(reason, cfg, says.pop("line", None))
    if line is None and not carryon.question(case_id).get("events"):
        line = cfg["briefing_failed"]["ask_again"]
    if line is None:
        return alert.NOTHING, "NO PUSH: no answer to send yet; the hourly run runs this briefing again or answers it"
    rec = {"alert_id": aid, "kind": "briefing_failed", "case": case_id, "reason": code, "line": line,
           "local_date": today, "run_id": run_id, "slot": run_id, "status": "sending",
           "sending_utc": cards.utc_text(now), **says}
    cards.write_json(path, rec)
    if do_commit and not alert._commit(root, path, f"Alert {aid} sending ({run_id})", cfg, run_id, run_id):
        cards.write_json(path, rec | {"status": "not_sent", "why": "record could not be pushed before sending"})
        return alert.FAILED, f"NO PUSH: could not commit {path.relative_to(root)} before sending"
    return alert.SENT, f"PUSH: {line}\nALERT: {aid}"


def ledger_lines(case_id: str, run_id: str, now: datetime) -> list[dict]:
    rdir = bbcase.run_dir(case_id, run_id)
    base = _read(rdir / "baseline.json")
    if base is None:
        raise bbcase.CaseError("no baseline.json in this run")
    asm = _read(rdir / "assembled.json") or {"case": case_id, "label": base.get("label"), "events": []}
    staff = _read(rdir / "staff.json")
    memos = {}
    for r in (2, 1):
        for f in sorted((rdir / "memos" / f"r{r}").glob("*.json")) if (rdir / "memos" / f"r{r}").is_dir() else []:
            memos.setdefault(f.stem, json.loads(f.read_text()))
    made = cards.utc_text(now)
    lines = ledger.desk_lines(asm, base, staff, memos, made)
    lines += quick_lines(case_id, made)
    return lines


def quick_lines(case_id: str, made: str) -> list[dict]:
    """The quick take's numbers (the newest `bb pull --quick` record), as issuer `quick_take`."""
    data_dir = bbcase.case_path(case_id) / "data"
    recs = []
    for f in sorted(data_dir.glob("*.json")) if data_dir.is_dir() else []:
        r = json.loads(f.read_text())
        if r.get("command") == "bb pull --quick":
            recs.append(r)
    if not recs:
        return []
    rec = max(recs, key=lambda r: r.get("retrieved_utc", ""))
    out = []
    for e in rec["data"]["events"]:
        line = {"kind": "prediction", "issuer": "quick_take", "event": f"{case_id}:{e['event']}",
                "made_utc": rec["data"].get("pulled_utc", made), "label": e.get("label"), "basis": e.get("basis")}
        if e.get("p") is None:
            out.append(line | {"status": "gap"})
        else:
            out.append(line | {"status": "ok", "p_raw": round(e["p"], 4), "p_displayed": _render.display_pct(e["p"])})
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.briefing")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("card", "alert", "fail-alert", "ledger"):
        s = sub.add_parser(name)
        s.add_argument("--case", required=True)
        s.add_argument("--run", required=True)
        if name == "card":
            s.add_argument("--batch", default="out/briefing_batch.json")
            s.add_argument("--partial", action="store_true")
            s.add_argument("--show-from", default=None, help="UTC: the page keeps the card off screen until then")
        if name == "fail-alert":
            s.add_argument("--reason", required=True)
        if name in ("alert", "fail-alert"):
            s.add_argument("--at", default=None)
            s.add_argument("--no-commit", action="store_true")
        if name == "alert":
            s.add_argument("--requested", action="store_true", help="Owner asked for it: quiet hours don't apply")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "card":
            if not re.fullmatch(r"out/[a-z0-9_.-]+\.json", a.batch):
                raise ValueError("--batch must be out/<name>.json")
            c = _held(card(a.case, a.run, partial=a.partial), a.show_from)
            cards.add_to_batch(config.ROOT / a.batch, c)
            room = None
            try:                              # level R1 segment 12: the desk room rides along; never blocks the card
                from bb import deskroom
                if deskroom.RUN_DESK.match(a.run):
                    dc = _held(deskroom.card(a.case, a.run, datetime.now(timezone.utc), writer=WRITER), a.show_from)
                    cards.add_to_batch(config.ROOT / a.batch, dc)
                    room = dc["card_id"]
            except Exception:  # noqa: BLE001
                room = None
            print(json.dumps({"ok": True, "card_id": c["card_id"], "batch": a.batch,
                              "status": c["payload"]["status"], "desk_room": room}))
            return 0
        if a.cmd == "alert":
            now = cards.parse_utc(a.at, "--at") if a.at else datetime.now(timezone.utc)
            code, msg = make_alert(a.case, a.run, now, config.ROOT, not a.no_commit, a.requested,
                                   _appstate())
            print(msg)
            return code
        if a.cmd == "fail-alert":
            now = cards.parse_utc(a.at, "--at") if a.at else datetime.now(timezone.utc)
            code, msg = make_fail_alert(a.case, a.run, a.reason, now, config.ROOT, not a.no_commit,
                                        appstate=_appstate())
            print(msg)
            return code
        now = datetime.now(timezone.utc)
        lines = ledger_lines(a.case, a.run, now)
        p = ledger.append(lines, a.run, now, root=config.ROOT / "ledger")
        from bb import seatmeter      # P2: the exact model, instructions and cost behind each forecaster; never fails the step
        seatmeter.main(["--case", a.case, "--run", a.run])
        print(json.dumps({"ok": True, "lines": len(lines), "path": str(p.relative_to(config.ROOT))}))
        return 0
    except (bbcase.CaseError, output.OutputError, cards.Invalid, ledger.Invalid, OSError, ValueError, KeyError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
