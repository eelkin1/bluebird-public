"""Standing Watch pushes and the Sunday look-ahead (Product Document sections 18 and 22; level 4.5 seg 6).

- **A plan's morning push and "it changed"** are bb.planpush: one a morning per plan (the briefing's own push when it
  covers the plan), and at most one change a day. A Heads-up at a plan's place rides in the plan's push.

- **Heads-up** (`sw_heads_up`): a screen card that reached Heads-up (p_base 0.30 on two consecutive
  screens) and was never pushed. One push per case: what, when, rough odds, and the date the picture
  sharpens.
- **Changed** (`sw_changed`): a case already pushed whose odds have moved 15 points or more from the
  number last pushed, on this screen AND the previous one (if it looked at the place), in the same direction (section 22: "an
  open case moved 15 points across two runs"). Compared on the same footing (B11): the same case id
  (place, hazard, first date) and the same wire.
- **Sunday look-ahead** (`lookahead`): Sunday 7:12 pm ET, three lines: plans this week, one thing to
  watch, slots the desk ran in the last 7 days ("14 of 14").

Mode (config/alerts.yaml): `shadow` writes `alerts/shadow/<id>.json` (status "shadow") and prints
`SHADOW: <line>`; `on` writes `alerts/<id>.json` (status "sending", committed before the push, as
bb.alert) and prints `PUSH: <line>`. In shadow mode the caps count shadow records, so the shadow week
(level 5.2) sees exactly what would have gone out.

    python -m bb.watchpush decide --run RUN [--screen RUN] [--at UTC] [--no-commit]
    python -m bb.watchpush lookahead --run RUN [--at UTC] [--no-commit]
    python -m bb.watchpush done --run RUN --alert ID --result sent|failed [--no-commit]

Exit codes: 0 a push (or shadow record) written, 10 nothing due, 3 a record could not be committed.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import cards, config, planpush, pushtable, pushwords, render, units, watch, watchspots

SENT, NOTHING, REFUSED, FAILED = 0, 10, 2, 3
TZ = ZoneInfo("America/New_York")
WHAT = {"snow": "Snow", "snow_major": "A major snowstorm", "ice": "Ice", "ice_hi": "Heavy ice", "wind": "Damaging wind gusts", "cold": "Hard cold",
        "rain": "Heavy rain", "severe": "Severe storms", "heat": "Dangerous heat", "tropical": "A tropical storm", "coastal": "Coastal flooding",
        "jump": "A big model shift"}


def acfg() -> dict:
    return config.load("alerts")


def wpcfg() -> dict:
    return config.load("tripwires")["watch"]["push"]


# ---------------------------------------------------------------- history


def history(root: Path, cfg: dict | None = None) -> list[dict]:
    """Every push record, real and shadow. Shadow records count as sent when the mode is shadow."""
    cfg = cfg or acfg()
    out = []
    for sub in ("", "shadow"):
        d = root / cfg["state_dir"] / sub
        for f in sorted(d.glob("*.json")) if d.is_dir() else []:
            try:
                out.append(json.loads(f.read_text()))
            except ValueError:
                continue
    return out


def counted(hist: list[dict], mode: str) -> list[dict]:
    """The records the caps count: sent/sending always; shadow ones too while the mode is shadow."""
    if mode != "shadow":
        return hist
    return [dict(h, status="sent", sent_utc=h.get("shadow_utc")) if h.get("status") == "shadow" else h for h in hist]


# ---------------------------------------------------------------- wording (code templates only)


def _day(d: str) -> str:
    return date.fromisoformat(d).strftime("%a")


def _when(first: str, last: str) -> str:
    return _day(first) if first == last else f"{_day(first)}-{_day(last)}"


def _odds(p: float | None) -> str:
    if p is None:
        return "flagged by the forecasters"
    return f"about {render.pct_text(p)}"


def sharpen(first: str, today: date) -> str:
    """The date the picture sharpens: inside 72 hours NBM and the storm-scale runs take over."""
    d = date.fromisoformat(first) - timedelta(days=int(wpcfg()["sharpen_days_before"]))
    if d <= today:
        return "firmer forecast by tomorrow morning"
    return f"firmer forecast by {d.strftime('%a')}"


def where(card: dict, rec: dict) -> str:
    role = next(("home" if p.get("here") else p["role"] for p in rec.get("places", []) if p["id"] == card["place"]), "home")
    return "near you" if role == "home" else "at a place you watch" if role == "place" else "where you're headed"


def place_words(card: dict, rec: dict) -> str:
    """For app cards (not the lock screen)"""
    p = next((p for p in rec.get("places", []) if p["id"] == card["place"]), None)
    if p is None or not p.get("name"):
        return where(card, rec)
    return ("at " if p.get("plan_type") == "flight" or "(K" in p["name"] else "in ") + p["name"]


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _subject(card: dict, rec: dict, today: date) -> str:
    """"""
    p = next((p for p in rec.get("places", []) if p["id"] == card["place"]), {})
    name = pushwords.place(p.get("name")) or where(card, rec)
    a, b = date.fromisoformat(card["first"]), date.fromisoformat(card["last"])
    if b <= today:
        span = "today"
    else:
        span = pushwords.day(a) if a == b else f"{a:%a} {a.day} to {pushwords.day(b)}"
    return f"{_cap(name)}, {span}"


def _told(card: dict, rec: dict) -> tuple[str, str]:
    """"""
    from bb import skeleton
    ev = planpush.card_event(card, rec)
    p = planpush.in_plan(card, rec) or {}
    a = skeleton.advice([(ev, planpush.said_number(card, rec))], p.get("plan_type")) if ev.get("threshold") else None
    what = pushwords.phrase(ev) if ev.get("threshold") else WHAT.get(card["group"], card["group"]).lower()
    return what, a["do"] if a and a["act"] else ""


def heads_up_line(card: dict, rec: dict, today: date) -> str:
    """"""
    firm = f"{_cap(sharpen(card['first'], today))}." if card["last"] > today.isoformat() else ""        # over by tonight: nothing firmer is coming
    if card.get("official") and card.get("p_max") is None:
        # D1: forecasters' own product, named as issued (e.g. "Hurricane Warning", "SPC moderate risk of severe storms")
        return pushwords.fit([f"{_subject(card, rec, today)}: {card['official']}.", _tide(card, rec) or _town(card) or _storm(card)], [_official_do(card), firm])
    what, do = _told(card, rec)
    if card.get("official"):                 # a Flood Watch beside the odds of heavy rain: both are said
        return pushwords.fit([f"{_subject(card, rec, today)}: {card['official']}.", _storm(card) or f"{_cap(pushwords.chance(what, planpush.said_number(card, rec)))}."],
                             [do, _official_do(card), firm])
    return pushwords.fit([f"{_subject(card, rec, today)}: {pushwords.chance(what, planpush.said_number(card, rec))}.", planpush.one_model(card, rec), do], [firm])


def _tide(card: dict, rec: dict) -> str:
    """When the water peaks, on a coastal flooding card with a gauge near, and the flooding forecast there. A gauge that stays short of flooding is
    left to the card: beside an advisory it reads as "you're fine", and the water that matters may be on another shore."""
    from bb import tide
    return tide.words(card["tide"], _utc(rec), short=False) if card.get("tide") else ""


def _storm(card: dict) -> str:
    """The chance of each amount over the whole storm, on a heavy-rain card: a Flood Watch alone says no amount."""
    odds = (card.get("storm") or {}).get("odds") or []
    if not odds:
        return ""
    since = f", {storm_when(card)}" if card["storm"].get("first", card["first"]) < card["first"] else ""
    return (f"Rain in all{since}: {', '.join(f'{units.render(x["m"], "length", 0)} or more {render.pct_text(x["p"])}' for x in odds)}"
            f"{'' if card['storm'].get('tested') else ' (not tested here)'}.")


def storm_when(card: dict) -> str:
    """The days a heavy-rain card's whole-storm chance covers: the storm's own, also once its first is past."""
    s = card["storm"]
    return _when(s.get("first", card["first"]), s.get("last", card["last"]))


def _town(card: dict) -> str:
    """Tomorrow's tested chance of strong wind at a town, beside the Weather Service's words."""
    return f"{card['town']['words']}." if card.get("town") else ""


def _official_do(card: dict) -> str:
    return (wpcfg().get("official_do") or {}).get(card["group"], "")


def _utc(rec: dict) -> datetime:
    return datetime.fromisoformat(rec["at_utc"].replace("Z", "+00:00"))


def says(line: str, product: str) -> bool:
    """The line names this product, not one whose name ends the same way ("Flood Watch" in "Coastal Flood Watch")."""
    return re.search(rf"(?<!Flash )(?<!Coastal )(?<!Lakeshore )\b{re.escape(product)}\b", line) is not None


def named_lately(card: dict, rec: dict, hist: list[dict], now: datetime) -> bool:
    """"""
    name = card.get("official")
    if not name or warnings(card):
        return False
    same = {c["place"] for c in rec.get("cards", []) if c["group"] == card["group"] and c.get("official") == name
            and c["first"] <= card["last"] and card["first"] <= c["last"]}
    towns = {pushwords.place(p.get("name")) for p in rec.get("places", []) if p["id"] in same} - {""}
    for h in hist:
        at = h.get("sending_utc") or h.get("sent_utc")
        if h.get("status") not in ("sent", "sending") or not at \
                or not timedelta(0) <= now - datetime.fromisoformat(at.replace("Z", "+00:00")) <= timedelta(hours=float(wpcfg()["named_hours"])):
            continue
        if says(h.get("line") or "", name) and any(t in h["line"] for t in towns):
            return True
    return False


def _heard(before: dict) -> float:
    """"""
    return before["said"] if before.get("said") is not None else before["p"]


def changed_line(card: dict, rec: dict, before: dict, now: datetime) -> str:
    """`before`"""
    what, do = _told(card, rec)
    at = before.get("sending_utc") or before.get("sent_utc") or before.get("shadow_utc")
    d = render.display_pct(planpush.said_number(card, rec))
    return pushwords.fit([f"{_subject(card, rec, now.astimezone(TZ).date())}: {what} now {d}%, was "
                          f"{render.pct_text(_heard(before))}" + (f" {pushwords.ago(at, now)}" if at else "") + ".", do], [])


# ---------------------------------------------------------------- deciding


def mode_of(kind: str, cfg: dict | None = None, now: datetime | None = None) -> str:
    """Review S2"""
    row = pushtable.table(cfg or acfg())[kind]
    if row.get("mode") == "on":
        return "on"
    on_from = row.get("on_from")
    if on_from:
        today = (now or datetime.now(timezone.utc)).astimezone(TZ).date()
        if today >= date.fromisoformat(str(on_from)):
            return "on"
    return "shadow"


def _last_pushed(hist: list[dict], case: str, mode: str = "shadow") -> dict | None:
    """The case's last push. Review S3: once pushes are real, shadow records don't count as pushed."""
    ok = ("sent", "sending", "shadow") if mode == "shadow" else ("sent", "sending")
    mine = [h | {k: v for e in h.get("cases") or [] if e.get("case") == case for k, v in (("p", e.get("p")), ("said", e.get("said")), ("source", e.get("source")))} for h in hist
            if h.get("status") in ok and (h.get("case") == case and h.get("kind") in ("sw_heads_up", "sw_changed")
                                          or any(e.get("case") == case for e in h.get("cases") or []))]
    return max(mine, key=lambda h: h.get("sending_utc") or h.get("shadow_utc") or "") if mine else None


def _station_cases(card: dict, rec: dict, hist: list[dict]) -> set[str]:
    """"""
    p = next((p for p in rec.get("places", []) if p["id"] == card["place"] and p.get("role") == "home"), {})
    st = p.get("line_place")
    if not st or any(q["id"] == st for q in rec["places"]):
        return set()
    lo, hi = (date.fromisoformat(card[k]) + timedelta(days=n) for k, n in (("first", -1), ("last", 1)))
    head = f"sw-{st}-{card['group']}-"
    ids = {i for h in hist for i in (h.get("case"), *(e.get("case") for e in h.get("cases") or [])) if str(i).startswith(head)}
    return {i for i in ids if lo <= date.fromisoformat(i[len(head):]) <= hi}


def _told_before(card: dict, rec: dict, hist: list[dict], mode: str) -> dict | None:
    """The last push on this storm. One sent under the station's case counts as told, without its number: the two places' chances
    are never compared."""
    own = _last_pushed(hist, card["id"], mode)
    if own:
        return own
    old = [h for i in _station_cases(card, rec, hist) if (h := _last_pushed(hist, i, mode))]
    return dict(max(old, key=lambda h: h.get("sending_utc") or h.get("shadow_utc") or ""), p=None, source=None) if old else None


def _has_odds(rec: dict | None) -> set[str]:
    """The places a screen got numbers for."""
    return {r["place"] for k in ("wires", "shown", "cards") for r in (rec or {}).get(k) or [] if r.get("p", r.get("p_max")) is not None}


def _hourly_card(card: dict, now: datetime, root: Path) -> dict | None:
    """The same case on the newest hourly record of the last 12 hours: the second look when a number's source has changed."""
    d = root / config.load("tripwires")["watch"]["refresh"]["out_dir"]
    lo, hi = ((now - timedelta(hours=h)).strftime("%Y%m%dT%H%M%SZ") for h in (12, 0))
    for f in sorted(d.glob("*.json"), key=lambda f: f.stem[1:], reverse=True) if d.is_dir() else []:
        if not lo <= f.stem[1:] <= hi:
            continue
        try:
            rec = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        return next((c for c in rec.get("cards", []) if c["id"] == card["id"]), None)
    return None


