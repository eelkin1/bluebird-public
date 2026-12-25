"""Code makes every number. The brief gives the seat numbered figures (F1, F2 ...: weather now, briefing odds,
desk health), each already worded with its units; the seat writes words with no digits and attaches figures by
id, and code puts the figure text beside the words. A reply code can't accept gets one resume; after that, or
whenever the seat can't run, code writes the top itself from the health pill and the digest. Card
`now/dashboard/top`.

    python -m bb.dashboard brief --run RUN [--batch out/sweep_batch.json] [--now UTC]
    python -m bb.dashboard check --run RUN --agent AGENT_ID      (prints what code would publish)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config  # noqa: E402

SEAT = "dashboard-editor"
BRIEF_DIR = "ops/runs/dashboard/briefs"
FIG_RE = re.compile(r"^F\d{1,2}$")
EMPH_RE = re.compile(r"\*([^*]+)\*")
RESUME = ("Code couldn't publish your top: {problems}. Fix only that and hand back the whole JSON object again, "
          "words with no digits, figures by id.")


def settings() -> dict:
    return config.load("dashboard")


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def due(now: datetime, root: Path | None = None) -> bool:
    """"""
    from bb import whereabouts
    c = settings()
    if not c.get("enabled"):
        return False
    local = now.astimezone(ZoneInfo(whereabouts.tz(now, root=root))).time()
    a, b = (time(*map(int, x.split(":"))) for x in c["hours"])
    return a <= local <= b


# ---------------------------------------------------------------- what the seat reads

def _f(c: float | None) -> str | None:
    return None if c is None else f"{round(c * 9 / 5 + 32)}°F"


def _mph(ms: float | None) -> str | None:
    return None if ms is None else f"{round(ms * 2.23694)} mph"


def _batch_payloads(batch: Path | None) -> dict[str, dict]:
    try:
        b = json.loads(Path(batch).read_text()) if batch else {}
    except (OSError, ValueError):
        b = {}
    return {w["data"]["card_id"]: w["data"]["payload"] for w in b.get("writes") or [] if isinstance(w, dict)}


def gather(now: datetime, root: Path | None = None, batch: Path | None = None) -> dict:
    """Everything the brief says, with numbered figures code worded."""
    from bb import plans, render, sweep, whereabouts
    root = root or config.ROOT
    c = settings()
    pay = _batch_payloads(batch)
    figs: list[dict] = []

    def fig(text: str, source: str) -> str:
        fid = f"F{len(figs) + 1}"
        figs.append({"id": fid, "text": text, "source": source})
        return fid

    here = pay.get("now/where/here") or whereabouts.here(now, root=root)
    tz = ZoneInfo(here["tz"])
    wx = pay.get("now/weather/here") or {}
    weather = []
    o, m = wx.get("obs") or {}, wx.get("model") or {}
    if o.get("temp_c") is not None:
        t = datetime.strptime(o["obs_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(tz)
        when = f"{(t.hour % 12) or 12}:{t.minute:02d} {'am' if t.hour < 12 else 'pm'}"
        parts = [_f(o["temp_c"]), f"wind {_mph(o['wind_ms'])}" if o.get("wind_ms") is not None else None,
                 f"gusts {_mph(o['gust_ms'])}" if o.get("gust_ms") else None]
        weather.append(fig(f"{', '.join(p for p in parts if p)}, observed {when}", "METAR"))
    hours, src = m.get("hours") or [], m.get("source") or "Open-Meteo"
    if hours:
        temps = [h["temp_c"] for h in hours if h.get("temp_c") is not None]
        wet = max((h.get("precip_prob") or 0) for h in hours)
        snow = sum((h.get("snow_cm") or 0) for h in hours)
        gust = max((h.get("gust_ms") or 0) for h in hours)
        if temps:
            weather.append(fig(f"next {len(hours)} h: {_f(min(temps))} to {_f(max(temps))}", src))
        weather.append(fig(f"next {len(hours)} h: rain or snow chance up to {wet}%", src))
        if snow >= 0.5:
            weather.append(fig(f"next {len(hours)} h: about {snow / 2.54:.1f} in of snow", src))
        if gust:
            weather.append(fig(f"next {len(hours)} h: gusts up to {_mph(gust)}", src))
    briefs = []
    since = now - timedelta(hours=int(c["briefing_hours"]))
    for cs in sweep.cases(root):
        upd = sweep._parse(cs["updated_utc"]) or now
        if upd < since or not sweep.delivered(cs):
            continue
        line = {"case": cs["case"], "question": cs["question"][:200], "figures": [],
                "status": "code's answer (team didn't finish)" if cs["fallback"] and cs["phase"] != "published" else "briefing"}
        for run in sorted((root / "cases" / cs["case"] / "runs").glob("d*/assembled.json"), reverse=True)[:1]:
            q = json.loads((root / "cases" / cs["case"] / "question.json").read_text())
            words = {e["id"]: e.get("wording") for e in q.get("events") or []}
            for e in (json.loads(run.read_text()).get("events") or [])[:3]:
                if e.get("p_team") is not None:
                    pct = render.display_pct(e["p_team"])
                    line["figures"].append(fig(f"{words.get(e['event'], e['event'])}: {pct}% ({render.word(pct)})",
                                               "the desk"))
        line["said"] = first_screen(root / "cases" / cs["case"])
        briefs.append(line)
    soon = [p for p in plans.upcoming(now, root)
            if sweep._parse(p["start"]) and sweep._parse(p["start"]) <= now + timedelta(days=int(c["plan_days"]))]
    plan_lines = [plans.describe(p, p.get("tz") or here["tz"]) for p in soon[:5]]
    plan_wx, stay = [], {}
    try:
        from bb import wants
        for pc in wants.plan_cards(now, root):
            pp = pc["payload"]
            if pp.get("ended") or not pp.get("status_line"):
                continue
            if sweep._parse(pp.get("start") or "") and sweep._parse(pp["start"]) > now + timedelta(days=int(c["plan_days"])):
                continue
            from bb import units
            an = pp.get("answer") or {}
            one = (f" Chance of {units.render(an['line_m'], 'length', 0)} or more over the whole stay: {an['shown']}."
                   if an.get("shown") and an.get("line_m") else "")      # step 3 3.1: the trip's one answer
            stay[pp.get("plan_id")] = f"{pp['status_line']}.{one}".replace("..", ".")
            here_too = " This counts the plan's own days only. He lives here, so the days after matter too." if pp.get("at_home") and not (
                (end := sweep._parse(pp.get("end") or "")) and whereabouts.at(end + timedelta(hours=1), root=root)["source"] == "trip") else ""
            plan_wx.append(fig(f"{pp['title']}: {pp['status_line']}{one}{here_too}", "Bluebird's plan watch"))
    except Exception:  # noqa: BLE001 - a plan card that can't be built never stops the Dashboard
        pass
    watch = []
    try:
        from bb import nowrefresh, watchcards
        rec = nowrefresh.last_refresh(root)
        for wc in (rec or {}).get("cards") or []:
            title, why = watchcards.case_text(wc, rec, now.astimezone(tz).date())
            watch.append(fig(f"{title}. {why}", "Standing Watch"))
    except Exception:  # noqa: BLE001
        pass
    pages = _plan_pages(pay, now, root)
    for pid, pg in pages.items():
        pg["odds"] = (stay.get(pid) or "")
    for pid, pg in pages.items():
        for f in pg["figs"]:
            f["id"] = fig(f["text"], "the Weather Service")
            figs[-1].update(plan=pid, key=f["key"], days=f["days"])
    health = pay.get("ops/health/now") or sweep.health(now, root)
    return {"here": here, "figures": figs, "weather": weather, "briefings": briefs, "plans": plan_lines,
            "plan_weather": plan_wx, "watch": watch, "pages": pages, "health": health, "local": now.astimezone(tz)}


def _plan_pages(pay: dict[str, dict], now: datetime, root: Path) -> dict[str, dict]:
    """{plan id: {title, page, figs}} for the plans whose own page (bb.planpage) wants a judgement: the soonest first."""
    from bb import planpage, plans, sweep
    reg, out = plans.read_registry(root), []
    for cid, page in pay.items():
        pid = cid.split("/")[1]
        if cid != f"trips/{pid}/page" or pid not in reg or not any(s["days"] or s["alerts"] for s in page["spots"]):
            continue
        if any({"alerts", "forecast"} & set(s["missing"]) for s in page["spots"]):      # half a forecast: code's words are enough
            continue
        out.append((sweep._parse(reg[pid]["start"]), pid, page))
    n = int(planpage.settings()["judged_plans"])
    return {pid: {"title": plans.describe(reg[pid], reg[pid].get("tz") or "America/New_York"), "page": page,
                  "want": reg[pid].get("want"), "figs": planpage.figures(page)} for _, pid, page in sorted(out, key=lambda x: x[:2])[:n]}


LAST = "ops/runs/dashboard/last.json"


def _part_of_day(local) -> str | None:
    """"""
    if not hasattr(local, "hour"):
        return None
    h = local.hour
    return "morning" if 5 <= h < 12 else "afternoon" if h < 17 and h >= 12 else "evening" if 17 <= h < 22 else "night"


def inputs_key(g: dict) -> str:
    """What the Editor reads, without the clock"""
    import hashlib
    here = {k: v for k, v in (g.get("here") or {}).items() if k not in ("local_time", "sun")}
    here["stays"] = [s["place"] if not n else (s["from_utc"], s["place"]) for n, s in enumerate(here.get("stays") or [])]
    health = g.get("health") or {}
    from bb import planpage
    keep = {"here": here, "figures": [f for f in g.get("figures") or [] if not f.get("plan")],
            "pages": {pid: planpage.basis(p["page"]) for pid, p in (g.get("pages") or {}).items()}, "weather": g.get("weather"), "briefings": g.get("briefings"),
            "plans": g.get("plans"), "plan_weather": g.get("plan_weather"), "watch": g.get("watch"),
            # pass/fail only: the item texts carry clock times that change every hour
            "health": sorted((i.get("key"), bool(i.get("ok"))) for i in health.get("items") or []),
            "part": _part_of_day(g.get("local"))}
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()[:16]


def held_top(now: datetime, root: Path | None = None, batch: Path | None = None) -> dict | None:
    """The Editor's last top when nothing it reads changed and it is under `hold_h` old; else None (spawn)."""
    root = root or config.ROOT
    try:
        last = json.loads((root / LAST).read_text())
        at = datetime.strptime(last["at_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if (now - at).total_seconds() > float(settings().get("hold_h", 0)) * 3600:
        return None
    if last.get("key") != inputs_key(gather(now, root, batch)) or not isinstance(last.get("top"), dict):
        return None
    return dict(last["top"], held_from=last["at_utc"])


def keep_top(top: dict, now: datetime, root: Path | None = None, batch: Path | None = None) -> None:
    """Remember the Editor's top and what it read (only the Editor's own words are held)."""
    root = root or config.ROOT
    p = root / LAST
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"at_utc": _utc(now), "key": inputs_key(gather(now, root, batch)),
                             "top": {k: v for k, v in top.items() if k != "held_from"}}, indent=1, sort_keys=True) + "\n")