def decide(rec: dict, prev: dict | None, hist: list[dict], now: datetime, root: Path,
           appstate: dict | None = None) -> list[dict]:
    """Pushes due from one screen, in order (Heads-ups soonest first, then Changed), each checked
    against the push table with the ones before it counted."""
    cfg = acfg()
    mode = mode_of("sw_heads_up", cfg)
    today = now.astimezone(TZ).date()
    prev_cards = {c["id"]: c for c in (prev or {}).get("cards", [])}
    looked = _has_odds(prev)
    want: list[dict] = []
    warn: list[tuple[dict, list[str]]] = []
    heads: list[dict] = []
    own = {p["id"] for p in planpush.active_plans(rec, now)}
    order = {g: i for i, g in enumerate(wpcfg()["priority"])}
    for c in sorted(rec["cards"], key=lambda c: (order.get(c["group"], len(order)), c["first"])):
        if planpush.gone_by(c, rec):
            continue
        names = unsent_warnings(c, hist, mode, rec)
        if names:
            warn.append((c, names))
            continue
        if not watchspots.buzzes(c, rec):
            continue                       # a watched town: the app shows it, the phone stays quiet
        last = _told_before(c, rec, hist, mode)
        if c["level"] == "heads_up" and last is None:
            if not named_lately(c, rec, hist, now):
                heads.append(c)
        elif c["place"] in own and c["group"] in ("snow", "snow_major"):
            continue                       # the plan's own number: bb.planpush.changed says when it moves
        elif last is not None and c["p_max"] is not None and last.get("p") is not None and not c.get("rest_of_day"):
            move = c["p_max"] - last["p"]
            pc = prev_cards.get(c["id"])
            back = prev is not None and c["place"] not in looked
            if back and last.get("source") != c.get("source"):
                pc = _hourly_card(c, now, root)
            same_src = pc is None or pc.get("source") == c.get("source")
            held = same_src and pc is not None and pc.get("p_max") is not None and (pc["p_max"] - last["p"]) * move > 0 \
                and abs(pc["p_max"] - last["p"]) >= wpcfg()["changed_points"] / 100.0 - 1e-9
            held = held or (back and last.get("source") == c.get("source"))
            said = planpush.said_number(c, rec)
            if abs(move) >= wpcfg()["changed_points"] / 100.0 - 1e-9 and held and abs(said - _heard(last)) >= wpcfg()["changed_points"] / 100.0 - 1e-9:
                want.append({"kind": "sw_changed", "case": c["id"], "p": c["p_max"], "said": said, "group": c["group"], "source": c.get("source"),
                             "line": changed_line(c, rec, last, now)})
    heads = _one_snow(heads)
    # Step 4 Q2: one morning push per plan. What a push already said today isn't said again, a Heads-up at a plan's
    # place rides in the plan's push, and while the team is still at work on the plan its Heads-ups wait with it.
    heads = [c for c in heads if not planpush.told_today(c, rec, hist, now)]
    warned = _check(_warns(warn, rec, today), rec, counted(hist, mode), now, root, cfg, mode, appstate)
    trips = plan_morning(rec, hist + _sent(warned, now), now, root, heads, appstate)
    rode = {e["case"] for t in trips if t["ok"] for e in t.get("cases") or []}
    busy = {p for p in own if planpush.desk_working(p, now, root)
            and p not in planpush.covered(hist, now, root)}
    want = _heads([c for c in heads if c["id"] not in rode and (c["place"] not in busy or c.get("official"))], rec, today) + want
    return warned + trips + _check(want, rec, counted(hist, mode) + _sent(warned + trips, now), now, root, cfg, mode, appstate)