def _days_ahead(here: dict, local: datetime, n: int) -> list[str]:
    """The town each coming day belongs to, so no day's weather is told for the wrong place."""
    from bb import whereabouts
    got = here.get("stays") or []
    if len({s["place"] for s in got}) < 2:
        return []
    runs: list[list] = []
    for d in (local.date() + timedelta(days=k) for k in range(n)):
        town = whereabouts.town_on(d.isoformat(), got)["place"]
        if runs and runs[-1][0] == town:
            runs[-1][2] = d
        else:
            runs.append([town, d, d])
    return ["Which town each day belongs to: " + "; ".join(f"{a:%A}" + (f" to {b:%A}" if a != b else "") + f" in {t}" for t, a, b in runs)
            + ". Speak of a day's weather only for that day's town.", ""]


def write_brief(run: str, now: datetime, root: Path | None = None, batch: Path | None = None) -> Path:
    from bb import pack
    root = root or config.ROOT
    c = settings()
    g = gather(now, root, batch)
    figs = {f["id"]: f for f in g["figures"]}
    lines = [f"# Dashboard brief {run}", "",
             f"It is {g['local']:%A %-d %B, %-I:%M %p} where Owner is: {g['here']['place']}"
             + (f" ({g['here']['line']})" if g['here'].get('line') else "") + ".", "",
             *_days_ahead(g["here"], g["local"], int(c["plan_days"])),
             "## Who reads this", "", pack.seat_card(now, root), "",
             "## Figures (attach by id; never type a digit)", ""]
    lines += [f"- {f['id']}: {f['text']} [{f['source']}]" for f in g["figures"]] or ["- none this hour"]
    if not g["weather"]:
        lines.append("- (no weather observation or model answered this hour)")
    lines += ["", "## Briefings in the last two days", ""]
    for b in g["briefings"]:
        lines.append(f"- [{b['case']}] {b['question']} ({b['status']})"
                     + "".join(f"; {figs[i]['text']} ({i})" for i in b["figures"]))
        if b.get("said"):
            n = int((c.get("said") or {}).get("briefing_chars", 1200))
            lines.append(f"  - It told him: {b['said'][:n]}" + ("…" if len(b["said"]) > n else ""))
    if not g["briefings"]:
        lines.append("- none")
    lines += ["", "## His plans in the next ten days", ""] + ([f"- {p}" for p in g["plans"]] or ["- none"])
    lines += ["", "## Weather on his plans", ""] + ([f"- {figs[i]['text']} ({i})" for i in g["plan_weather"]]
                                                    or ["- none"])
    lines += ["", "## What the Standing Watch has open", ""] + ([f"- {figs[i]['text']} ({i})" for i in g["watch"]]
                                                              or ["- nothing open"])
    if g["pages"]:
        lines += ["", "## Each plan's own page", "",
                  "Owner opens a plan to read about its weather, whether or not he asked anything. For each plan below, judge the "
                  "weather over the plan as a whole: what stands out, when it turns, what matters most. The page shows every number "
                  "and warning right under your words, so don't list them; say what they add up to. No advice."]
    for pid, pg in g["pages"].items():
        lines += ["", f"### {pid}: {pg['title']}", ""] + [f"- {f['id']}: {f['text']}" for f in pg["figs"]]
        w = pg.get("want") or {}
        if w.get("what"):
            lines.append(f"- He {'wants' if w.get('prefer') == 'yes' else 'is worried about'} {w['what']}. Say what the forecast means for that.")
        if pg.get("odds"):
            lines.append(f"- Bluebird's own odds, shown lower on the page: {pg['odds']}")
        lines += [f"- The forecast says: {t}" for t in _plan_texts(pg["page"])]
    lines += ["", "## Your job", "",
              "Give Owner your judgement about the weather: what it means for him today and for his next plans. "
              "Name places (East Sampleton, Hometown), never \"where you're headed\". "
              "Write about the towns he is in and has plans in; an airport or a nearby city only when a plan is there. Desk logistics (runs, briefings "
              "delivered, health) are not yours to report: the page shows them on its own. "
              "Say when something happens, or what he should do, only in words a figure or a briefing above "
              "already says; never a time or an action of your own (code refuses those)."]
    lines += ["", "## Hand back", "",
              f"One JSON object: headline (at most {c['headline_max']} characters; mark one or two key words "
              f"*like this*), tone ({' | '.join(c['tones'])}), highlights (at most {c['highlights_max']}, each "
              f"{{text at most {c['highlight_max']} characters, figures [ids], link {{tab: "
              f"{' | '.join(c['links'])}, id}} or null}}), foot (at most {c['foot_max']} characters, or null). "
              "No digits anywhere in your words."]
    if g["pages"]:
        pc = _page_cfg()
        lines += ["", f"The same object also carries `plans`: one entry per plan above, {{id, headline (at most {pc['headline_max']} "
                  f"characters), tone ({' | '.join(pc['tones'])}), points (one to {pc['points_max']}, each {{text at most "
                  f"{pc['point_max']} characters, figures [that plan's ids]}})}}. No digits or amounts in the words. "
                  "Name a day only with a figure for that day attached (the headline's days must be on one of its points), and don't "
                  "tell him what to do. Every plan above needs an entry."]
    p = root / BRIEF_DIR / f"{run}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n")
    (p.with_suffix(".json")).write_text(json.dumps({
        "figures": g["figures"], "said": [b.get("said") or "" for b in g["briefings"]],
        "plans": {pid: _plan_facts(pg["page"], pg.get("odds") or "", now) for pid, pg in g["pages"].items()}}, indent=1) + "\n")
    return p


def _page_cfg() -> dict:
    from bb import planpage
    return planpage.settings()


def _plan_texts(page: dict) -> list[str]:
    """The Weather Service's own sentences on a plan's days and its office's notes: what the words may draw on."""
    out = []
    for s in page["spots"]:
        for d in s["days"]:
            day = f"{datetime.strptime(d['date'], '%Y-%m-%d'):%A}"
            out += [f"{day}{' night' if k == 'night' else ''}: {d[k]['text']}" for k in ("day", "night") if d[k] and d[k]["text"]]
        out += [f"Forecast office: {n}" for n in s["notes"]]
        if s.get("through"):
            out.append(f"Nothing after {datetime.strptime(s['through'], '%Y-%m-%d'):%A}: the rest of the plan is too far off for a daily forecast, "
                       "so don't speak for it.")
    return out


def _plan_facts(page: dict, odds: str, now: datetime) -> dict:
    """What `check_plans` holds a plan's words to: the forecast's own sentences, code's tone, whether a warning is on, and
    which weekday "today", "tonight" and "tomorrow" are, when the forecast covers them."""
    from bb import planpage
    here = now.astimezone(ZoneInfo(page["spots"][0]["tz"])).date()
    have = {d["date"] for s in page["spots"] for d in s["days"]}
    rel = {w: f"{here + timedelta(days=n):%A}".lower() for w, n in (("today", 0), ("tonight", 0), ("tomorrow", 1)) if (here + timedelta(days=n)).isoformat() in have}
    return {"texts": _plan_texts(page) + ([odds] if odds else []), "tone": planpage.code_judgement(page)["tone"],
            "alerts": any(s["alerts"] for s in page["spots"]), "relative": rel}