def _storms(items: list, card, same) -> list[list]:
    """The cards grouped by storm"""
    out: list[list] = []
    for x in items:
        c = card(x)
        g = next((g for g in out if all(card(q)["group"] == c["group"] and card(q)["place"] != c["place"] and card(q)["first"] <= c["last"]
                                        and c["first"] <= card(q)["last"] and same(q, x) for q in g)), None)
        if g is None:
            out.append([x])
        else:
            g.append(x)
    return out


def _join(push: dict, lead: dict, others: list[dict], rec: dict) -> dict:
    """One push for a storm at several places: the lead card's words, every place's name, and a record of each case told."""
    if not others:
        return push
    def name(c: dict) -> str:
        p = next((p for p in rec.get("places", []) if p["id"] == c["place"]), {})
        return pushwords.place(p.get("name")) or where(c, rec)
    warning = push.get("warning")            # it says a name, not a number
    names = list(dict.fromkeys(_cap(name(c)) for c in [lead, *others]))
    said = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    line = push["line"]
    return push | {"line": said + line[len(names[0]):] if line.startswith(names[0]) else line,
                   "cases": [{"case": c["id"], "p": c.get("p_max"), "said": planpush.said_number(c, rec) if warning else push["said"], "source": c.get("source")}
                             for c in [lead, *others]],
                   "events": push["events"] + [planpush.event_note(planpush.card_event(c, rec), c.get("p_max")) for c in others]}