def first_screen(case_dir: Path) -> str:
    """The newest briefing's text above the fold (`## Details`), without the title"""
    runs = sorted(case_dir.glob("runs/d*/briefing.md"), key=lambda p: p.parent.name[1:], reverse=True)
    if not runs:
        return ""
    md = runs[0].read_text().split("\n## ")[0]
    return " ".join(ln for ln in md.splitlines() if not ln.startswith("# ")).strip()


# ---------------------------------------------------------------- what code accepts

DAYS = {"mon": "monday", "tue": "tuesday", "tues": "tuesday", "wed": "wednesday", "thu": "thursday",
        "thur": "thursday", "thurs": "thursday", "fri": "friday", "sat": "saturday", "sun": "sunday"}
# Full day names in any case; abbreviations only capitalised ("Sun", never "the sun").
_DAY = (r"(?:(?i:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
        r"|(?:Mon|Tue|Tues|Wed|Thu|Thur|Thurs|Fri|Sat|Sun)\b)")
_PART = r"(?i:morning|afternoon|evening|night|overnight|midday|noon|midnight|daybreak|dawn|lunchtime)"
TIME_RE = re.compile(rf"\b(?:(?:{_DAY}|(?i:today|tomorrow|tonight))(?:\s+{_PART})?|(?i:this)\s+{_PART}|(?i:tonight)|{_PART})\b")
_MON = r"(?i:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*"
WINDOW_RE = re.compile(rf"\b{_DAY}\s+\d{{1,2}}\s+{_MON}\b.*?\bto\s+{_DAY}\s+\d{{1,2}}\s+{_MON}\b(?:\s+ET)?")