def _spanned(cs: list[dict]) -> list[dict]:
    """The storm's cards with its whole span of days, which is what the push says for every place in it."""
    return [c | {"first": min(x["first"] for x in cs), "last": max(x["last"] for x in cs)} for c in cs]


def _heads(cs: list[dict], rec: dict, today: date) -> list[dict]:
    pts = wpcfg()["changed_points"] / 100.0 + 1e-9

    def same(a: dict, b: dict) -> bool:
        if a.get("gust_ms") and b.get("gust_ms") and not warnings(a) and not warnings(b):
            return abs(a["gust_ms"] - b["gust_ms"]) <= float(wpcfg()["same_gust_ms"]) + 1e-9
        if a.get("p_max") is None or b.get("p_max") is None:
            return a.get("p_max") == b.get("p_max") and a.get("official") == b.get("official")
        return abs(planpush.said_number(a, rec) - planpush.said_number(b, rec)) <= pts      # one push says one number for both

    def one(g: list[dict]) -> dict:
        g = _spanned(g)
        if len({c.get("official") for c in g}) > 1 and all(c.get("gust_ms") and not warnings(c) for c in g):
            g[0]["official"] = watch.gust_words(max(c["gust_ms"] for c in g))       # two towns' gusts a little apart: the higher speaks for both
        return _join(_head(g[0], rec, today), g[0], g[1:], rec)
    return [one(g) for g in _storms(cs, lambda c: c, same)]


def _warns(items: list[tuple[dict, list[str]]], rec: dict, today: date) -> list[dict]:
    def one(g: list) -> dict:
        cs = _spanned([c for c, _ in g])
        return _join(_warn(cs[0], g[0][1], rec, today), cs[0], cs[1:], rec)
    return [one(g) for g in _storms(items, lambda x: x[0], lambda a, b: sorted(a[1]) == sorted(b[1]))]


def _one_snow(heads: list[dict]) -> list[dict]:
    """"""
    major = [c for c in heads if c["group"] == "snow_major"]

    def overlaps(a: dict, b: dict) -> bool:
        return a["place"] == b["place"] and a["first"] <= b["last"] and b["first"] <= a["last"]
    return [c for c in heads if not (c["group"] == "snow" and any(overlaps(c, m) for m in major))]


def warnings(card: dict) -> list[str]:
    """The official warnings on a card (NWS or NHC products named "..."""
    return card.get("warnings") or ([card["official"]] if watch.is_warning(card.get("official")) else [])


def unsent_warnings(card: dict, hist: list[dict], mode: str, rec: dict | None = None) -> list[str]:
    """The card's warnings no push has named yet."""
    ok = ("sent", "sending", "shadow") if mode == "shadow" else ("sent", "sending")
    ids = {card["id"], *_station_cases(card, rec or {}, hist)}
    told = [h.get("line") or "" for h in hist if h.get("status") in ok
            and ids & {h.get("case"), *(e.get("case") for e in h.get("cases") or [])}]
    left = [n for n in warnings(card) if not any(says(line, n) for line in told)]
    return [n for n in left if not _briefing_named(n, card, rec or {}, hist)] if left and not _tide(card, rec or {}) else left


def _briefing_named(name: str, card: dict, rec: dict, hist: list[dict]) -> bool:
    """"""
    town = pushwords.place(next((p.get("name") for p in rec.get("places", []) if p["id"] == card["place"]), None))
    if not town:
        return False
    first, last = (date.fromisoformat(card[k]) for k in ("first", "last"))
    day = lambda u: datetime.fromisoformat(u.replace("Z", "+00:00")).astimezone(TZ).date()
    for h in hist:
        line = h.get("line") or ""
        if h.get("kind") != "briefing_ready" or h.get("status") != "sent" or not says(line, name):
            continue
        given = re.search(rf"\b{re.escape(name)} for ", line)
        ours = f"{name} for {town}" in line if given else line.startswith(f"{town}:")
        if ours and any(day(e["start_utc"]) <= last and first <= day(e["end_utc"]) for e in h.get("events") or []
                        if e.get("start_utc") and e.get("end_utc")):
            return True
    return False