def times_in(text: str) -> set[str]:
    """Time expressions, normalised: "Sat evening" and "Saturday evening" are the same; dates are dropped."""
    text = re.sub(rf"({_DAY})\s+\d{{1,2}}\s+{_MON}\b", r"\1", text)
    out = set()
    for m in TIME_RE.finditer(text):
        w = m.group(0).lower().split()
        w[0] = DAYS.get(w[0], w[0])
        out.add(" ".join(w))
    return out


def unsaid(words: str, figures: list[dict], said: list[str]) -> list[str]:
    """Step 1 F2 1.11"""
    cfg = settings().get("said") or {}
    corpus = " ".join([WINDOW_RE.sub(" ", f["text"]) for f in figures if not f.get("plan")] + [WINDOW_RE.sub(" ", s) for s in said])
    have = times_in(corpus)
    have |= {t.split()[-1] for t in have}             # "Sunday evening" in the briefing covers "evening" alone
    out = [f"a time (\"{t}\")" for t in sorted(times_in(words)) if t not in have]
    low_c, low_w = corpus.lower(), words.lower()
    for a in cfg.get("advice") or []:
        if re.search(rf"\b{re.escape(a)}\b", low_w) and not re.search(rf"\b{re.escape(a)}\b", low_c):
            out.append(f"advice (\"{a}\")")
    return out

def check(reply: dict | None, figures: list[dict], said: list[str] | None = None) -> tuple[dict | None, list[str]]:
    """(the top code will publish, problems). Words carry no digits; figures are known ids; sizes hold; with
    `said` (the newest briefings' first screens), no time or advice that the figures and briefings don't contain."""
    c = settings()
    if not isinstance(reply, dict):
        return None, ["no JSON object came back"]
    known = {f["id"]: f for f in figures}
    probs = []

    def words(x, cap, name, required=True):
        if x is None and not required:
            return None
        if not isinstance(x, str) or not x.strip():
            probs.append(f"{name} is missing")
            return None
        x = " ".join(x.split())
        if any(ch.isdigit() for ch in x):
            probs.append(f"{name} has a digit (attach a figure instead)")
        if len(EMPH_RE.sub(r"\1", x)) > cap:
            probs.append(f"{name} is longer than {cap} characters")
        if said is not None:
            for u in unsaid(EMPH_RE.sub(r"\1", x), figures, said):
                probs.append(f"{name} states {u} that neither the figures nor the newest briefing say; "
                             "use the briefing's own words or leave it out")
        return x
    head = words(reply.get("headline"), c["headline_max"], "headline")
    tone = reply.get("tone")
    if tone not in c["tones"]:
        probs.append(f"tone must be one of {', '.join(c['tones'])}")
    hl = []
    raw = reply.get("highlights") or []
    if not isinstance(raw, list) or len(raw) > int(c["highlights_max"]):
        probs.append(f"highlights must be a list of at most {c['highlights_max']}")
        raw = raw[: int(c["highlights_max"])] if isinstance(raw, list) else []
    for i, h in enumerate(raw, 1):
        if not isinstance(h, dict):
            probs.append(f"highlight {i} is not an object")
            continue
        t = words(h.get("text"), c["highlight_max"], f"highlight {i}")
        ids = h.get("figures") or []
        bad = [x for x in ids if not isinstance(x, str) or x not in known]
        if bad:
            probs.append(f"highlight {i} names unknown figures {bad}")
        link = h.get("link")
        if link is not None and (not isinstance(link, dict) or link.get("tab") not in c["links"]):
            probs.append(f"highlight {i} link tab must be one of {', '.join(c['links'])}")
            link = None
        hl.append({"text": t, "figures": [{"id": x, "text": known[x]["text"]} for x in ids if x in known],
                   "link": link and {"tab": link["tab"], "id": str(link.get("id") or "")[:64] or None}})
    foot = words(reply.get("foot"), c["foot_max"], "foot", required=False)
    if probs:
        return None, probs
    return {"headline": EMPH_RE.sub(r"\1", head), "headline_spans": spans(head), "tone": tone,
            "highlights": hl, "foot": foot, "by": "editor"}, []