def _warn(c: dict, names: list[str], rec: dict, today: date) -> dict:
    """The push for a card's new warnings: it names them, even when the case also has odds."""
    line = pushwords.fit([f"{_subject(c, rec, today)}: {' and '.join(names)}.", _tide(c, rec) or _town(c)],          # in force now: no "firmer forecast by"
                         [_official_do(c)])
    return _head(c, rec, today) | {"warning": True, "line": line}


def _head(c: dict, rec: dict, today: date) -> dict:
    return {"kind": "sw_heads_up", "case": c["id"], "p": c.get("p_max"), "said": planpush.said_number(c, rec), "group": c["group"], "source": c.get("source"), "line": heads_up_line(c, rec, today), "events": [planpush.event_note(planpush.card_event(c, rec), c.get("p_max"))]}


def _sent(pushes: list[dict], now: datetime) -> list[dict]:
    """Pushes due in this same run, as history for the next check."""
    return [{"kind": t["kind"], "case": t["case"], "group": t.get("group"), "status": "sent",
             "sent_utc": cards.utc_text(now)} for t in pushes if t["ok"]]


def _check(want: list[dict], rec: dict, running: list[dict], now: datetime, root: Path, cfg: dict, mode: str,
           appstate: dict | None) -> list[dict]:
    """Each push against the push table, with the ones before it counted; adds the record's fields."""
    out = []
    for w in want:
        ok, why = pushtable.check(w["kind"], running, now, root, cfg, key=w["case"], appstate=appstate, group=w["group"],
                                  warning=bool(w.get("warning")))
        w.update({"alert_id": f"{w['kind'].replace('_', '-')}-{w['case']}-{rec['run']}"[:120], "ok": ok, "why": why,
                  "mode": mode, "screen": rec["run"], "local_date": now.astimezone(TZ).date().isoformat()})
        out.append(w)
        running = running + _sent([w], now)
    return out


def plan_morning(rec: dict, hist: list[dict], now: datetime, root: Path, heads: list[dict] = (),
                 appstate: dict | None = None) -> list[dict]:
    """The models' morning push for each plan no push has covered today (bb.planpush), checked and ready to record."""
    cfg = acfg()
    mode = mode_of("trip_daily", cfg, now)
    today = now.astimezone(TZ).date().isoformat()
    got = {c["id"]: c for c in heads}
    due = planpush.morning(rec, hist, now, root, heads)
    for w in due:
        w["cases"] = [{"case": i, "p": got[i].get("p_max"), "said": planpush.said_number(got[i], rec), "source": got[i].get("source")} for i in w.pop("rode")]
    out = _check(due, rec, counted(hist, mode), now, root, cfg, mode, appstate)
    for w in out:
        w["alert_id"] = f"trip-daily-{w['plan_id']}-{today}"[:120]
    return out


def hourly(rec: dict | None, hist: list[dict], now: datetime, root: Path, appstate: dict | None = None) -> list[dict]:
    """What an hourly run may push, most urgent first"""
    again = unheard(hist, now, root, appstate)
    if rec is None:
        return again
    hist = hist + _sent(again, now)
    out = again + _hourly(rec, hist, now, root, appstate)
    return out + held_lookahead(rec, hist + _sent(out, now), now, root, appstate)


def held_lookahead(rec: dict, hist: list[dict], now: datetime, root: Path, appstate: dict | None = None) -> list[dict]:
    """"""
    loc = now.astimezone(TZ)
    sunday = loc.date() - timedelta(days=1)
    hh, mm = (int(x) for x in str(wpcfg()["plan_fallback_after"]).split(":"))
    if sunday.weekday() != int(acfg()["lookahead"]["weekday"]) or not (hh, mm) <= (loc.hour, loc.minute) < (12, 0):
        return []
    aid = f"lookahead-{sunday:%Y%m%d}"
    if any(h.get("alert_id") == aid for h in hist):
        return []
    held = False
    for f in (root / LOOKAHEAD_DIR).glob("l*.json"):
        try:
            r = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        held = held or (r.get("slot") == f"dl-{sunday:%Y%m%d}" and str(r.get("result")).startswith(("NO PUSH: daily limit", "NO PUSH: kept for storms")))
    if not held:
        return []
    mode = mode_of("lookahead", acfg())
    ok, why = pushtable.check("lookahead", counted(hist, mode), now, root, acfg(), appstate=appstate)
    return [{"kind": "lookahead", "case": aid, "group": None, "alert_id": aid, "mode": mode, "local_date": loc.date().isoformat(),
             "week_of": sunday.isoformat(), "ok": ok, "why": why, "line": " ".join(lookahead_lines(now, root, rec))}]


def unheard(hist: list[dict], now: datetime, root: Path, appstate: dict | None = None) -> list[dict]:
    """"""
    hours = timedelta(hours=float(config.load("sweep")["resend_h"]))
    out = []
    for h in hist:
        at = h.get("sending_utc")
        if h.get("kind") != "briefing_ready" or h.get("status") not in ("failed", "not_sent") or h.get("again_of") or not at or not h.get("line") \
                or not timedelta(0) <= now - _parse_utc(at) <= hours:
            continue
        # told since: a later try, or a newer briefing on the same case
        if any(x.get("kind") == "briefing_ready" and x.get("case") == h.get("case") and x.get("status") in planpush.SENT
               and (x.get("again_of") == h["alert_id"] or str(x.get("sending_utc")) > at) for x in hist):
            continue
        n = 1 + sum(x.get("again_of") == h["alert_id"] for x in hist)
        ok, why = pushtable.check("briefing_ready", hist, now, root, acfg(), key=h.get("request"), appstate=appstate)
        keep = {k: v for k, v in h.items() if k not in ("status", "why", "sending_utc", "sent_utc", "failed_utc", "not_sent_utc", "run_id")}
        out.append(keep | {"alert_id": f"{h['alert_id']}-again{n}", "again_of": h["alert_id"], "ok": ok, "why": why, "mode": "on",
                           "local_date": now.astimezone(TZ).date().isoformat()})
    return out


def _parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _hourly(rec: dict, hist: list[dict], now: datetime, root: Path, appstate: dict | None) -> list[dict]:
    out = refresh_warnings(rec, hist, now, root, appstate) if rec.get("kind") == "now_refresh" else []
    cfg = acfg()
    today = now.astimezone(TZ).date()
    hh, mm = (int(x) for x in str(wpcfg()["plan_fallback_after"]).split(":"))
    loc = now.astimezone(TZ)
    after = hist + _sent(out, now)
    if (hh, mm) <= (loc.hour, loc.minute):
        am = _morning_odds(rec, root)
        heads = [c for c in rec.get("cards", []) if c.get("level") == "heads_up" and not planpush.gone_by(c, rec) and not planpush.elsewhere(c, rec)
                 and _told_before(c, rec, after, "on") is None
                 and not planpush.told_today(c, rec, after, now, _least(c.get("p_max"), am.get(c["id"])))]
        heads = _one_snow(heads)
        trips = plan_morning(rec, after, now, root, heads, appstate) if loc.hour < 12 else []
        out += trips
        rode = {e["case"] for t in trips if t["ok"] for e in t.get("cases") or []}
        # the plan's push has gone out, or was refused: its other Heads-ups go alone
        told = {h.get("plan_id") for h in planpush.today_pushes(after, now)} | planpush.covered(after, now, root) | {t["plan_id"] for t in trips}
        own = {p["id"] for p in planpush.active_plans(rec, now)} & told
        mode = mode_of("sw_heads_up", cfg, now)
        left = [_head(c, rec, today) for c in heads if c["place"] in own and c["id"] not in rode
                and not c.get("official") and not c.get("below_line")]
        out += _check(left, rec, counted(hist, mode) + _sent(out, now), now, root, cfg, mode, appstate)
    moves = planpush.changed(rec, hist, now, root)
    mode = mode_of("sw_changed", cfg, now)
    out += _check([m for m in moves if not m.get("log_only")], rec, counted(hist, mode) + _sent(out, now), now, root, cfg,
                  mode, appstate)
    return out + [m | {"alert_id": f"sw-timing-{m['plan_id']}-{today}"[:120], "ok": True, "why": "logged, not sent",
                       "mode": "shadow", "local_date": today.isoformat()} for m in moves if m.get("log_only")]


def _least(*ps: float | None) -> float | None:
    got = [p for p in ps if p is not None]
    return min(got) if got else None


def _morning_odds(rec: dict, root: Path) -> dict[str, float]:
    """{case"""
    try:
        am = json.loads((watch.runs_dir(root) / f"{rec['morning']}.json").read_text())
    except (KeyError, OSError, ValueError):
        return {}
    return {c["id"]: c["p_max"] for c in am.get("cards", []) if c.get("p_max") is not None}


def refresh_warnings(rec: dict, hist: list[dict], now: datetime, root: Path, appstate: dict | None = None) -> list[dict]:
    """"""
    cfg = acfg()
    mode = mode_of("sw_heads_up", cfg, now)
    today = now.astimezone(TZ).date()
    warn, heads = [], []
    for c in rec.get("cards", []):
        names = unsent_warnings(c, hist, mode, rec)
        if names:
            warn.append((c, names))
        elif c.get("level") == "heads_up" and c.get("official") and watchspots.buzzes(c, rec) and _told_before(c, rec, hist, mode) is None \
                and not named_lately(c, rec, hist, now):
            heads.append(c)
    want = [w | {"from_refresh": True} for w in _warns(warn, rec, today) + _heads(heads, rec, today)]
    return _check(want, rec, counted(hist, mode), now, root, cfg, mode, appstate)




def _pct(p: float | None) -> str:
    return "no data yet" if p is None else render.pct_text(p)


def trip_line(rows: list[dict], home: bool = False, name: str | None = None) -> str:
    """'Snow where you're headed (chance of 1 in or more)"""
    from bb import units
    td = wpcfg_root()["trip_daily"]
    hz = config.load("tripwires")["hazards"]
    lo = units.render(min(hz["snow"]["event_m"].values()), "length", 0)

    def bit(label: str, r: dict, note: str | None = None) -> str:
        b = f"{label} {_pct(r.get('snow_lo'))}"
        extra = [note] if note else []
        if r.get("snow_hi") is not None and r["snow_hi"] >= float(td.get("major_from", 0.10)) - 1e-9:
            extra.append(f"major storm {_pct(r['snow_hi'])}")
        return b + (f" ({'; '.join(extra)})" if extra else "")
    stay = next((r for r in rows if r["date"] == "stay"), None)
    days = [bit(_day(r["date"]), r) for r in rows if r["date"] != "stay"]
    n = len(days)
    if stay:
        stay_bit = bit(f"all {n} days" if home else "whole stay", stay, f"snow adding up over the {n} days" if n > 1 else None)
    return ((f"Snow in {name}" if name else "Snow where you are" if home else "Snow where you're headed") + f" (chance of {lo} or more): " + (stay_bit + "; " if stay else "")
            + ", ".join(days) + ".")