_COUNT = (r"(?:a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|"
          r"hundred|half|quarter|third|dozen|several|few|couple)")
AMOUNT_RE = re.compile(rf"\b{_COUNT}(?:[\s-]+(?:to|or|and|of|a|an|{_COUNT}))*[\s-]+(?:inch|inches|foot|feet|percent|per cent|degrees?|miles?)\b", re.I)
DENIES_RE = re.compile(r"\b(?:no|without|not any|zero|free of)\b[^.;,]*\b(?:warnings?|watch(?:es)?|advisor(?:y|ies)|alerts?)\b"
                       r"|\b(?:nothing|no reason|no need)\b[^.;,]*\b(?:worry|worries|concern|rough|bad)\b|\ball clear\b|\bno rough\b", re.I)
_PART_HOURS = {"morning": range(5, 12), "midday": range(11, 14), "noon": range(11, 14), "lunchtime": range(11, 14), "afternoon": range(12, 18),
               "evening": range(17, 22), "night": (*range(19, 24), *range(0, 5)), "overnight": (*range(21, 24), *range(0, 6)), "midnight": (23, 0, 1),
               "dawn": range(4, 8), "daybreak": range(4, 8)}


def _hours_in(text: str) -> set[int]:
    """The clock hours a forecast names ("between 1am and 5am" is 1 to 5), and those of the parts of the day it names."""
    out, at = set(), [((int(m[1]) % 12) + (12 if m[2].lower() == "pm" else 0), m.start(), m.end()) for m in re.finditer(r"\b(\d{1,2})(?::\d\d)?\s?(am|pm)\b", text, re.I)]
    out |= {h for h, _, _ in at}
    for (a, _, e), (b, s, _) in zip(at, at[1:]):
        if text[e:s].strip().lower() in ("and", "to", "until", "through"):
            out |= {(a + n) % 24 for n in range((b - a) % 24 + 1)}
    for w, hours in _PART_HOURS.items():
        if re.search(rf"\b{w}\b", text, re.I):
            out |= set(hours)
    return out