def trip_state(rows: list[dict], rec: dict, now: datetime) -> str:
    """What the numbers alone would mislead about: snow already down (JC-S3-26), and an old run kept because the snow
    service refused a new one (JC-S3-25)."""
    row = next((r for r in rows if r.get("date") == "stay"), {})
    out = ""
    if pushwords.inch_down(planpush.inch(row, now)):
        out += f" {pushwords.INCH_DOWN}"
    runs = sorted((row.get("runs") or {}).values())
    if runs and any("; kept the" in g for g in rec.get("gaps") or []):
        old = datetime.fromisoformat(runs[0].replace("Z", "+00:00"))
        if (now - old).total_seconds() / 3600 > float(config.load("enskeep")["say_age_h"]):
            out += f" New model data was refused, so this still uses a run from {old.astimezone(TZ):%a %-I %p} ET."
    return out


def trip_basis(rows: list[dict]) -> str:
    """How the trip line counted (the card's footnote)."""
    names = {"noaa": "American", "ecmwf": "European", "canada": "Canadian"}
    ens = [r for r in rows if str(r.get("basis", "")).startswith("ensembles")]
    if not ens:
        return "NBM and GEFS, largest of the two."
    fams = sorted({f for r in ens for f in r.get("families") or []}, key=list(names).index)
    have = " and ".join(names[f] for f in fams if f in names) if len(fams) < 3 else "American, European and Canadian"
    first = next((r["date"] for r in rows if r.get("date") != "stay"), None)
    hr = "1 am"
    if first:
        from zoneinfo import ZoneInfo
        hr = datetime.fromisoformat(first).replace(hour=6, tzinfo=timezone.utc).astimezone(
            ZoneInfo("America/New_York")).strftime("%-I am")
    txt = (f"Each day ({hr} to {hr}) and the whole stay average the {have} ensembles, one vote each, the way the "
           "briefing starts its number")
    txt += "; where the National Blend reaches a day, it counts for half." if any(
        r.get("basis") == "ensembles+nbm" for r in rows) else "."
    if len(fams) < 3:
        txt += f" Only {len(fams)} of the 3 ensembles were available this run."
    if any(r.get("basis") == "nbm_gefs_max" for r in rows):
        txt += " Days no ensemble reaches use the larger of NBM and GEFS."
    return txt + " A major storm over the stay means 4 in within one day."


def wpcfg_root() -> dict:
    return config.load("tripwires")["watch"]


# ---------------------------------------------------------------- the Sunday look-ahead


def slots_ran(now: datetime, root: Path) -> tuple[int, int]:
    """(slots claimed, slots expected) over the 7 local days ending yesterday, for the daily
    dispatchers in config (`lookahead_slots`: prefix per slot)."""
    pre = wpcfg()["lookahead_slots"]
    today = now.astimezone(TZ).date()
    days = [today - timedelta(days=i) for i in range(1, 8)]
    d = root / "ops" / "runs" / "slots"
    got = sum(1 for p in pre for x in days if (d / f"{p}-{x:%Y%m%d}.json").exists())
    return got, len(pre) * len(days)


def wn3_note(rec: dict) -> str | None:
    """The coldest full day in WeatherNext's newest run at the first place that has one (home first)."""
    from bb import units
    order = sorted(rec.get("places", []), key=lambda p: p.get("role") != "home")
    for p in order:
        w = (rec.get("wn3") or {}).get(p["id"])
        days = [d for d in (w or {}).get("days", []) if d.get("hours", 0) >= 24 and d.get("low_k") is not None and d["date"] not in (p.get("away") or {})
                and (p.get("from") or "") <= d["date"] <= (p.get("to_date") or "9999")]
        if days:
            d = min(days, key=lambda x: x["low_k"])
            return f"coldest night {date.fromisoformat(d['date']):%a %-d}, {units.render(d['low_k'], 'temperature', 0)}" \
                + (f" in {name}" if (name := pushwords.place(p.get("name"))) else "")
    return None


def lookahead_lines(now: datetime, root: Path, rec: dict | None) -> list[str]:
    from bb import plans
    today = now.astimezone(TZ).date()
    week_end = datetime.combine(today + timedelta(days=8), datetime.min.time(), TZ)
    try:
        ups = [p for p in plans.upcoming(now, root) if plans._parse_utc(p["start"]) < week_end]
    except Exception:  # noqa: BLE001 - an unreadable registry is said, not hidden
        ups = None
    if ups is None:
        l1 = "Plans: the plans list couldn't be read."
    elif not ups:
        l1 = "Plans: nothing on the list this week."
    else:
        first = plans._parse_utc(ups[0]["start"]).astimezone(TZ)
        l1 = f"Plans: {len(ups)} this week, first on {first:%a}."
    if rec is not None and rec.get("local_date") != today.isoformat():
        rec = None
    top = None
    for c in sorted((c for c in (rec or {}).get("cards", []) if watchspots.buzzes(c, rec)), key=lambda c: (c["level"] != "heads_up", c["first"])):
        top = c
        break
    if top:
        plan = next((p for p in planpush.active_plans(rec, now) if p["id"] == top["place"]), None)
        c = planpush.plan_line(plan, rec, [], now) if plan and top["group"] in ("snow", "snow_major") else None
        says = (c["line"] if c else heads_up_line(top, rec, today)).split(". ")[0].rstrip(".")
        l2 = "Watch " + (says[0].lower() + says[1:] if says.startswith("Near you") else says) + "."
    elif rec is None:
        l2 = "Watch: no screen ran this morning."
    else:
        l2 = "Watch: nothing notable in the next 10 days."
        wn = wn3_note(rec)
        if wn:
            l2 += f" WeatherNext (not scored): {wn}."
    got, of = slots_ran(now, root)
    lines = [l1, l2]
    if of and got < of / 2:
        lines.append("The desk missed most of its runs this week, so these odds may be out of date.")
    return lines[: int(acfg()["lookahead"]["max_lines"])]