def check_plans(reply: dict | None, brief: dict) -> tuple[dict[str, dict], list[str]]:
    """({plan id: judgement} for each plan the reply words well, problems). One bad plan never costs another, or the top; a
    bad point costs only itself. Words may name a day when a figure for that day is attached, and a part of the day the
    forecast's hours cover. They may not deny a warning that is on, or be calmer than code's own reading of the forecast."""
    c, out, probs = _page_cfg(), {}, []
    plans = brief.get("plans") or {}
    raw = reply.get("plans") if isinstance(reply, dict) else None
    raw = raw if isinstance(raw, list) else []
    advice = [a for a in (settings().get("said") or {}).get("advice") or [] if a not in c["nouns_ok"]]
    for x in raw:
        pid = x.get("id") if isinstance(x, dict) else None
        if not isinstance(pid, str) or pid not in plans:
            probs.append(f"unknown plan {pid!r}")
            continue
        b, mine = plans[pid], {f["id"]: f for f in brief["figures"] if f.get("plan") == pid}
        corpus = " ".join([f["text"] for f in mine.values()] + b["texts"])
        hours, low_c = _hours_in(corpus), corpus.lower()

        def bad(t, cap, days):
            t = EMPH_RE.sub(r"\1", " ".join(t.split())) if isinstance(t, str) else ""
            why = []
            if not t or len(t) > cap:
                why.append("is empty or too long")
            if any(ch.isdigit() for ch in t) or AMOUNT_RE.search(t):
                why.append("states an amount (attach a figure instead)")
            if b["alerts"] and DENIES_RE.search(t):  # noqa: B023
                why.append("denies a warning that is on")
            why += [f'gives advice ("{a}")' for a in advice if re.search(rf"\b{re.escape(a)}\b", t.lower()) and not re.search(rf"\b{re.escape(a)}\b", low_c)]  # noqa: B023
            if (m := re.search(c["advice_re"], t, re.I)):
                why.append(f'gives advice ("{m[0]}")')
            for w in sorted(times_in(t)):
                day, part = w.split()[0], w.split()[-1]
                day = b["relative"].get(day, day)  # noqa: B023
                if day in DAYS.values():
                    if day not in days:
                        why.append(f"names {w} with no figure for that day attached")
                elif day in ("today", "tonight", "tomorrow", "this"):
                    why.append(f'says "{w}", which this plan or its forecast doesn\'t cover')
                if part in _PART_HOURS and not hours & set(_PART_HOURS[part]):  # noqa: B023
                    why.append(f'says "{part}", which the forecast doesn\'t')
            return t, why
        pts, attached, points = [], set(), x.get("points")
        if isinstance(points, list) and len(points) > int(c["points_max"]):
            probs.append(f"{pid}: more than {c['points_max']} points, the rest left out")
        for i, q in enumerate(points[:int(c["points_max"])] if isinstance(points, list) else [], 1):
            ids = (q.get("figures") or []) if isinstance(q, dict) else None
            if not isinstance(ids, list) or any(not isinstance(f, str) or f not in mine for f in ids):
                probs.append(f"{pid}: point {i} names an unknown figure")
                continue
            days = {d for f in ids for d in mine[f].get("days") or []}
            t, why = bad(q.get("text"), c["point_max"], days)
            if why:
                probs += [f"{pid}: point {i} {w}" for w in why]
                continue
            attached |= days
            pts.append({"text": t, "keys": [mine[f]["key"] for f in ids]})
        head, why = bad(x.get("headline"), c["headline_max"], attached)
        if x.get("tone") not in c["tones"]:
            why.append("has no tone")
        probs += [f"{pid}: the headline {w}" for w in why]
        if not pts:
            probs.append(f"{pid}: no point code can use")
        elif not why:
            tone = max(x["tone"], b["tone"], key=c["tones"].index)
            out[pid] = {"by": "editor", "tone": tone, "headline": head, "points": pts}
    said = {x.get("id") for x in raw if isinstance(x, dict)}
    probs += [f"{pid}: no words came back" for pid in plans if pid not in said]
    return out, probs


def plan_problems(run: str, agent_id: str, root: Path | None = None, memo_root: Path | None = None) -> list[str]:
    """What is wrong with the plans' words, to send along when the top needs a second try anyway."""
    from bb import handback
    brief = json.loads(((root or config.ROOT) / BRIEF_DIR / f"{run}.json").read_text())
    rep, _why = handback.reply_with(SEAT, agent_id, "headline", memo_root)
    return check_plans(rep, brief)[1] if rep is not None and brief.get("plans") else []


def plan_cards(run: str, agent_id: str, now: datetime, root: Path, batch: Path | None, memo_root: Path | None = None
               ) -> tuple[list[dict], list[str]]:
    """This hour's plan pages again, with the Editor's judgement on each plan it worded well."""
    from bb import handback, planpage
    brief = json.loads((root / BRIEF_DIR / f"{run}.json").read_text())
    if not brief.get("plans"):
        return [], []
    rep, why = handback.reply_with(SEAT, agent_id, "headline", memo_root)
    new, probs = check_plans(rep, brief)
    pay = _batch_payloads(batch)
    pages = {pid: pay[f"trips/{pid}/page"] for pid in new if f"trips/{pid}/page" in pay}
    new = {pid: j for pid, j in new.items() if pid in pages}
    out = []
    if new:
        planpage.keep(new, pages, now, root)
    for pid, page in pages.items():
        out.append(planpage.card(pid, dict(page, judgement=planpage.judge(pid, page, now, root)), now, None, run))
    return out, probs + ([why] if rep is None and why else [])


def spans(text: str) -> list[dict]:
    out, i = [], 0
    for m in EMPH_RE.finditer(text):
        if m.start() > i:
            out.append({"t": text[i:m.start()], "em": False})
        out.append({"t": m.group(1), "em": True})
        i = m.end()
    if i < len(text):
        out.append({"t": text[i:], "em": False})
    return out


def fallback_top(now: datetime, root: Path | None = None, batch: Path | None = None) -> dict:
    """Code's own top when the seat can't run or its reply can't be published: the weather, never desk logistics."""
    g = gather(now, root, batch)
    figs = {f["id"]: f for f in g["figures"]}
    heads = [figs[i]["text"] for i in g["watch"] if figs[i]["text"].startswith("Heads-up")]
    place = g["here"]["place"]
    head = heads[0].split(". ")[0] if heads else f"Weather now in {place}"
    hl = [{"text": f"Weather now in {place}", "figures": [{"id": i, "text": figs[i]["text"]} for i in g["weather"][:2]],
           "link": {"tab": "now", "id": None}}] if g["weather"] else []
    for i in (g["watch"] + g["plan_weather"])[:2]:
        hl.append({"text": figs[i]["text"].split(": ")[0][:140], "figures": [{"id": i, "text": figs[i]["text"]}],
                   "link": None})
    return {"headline": head[:70], "headline_spans": [{"t": head[:70], "em": False}],
            "tone": "heads_up" if heads else "calm", "highlights": hl[:4], "foot": None, "by": "code"}


def card(run: str, now: datetime, top: dict, writer: str, version: str | None = None) -> dict:
    return cards.validate_card({
        "card_id": "now/dashboard/top", "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
        "stale_after_utc": _utc(now + timedelta(hours=2)), "desk_version": version or cards.desk_version(),
        "writer": writer, "model_runs": [], "payload": dict(top, run=run, updated_utc=_utc(now))})


def from_agent(run: str, agent_id: str, root: Path | None = None, memo_root: Path | None = None
               ) -> tuple[dict | None, list[str]]:
    from bb import handback
    root = root or config.ROOT
    brief = json.loads((root / BRIEF_DIR / f"{run}.json").read_text())
    rep, why = handback.reply_with(SEAT, agent_id, "headline", memo_root)
    if rep is None:
        return None, [why or "no reply"]
    return check(rep, brief["figures"], brief.get("said") or [])


def score(top: dict | None, problems: list[str], expect: dict) -> dict:
    """One eval case: code's check passed, the tone fits, each word group appears, a needed figure is attached."""
    fails = list(problems)
    if top:
        if expect.get("tone") and top["tone"] not in expect["tone"]:
            fails.append(f"tone {top['tone']} not in {expect['tone']}")
        text = " ".join([top["headline"]] + [h["text"] or "" for h in top["highlights"]]).lower()
        for group in expect.get("any_words") or []:
            if not any(w in text for w in group):
                fails.append(f"none of {group} in the headline or highlights")
        for w in expect.get("none_words") or []:
            if w in text:
                fails.append(f"{w!r} in the headline or highlights")
        ids = {f["id"] for h in top["highlights"] for f in h["figures"]}
        if expect.get("figures_any") and not ids & set(expect["figures_any"]):
            fails.append(f"none of {expect['figures_any']} attached")
    return {"ok": not fails, "fails": fails}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.dashboard")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("brief")
    b.add_argument("--run", required=True)
    b.add_argument("--batch")
    b.add_argument("--now")
    k = sub.add_parser("check")
    k.add_argument("--run", required=True)
    k.add_argument("--agent", required=True)
    sc = sub.add_parser("score")
    sc.add_argument("--case", required=True)
    sc.add_argument("--reply", required=True, help="a file with the seat's JSON reply")
    sc.add_argument("--figures", help="the brief's figures JSON (default: none known)")
    a = ap.parse_args(argv)
    if a.cmd == "score":
        import yaml
        cases = {c["id"]: c for c in yaml.safe_load((config.ROOT / "evals/dashboard/cases.yaml").read_text())["cases"]}
        figs = json.loads(Path(a.figures).read_text())["figures"] if a.figures else []
        top, probs = check(json.loads(Path(a.reply).read_text()), figs)
        out = score(top, probs, cases[a.case]["expect"])
        print(json.dumps(out, indent=1))
        return 0 if out["ok"] else 1
    now = (datetime.strptime(a.now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
           if getattr(a, "now", None) else datetime.now(timezone.utc))
    if a.cmd == "brief":
        print(write_brief(a.run, now, batch=Path(a.batch) if a.batch else None))
        return 0
    top, probs = from_agent(a.run, a.agent)
    print(json.dumps({"top": top, "problems": probs}, indent=1, ensure_ascii=False))
    return 0 if top else 1


if __name__ == "__main__":
    sys.exit(main())