def lookahead(now: datetime, root: Path, rec: dict | None, hist: list[dict],
              appstate: dict | None = None) -> dict:
    cfg = acfg()
    local = now.astimezone(TZ)
    mode = mode_of("lookahead", cfg)
    aid = f"lookahead-{local:%Y%m%d}"
    out = {"kind": "lookahead", "alert_id": aid, "mode": mode, "local_date": local.date().isoformat()}
    if local.weekday() != int(cfg["lookahead"]["weekday"]):
        return dict(out, ok=False, why="not Sunday")
    hh, mm = (int(x) for x in cfg["lookahead"]["local_time"].split(":"))
    if local.hour * 60 + local.minute < hh * 60 + mm - 30:
        return dict(out, ok=False, why="too early")
    ok, why = pushtable.check("lookahead", counted(hist, mode), now, root, cfg, appstate=appstate)
    return dict(out, ok=ok, why=why, line=" ".join(lookahead_lines(now, root, rec)))


# ---------------------------------------------------------------- records


def _path(root: Path, push: dict) -> Path:
    sub = "shadow" if push["mode"] == "shadow" else ""
    return root / acfg()["state_dir"] / sub / f"{push['alert_id']}.json"


def record(push: dict, run: str, now: datetime, root: Path, do_commit: bool) -> tuple[int, str]:
    if not push.get("ok"):
        return NOTHING, f"NO PUSH: {push.get('why')}"
    path = _path(root, push)
    if path.exists():
        return NOTHING, f"NO PUSH: {push['alert_id']} already recorded"
    rec = {k: v for k, v in push.items() if k not in ("ok", "why")}
    rec["run_id"] = run
    if push["mode"] == "shadow":
        rec.update({"status": "shadow", "shadow_utc": cards.utc_text(now)})
    else:
        rec.update({"status": "sending", "sending_utc": cards.utc_text(now)})
    cards.write_json(path, rec)
    if do_commit:
        from bb import alert
        if not alert._commit(root, path, f"Alert {push['alert_id']} {rec['status']} ({run})", acfg(), run, run):
            path.unlink(missing_ok=True)
            return FAILED, f"NO PUSH: could not commit {path.relative_to(root)}"
    return SENT, ("SHADOW: " if push["mode"] == "shadow" else "PUSH: ") + push["line"]


def done(run: str, aid: str, result: str, now: datetime, root: Path, do_commit: bool = True) -> tuple[int, str]:
    from bb import alert
    return alert.done(run, aid, result, now, root, do_commit)


def _appstate(root: Path) -> dict | None:
    p = root / "out" / "appstate.json"
    try:
        return json.loads(p.read_text()) if p.exists() else None
    except ValueError:
        return None


LOOKAHEAD_DIR = "ops/runs/lookahead"


def lookahead_state(run: str, now: datetime, root: Path, code: int, msg: str, do_commit: bool) -> Path:
    """"""
    local = now.astimezone(TZ)
    path = root / LOOKAHEAD_DIR / f"{run}.json"
    cards.write_json(path, {"schema": "lookahead.v1", "run": run, "slot": f"dl-{local:%Y%m%d}", "step": "done",
                            "status": "failed" if code == FAILED else "ok", "result": msg[:200],
                            "finished_utc": cards.utc_text(now)})
    if do_commit:
        from bb import alert
        alert._commit(root, path, f"Look-ahead {run}: {msg[:60]}", acfg(), run, run)
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.watchpush", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("decide", "lookahead"):
        s = sub.add_parser(name)
        s.add_argument("--run", required=True)
        s.add_argument("--screen")
        s.add_argument("--at")
        s.add_argument("--root")
        s.add_argument("--no-commit", action="store_true")
        if name == "lookahead":
            s.add_argument("--taps", choices=("listed", "failed"), help="the app's taps were listed (bb.pushtaps)")
    dn = sub.add_parser("done")
    dn.add_argument("--run", required=True)
    dn.add_argument("--alert", required=True)
    dn.add_argument("--result", choices=("sent", "failed"), required=True)
    dn.add_argument("--root")
    dn.add_argument("--no-commit", action="store_true")
    a = ap.parse_args(argv)
    root = Path(a.root) if a.root else config.ROOT
    now = datetime.fromisoformat(a.at.replace("Z", "+00:00")) if getattr(a, "at", None) else datetime.now(timezone.utc)
    if a.cmd == "done":
        code, msg = done(a.run, a.alert, a.result, now, root, not a.no_commit)
        print(msg)
        return code
    if a.screen:
        rec = json.loads((watch.runs_dir(root) / f"{a.screen}.json").read_text())
    else:
        rec = watch.latest(root)
    hist = history(root)
    if a.cmd == "lookahead":
        from bb import pushtaps
        app = pushtaps.load(a.taps, root) if a.taps else _appstate(root)
        code, msg = record(lookahead(now, root, rec, hist, app), a.run, now, root, not a.no_commit)
        print(msg)
        lookahead_state(a.run, now, root, code, msg, not a.no_commit)
        return code
    if rec is None:
        print("NO PUSH: no screen record")
        return NOTHING
    prev = watch.latest(root, before=rec["run"])
    best = NOTHING
    for p in decide(rec, prev, hist, now, root, _appstate(root)):
        code, msg = record(p, a.run, now, root, not a.no_commit)
        print(msg)
        best = min(best, code) if code != NOTHING else best
        if code == FAILED:
            return FAILED
    return best


if __name__ == "__main__":
    sys.exit(main())
