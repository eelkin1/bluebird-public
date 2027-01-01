"""One morning push per plan, and one "it changed" push (step 4 Q2; next-phase addendum change 7)."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import cards, config, pushofficial, pushtable, pushwords, render, units
from bb.told import GROUP_VAR, group_line

TZ = ZoneInfo("America/New_York")
SENT = ("sent", "sending")
SNOW = "snow_depth_new"
def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _at(h: dict) -> datetime | None:
    s = h.get("sending_utc") or h.get("sent_utc")
    return _t(s) if s else None


def snow_number(card: dict, rec: dict) -> float | None:
    """The chance a snow card shows, on the app and the widget alike"""
    if card.get("group") not in ("snow", "snow_major") or card.get("rest_of_day"):
        return None
    rows = [r for r in rec.get("trip_days") or [] if r.get("place") == card["place"] and card["first"] <= str(r.get("date")) <= card["last"]]
    lo = max((float(r["snow_lo"]) for r in rows if r.get("snow_lo") is not None), default=None)
    if card["group"] == "snow" or lo is None:
        return lo if card["group"] == "snow" else None
    hi = max((float(r["snow_hi"]) for r in rows if r.get("snow_hi") is not None), default=card.get("p_max"))
    return None if hi is None else min(hi, lo)


def said_number(card: dict, rec: dict) -> float | None:
    """The chance a push says for a card"""
    if card.get("storm"):               # heavy rain: the whole storm's chance leads the card (JC-FL-5)
        return card["storm"]["odds"][0]["p"]
    p = snow_number(card, rec)
    return card.get("p_max") if p is None else p


def one_model(card: dict, rec: dict) -> str:
    """"""
    if card.get("storm"):               # one is a day's chance, the other the storm's: they don't disagree
        return ""
    p, said = card.get("p_max"), said_number(card, rec)
    if p is None or said is None or abs(p - said) * 100 < float(pcfg()["changed_points"]) - 1e-9:
        return ""
    return f"One model says {render.pct_text(p)}."


def _span(first: str, last: str, tz: ZoneInfo) -> dict:
    s = datetime.combine(date.fromisoformat(first), datetime.min.time(), tz)
    e = datetime.combine(date.fromisoformat(last) + timedelta(days=1), datetime.min.time(), tz)
    return {"start_utc": cards.utc_text(s), "end_utc": cards.utc_text(e), "tz": tz.key}


def card_event(card: dict, rec: dict) -> dict:
    """A Standing Watch card as a framed event: place, days, variable and line."""
    p = next((p for p in rec.get("places", []) if p["id"] == card["place"]), {})
    var, op = GROUP_VAR.get(card["group"], (None, None))
    ev = {"place": {"name": p.get("name") or "", "lat": p.get("lat"), "lon": p.get("lon")},
          "window": _span(card["first"], card["last"], TZ), "variable": var, "wording": ""}
    if var:
        ev["threshold"] = {"op": op, "value": group_line(card["group"])}
    return ev


def in_plan(card: dict, rec: dict) -> dict | None:
    """The plan place a card is at, when its days touch the plan's own days; None for home or for other days there."""
    p = next((p for p in rec.get("places", []) if p["id"] == card["place"]), None)
    if not p or not p.get("plan_type") or not p.get("from"):
        return None
    return p if card["first"] <= (p.get("to_date") or p["from"]) and card["last"] >= p["from"] else None


def gone_by(card: dict, rec: dict) -> bool:
    """Weather at a trip's place after the trip"""
    p = next((p for p in rec.get("places", []) if p["id"] == card["place"]), {})
    return not p.get("here") and p.get("plan_type") == "trip" and bool(p.get("to_date")) and card["first"] > p["to_date"]


def elsewhere(card: dict, rec: dict) -> str | None:
    """"""
    p = next((p for p in rec.get("places", []) if p["id"] == card["place"]), {})
    gone, d, last = p.get("away") or {}, date.fromisoformat(max(card["first"], rec.get("local_date") or card["first"])), date.fromisoformat(card["last"])
    towns = []
    while d <= last:
        if d.isoformat() not in gone:
            return None
        towns.append(gone[d.isoformat()])
        d += timedelta(days=1)
    return " and ".join(dict.fromkeys(towns)) or None




def event_note(ev: dict, p: float | None) -> dict:
    """"""
    th, pl, w = ev.get("threshold") or {}, ev.get("place") or {}, ev.get("window") or {}
    return {"variable": ev.get("variable"), "op": th.get("op"), "value": th.get("value"), "lat": pl.get("lat"),
            "lon": pl.get("lon"), "start_utc": w.get("start_utc"), "end_utc": w.get("end_utc"), "p": p}


def today_pushes(hist: list[dict], now: datetime) -> list[dict]:
    day = now.astimezone(TZ).date()
    return [h for h in hist if h.get("status") in SENT and _at(h) and _at(h).astimezone(TZ).date() == day]


def told_today(card: dict, rec: dict, hist: list[dict], now: datetime, p: float | None = None) -> bool:
    """A push today already said this hazard's own line (or a worse one) here for these days, at a chance no more than
    `changed_points` below the card's (`p`, else its p_max). An NWS product is always news of its own."""
    p = card.get("p_max") if p is None else p
    pts = float(pcfg()["changed_points"]) / 100 - 1e-9
    if card.get("official"):
        return False
    ev = card_event(card, rec)
    if not ev.get("threshold") or ev["place"]["lat"] is None:
        return False
    v, low = ev["threshold"]["value"], ev["threshold"]["op"].startswith("<")
    for h in today_pushes(hist, now):
        for n in h.get("events") or []:
            if n.get("p") is None or n.get("variable") != ev["variable"] or n.get("lat") is None or n.get("value") is None:
                continue
            if p is not None and p - n["p"] >= pts:
                continue
            near = abs(n["lat"] - ev["place"]["lat"]) < 0.25 and abs(n["lon"] - ev["place"]["lon"]) < 0.35
            same = str(n.get("op", ">=")).startswith("<") == low
            hard = n["value"] <= v + 1e-6 if low else n["value"] >= v - 1e-6
            if near and same and hard and n["start_utc"] < ev["window"]["end_utc"] and ev["window"]["start_utc"] < n["end_utc"]:
                return True
    return False


def covered(hist: list[dict], now: datetime, root: Path) -> set[str]:
    """The plans a push today already spoke for"""
    out = set()
    for h in today_pushes(hist, now):
        pid = h.get("plan_id")
        if not pid and h.get("kind") == "briefing_ready" and h.get("case"):
            try:
                pid = json.loads((root / "cases" / str(h["case"]) / "question.json").read_text()).get("plan_id")
            except (OSError, ValueError):
                pid = None
        if pid and h.get("p") is not None:
            out.add(pid)
    return out


def briefed_here(place: dict, hist: list[dict], now: datetime, root: Path) -> bool:
    """"""
    from bb import answers
    today = now.astimezone(TZ).date()
    if place.get("lat") is None or str(place.get("to_date") or place.get("from")) != today.isoformat():
        return False
    km = float(config.load("near")["same_town_km"])
    for h in today_pushes(hist, now):
        if h.get("kind") != "briefing_ready" or not h.get("case"):
            continue
        try:
            q = json.loads((root / "cases" / str(h["case"]) / "question.json").read_text())
            if q.get("plan_id") and any(answers._km(place["lat"], place["lon"], e["place"]["lat"], e["place"]["lon"]) <= km
                                        and _t(e["window"]["start_utc"]).astimezone(TZ).date() == today for e in q["events"]):
                return True
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return False


def plan_told(hist: list[dict], plan_id: str) -> list[dict]:
    """Pushes that gave this plan's own number, oldest first."""
    return sorted((h for h in hist if h.get("plan_id") == plan_id and h.get("status") in SENT and h.get("p") is not None
                   and _at(h)), key=_at)


def before(hist: list[dict], plan_id: str | None, ev: dict, now: datetime) -> dict | None:
    """{p, at_utc}"""
    for h in reversed(plan_told(hist, plan_id) if plan_id else []):
        n = h.get("lead_event") or {}
        if n.get("variable") == ev.get("variable") and n.get("value") == (ev.get("threshold") or {}).get("value") \
                and _at(h).astimezone(TZ).date() < now.astimezone(TZ).date():
            return {"p": h["p"], "at_utc": cards.utc_text(_at(h))}
    return None


# ---------------------------------------------------------------- the hourly numbers


def stay(rec: dict | None, plan_id: str) -> dict | None:
    r = next((r for r in (rec or {}).get("trip_days") or [] if r.get("date") == "stay" and r.get("place") == plan_id), None)
    return r if r and r.get("snow_lo") is not None else None


def inputs_of(row: dict) -> str:
    """Which model runs a stay row was counted from: run times, or the votes themselves in older records."""
    return json.dumps(row.get("runs") or row.get("votes") or row.get("snow_lo"), sort_keys=True)


def starts(row: dict | None) -> str | None:
    """The likely start of the snow, from the members' own timing."""
    from bb import answers
    if not row:
        return None
    a = answers.from_stay_row(row, "")
    w = ((a or {}).get("headline") or {}).get("window") or {}
    return w.get("likely_utc")


def inch(row: dict | None, now: datetime) -> dict | None:
    """When a plan's snow reaches an inch, and what has fallen or is still ahead (dots.inch_pooled)."""
    from bb import dots
    try:
        return dots.inch_pooled((row or {}).get("timing"), now)
    except (KeyError, ValueError, TypeError, IndexError):
        return None


def newest_row(plan_id: str | None, now: datetime, root: Path) -> dict | None:
    """The plan's newest recorded stay row, no more than 12 hours old."""
    rows = series(plan_id, now, root, hours=12) if plan_id else []
    return rows[-1][1] if rows else None


def plan_starts(plan_id: str | None, now: datetime, root: Path) -> str | None:
    """The likely start in the plan's newest recorded numbers."""
    return starts(newest_row(plan_id, now, root))


def series(plan_id: str, now: datetime, root: Path, hours: float = 48) -> list[tuple[datetime, dict]]:
    """Every stay row recorded for a plan in the last `hours`, oldest first (hourly and 7:12 am records)."""
    w = config.load("tripwires")["watch"]
    out = []
    since = now - timedelta(hours=hours)
    for folder in (w["refresh"]["out_dir"], w["out_dir"]):
        d = root / folder
        for f in sorted(d.glob("*.json")) if d.is_dir() else []:
            try:
                at = datetime.strptime(f.stem[1:], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if since <= at <= now:
                row = stay(json.loads(f.read_text()), plan_id)
                if row:
                    out.append((at, row))
    return sorted(out, key=lambda x: x[0])


def newest(now: datetime, root: Path, carry_h: float = 0) -> dict | None:
    """The newest record of today with trip numbers, hourly or 7:12 am. Until today has one, last evening's counts if it is
    no more than `carry_h` hours old (a run that starts before midnight and ends after it)."""
    w = config.load("tripwires")["watch"]
    files = [f for folder in (w["refresh"]["out_dir"], w["out_dir"]) for f in (root / folder).glob("*.json") if f.stem[1:] <= now.strftime("%Y%m%dT%H%M%SZ")]
    day = now.astimezone(TZ).date().isoformat()
    carry = (now - timedelta(hours=carry_h)).strftime("%Y%m%dT%H%M%SZ")
    for f in sorted(files, key=lambda f: f.stem[1:], reverse=True)[:12]:
        rec = json.loads(f.read_text())
        fresh = rec.get("local_date") == day or (carry_h and f.stem[1:] >= carry)
        if rec.get("trip_days") and fresh:
            return rec
    return None


# ---------------------------------------------------------------- the morning push


def active_plans(rec: dict, now: datetime) -> list[dict]:
    """"""
    td = config.load("tripwires")["watch"].get("trip_daily") or {}
    today = now.astimezone(TZ).date()
    out = []
    for p in rec.get("places", []):
        if not p.get("from") or p.get("covered_by") or not any(r["place"] == p["id"] for r in rec.get("trip_days") or []):
            continue
        a, b = date.fromisoformat(p["from"]), date.fromisoformat(p.get("to_date") or p["from"])
        if a - timedelta(days=int(td.get("lead_days", 5))) <= today <= b:
            out.append(p)
    return out


def desk_working(plan_id: str, now: datetime, root: Path) -> bool:
    """This morning's briefing is about this plan and may still push: its case is framed, and it is before the time
    the plan's push stops waiting for it (watch.push.plan_fallback_after)."""
    from bb import morningbrief
    try:
        q = json.loads((root / "cases" / morningbrief.case_id(now) / "question.json").read_text())
    except (OSError, ValueError):
        return False
    hh, mm = (int(x) for x in str(pcfg()["plan_fallback_after"]).split(":"))
    loc = now.astimezone(TZ)
    return q.get("plan_id") == plan_id and (loc.hour, loc.minute) < (hh, mm)


def _also(card: dict, rec: dict, now: datetime) -> str:
    """'Also hard cold ...': one Heads-up inside its plan's push."""
    from bb import watchpush as wp
    ev = card_event(card, rec)
    span = pushwords.when(ev["window"]["start_utc"], ev["window"]["end_utc"], now, TZ.key)
    if card.get("p_max") is None:
        return f"Also {card.get('official') or wp.WHAT.get(card['group'], card['group']).lower()}, {span}."
    what = pushwords.phrase(ev) if ev.get("threshold") else wp.WHAT.get(card["group"], card["group"]).lower()
    return f"Also {pushwords.chance(what, said_number(card, rec))}, {span}."


def general_events(place: dict, rec: dict) -> list[tuple[dict, float | None]]:
    """"""
    a, b, best = place["from"], place.get("to_date") or place["from"], {}
    for w in rec.get("wires") or []:
        g = w.get("group")
        if w.get("place") != place["id"] or g not in GROUP_VAR or w.get("p") is None or not a <= str(w.get("date")) <= b:
            continue
        card = {"place": place["id"], "group": g, "first": w["date"], "last": w["date"], "p_max": w["p"]}
        p = said_number(card, rec)
        if g not in best or p > best[g][1]:
            best[g] = (card_event(card, rec), p)
    return sorted(best.values(), key=lambda x: -x[1])


def _unnamed(riders: list[dict], out: list[dict] | None) -> list[dict]:
    """The riders still to be said"""
    names = {g["name"] for g in out or []}
    return [r for r in riders if r.get("p_max") is not None or r.get("official") not in names]


def _rode(card: dict, rec: dict, now: datetime, line: str) -> bool:
    return _also(card, rec, now) in line or (card.get("p_max") is None and bool(card.get("official")) and card["official"] in line)


def trip_events(place: dict, rec: dict) -> list[tuple[dict, float | None]]:
    """A snow trip's own questions with the models' numbers: 1 in and 4 in of snow over the stay."""
    rows = [r for r in rec.get("trip_days") or [] if r["place"] == place["id"]]
    row = next((r for r in rows if r.get("date") == "stay"), None)
    if row is None:                               # an older record with no whole stay: the largest day
        got = [r for r in rows if r.get("snow_lo") is not None]
        row = max(got, key=lambda r: r["snow_lo"]) if got else {}
    w = row.get("window")
    win = {"start_utc": w[0], "end_utc": w[1], "tz": TZ.key} if w else \
        _span(place["from"], place.get("to_date") or place["from"], TZ)
    base = {"place": {"name": place.get("name") or "", "lat": place.get("lat"), "lon": place.get("lon")}, "window": win,
            "variable": SNOW, "wording": ""}
    return [(base | {"threshold": {"op": ">=", "value": group_line(g)}}, row.get(k))
            for g, k in (("snow", "snow_lo"), ("snow_major", "snow_hi"))]


def _there(place: dict, now: datetime) -> bool:
    """The trip began on an earlier day"""
    return str(place.get("from") or "9") < now.astimezone(TZ).date().isoformat()


def plan_line(place: dict, rec: dict, hist: list[dict], now: datetime, riders: list[dict] = (), snowy: bool = True) -> dict | None:
    """The models' push for a plan"""
    if not snowy:
        return _general_line(place, rec, hist, now, riders)
    evs = trip_events(place, rec)
    row, out = stay(rec, place["id"]), pushofficial.standing(evs, now)
    c = pushwords.call(evs, now, place.get("plan_type") or "trip", starts_utc=starts(row),
                       before=before(hist, place["id"], evs[0][0], now),
                       fallen=inch(row, now), official=out,
                       also=[_also(r, rec, now) for r in _unnamed(riders, out) if r["group"] not in ("snow", "snow_major")], there=_there(place, now))
    if c is None:
        return None
    days = [r for r in rec["trip_days"] if r["place"] == place["id"] and r.get("date") != "stay"
            and r.get("snow_lo") is not None and r["date"] >= now.astimezone(TZ).date().isoformat()]
    line = c["line"]
    if len(days) > 1:
        line = pushwords.fit([line], ["By day: " + ", ".join(
            f"{date.fromisoformat(r['date']):%a} {render.pct_text(r['snow_lo'])}" for r in days) + "."])
    major = next((r for r in riders if r["group"] == "snow_major"), None)
    if major and "4 inches or more" not in line:
        line = pushwords.fit([line], [_also(major, rec, now)])
    # the plan's own number covers its 1 in snow case; any other Heads-up only rides when its words fitted
    rode = [r for r in riders if r["group"] == "snow" or _rode(r, rec, now, line)
            or (r["group"] == "snow_major" and "4 inches or more" in line)]
    return {"line": line, "p": evs[0][1], "lead_event": event_note(*evs[0]), "likely_utc": starts(row),
            "news": bool(c["act"] or out), "inch_utc": (inch(row, now) or {}).get("likely_utc"), "events": [event_note(*evs[i]) for i in c["said"] if i < len(evs)] + [event_note(card_event(r, rec), r.get("p_max")) for r in rode],
            "rode": [r["id"] for r in rode]}


def likeliest(evs: list[tuple[dict, float | None]], place_id: str | None, rec: dict | None) -> dict[int, date]:
    """{index: the day} for each event whose chance the watch puts on one day of its window: no other day has half as much."""
    out = {}
    for i, (e, p) in enumerate(evs):
        g = next((g for g, (v, _) in GROUP_VAR.items() if v == e.get("variable") and e.get("threshold")
                  and abs(group_line(g) - e["threshold"]["value"]) < 1e-3), None)
        w = e.get("window") or {}
        if p is None or g is None or e.get("statistic") == "total" or not (w.get("start_utc") and w.get("end_utc")):
            continue                              # a total builds up over the days
        a, b = (_t(w[k]).astimezone(TZ).date().isoformat() for k in ("start_utc", "end_utc"))
        got = sorted(((float(r["p"]), str(r["date"])) for r in (rec or {}).get("wires") or [] if r.get("place") == place_id and r.get("group") == g
                      and r.get("p") is not None and a <= str(r.get("date")) <= b), reverse=True)
        if len(got) > 1 and not render.word(render.display_pct(got[0][0])) == "almost no chance" and got[1][0] <= got[0][0] / 2:
            out[i] = date.fromisoformat(got[0][1])
    return out


def rain_only(ev: dict, place_id: str | None, rec: dict | None) -> dict:
    """'Rain or melted snow' is rain when the plan's own snow chance shows as 0%."""
    row = stay(rec, place_id) if place_id else None
    if row is None or ev.get("variable") != "precip_amount" or render.display_pct(row["snow_lo"]) > 0:
        return ev
    return {**ev, "wording": re.sub(r" or (?:melted )?snow\b", "", ev.get("wording") or "")}


def _quiet_line(place: dict, rec: dict, now: datetime, out: list[dict] | None) -> str | None:
    """"""
    name, today = pushwords.place(place.get("name")), now.astimezone(TZ).date()
    end = date.fromisoformat(place.get("to_date") or place["from"])
    room = lambda s: int(pushwords.cfg()["max_chars"]) - len(s) - 1  # noqa: E731
    if out:
        return f"{name}: " + pushofficial.fitted(out, name, room(name))
    if end > today:
        return f"{name}: nothing rough expected through {pushwords.day(end)}." + ("" if out is None else " No need to change your plan.")
    nxt = (today + timedelta(days=1)).isoformat()
    evs = general_events({**place, "from": nxt, "to_date": nxt}, rec)
    after = pushofficial.standing(evs, now) if evs else None
    head = f"{name}: nothing rough today, but the weather turns tomorrow."
    likely = [pushwords._cap(pushwords.chance(pushwords.phrase(e), p)) + "." for e, p in evs[:1] if not pushwords.unlikely(p)]
    if not after and not likely:
        return None
    return pushwords.fit([head, *likely], [pushofficial.fitted(after, name, room(" ".join([head, *likely]))) if after else None])


def _general_line(place: dict, rec: dict, hist: list[dict], now: datetime, riders: list[dict]) -> dict | None:
    evs = general_events(place, rec)
    said = {(e["variable"], e["threshold"]["value"]) for e, _ in evs}
    also = [r for r in riders if r.get("p_max") is None or (card_event(r, rec).get("variable"), group_line(r["group"])) not in said]
    out = pushofficial.standing(evs, now) if evs else None
    c = pushwords.call(evs, now, place.get("plan_type") or "trip", before=before(hist, place["id"], evs[0][0], now) if evs else None,
                       official=out, also=[_also(r, rec, now) for r in _unnamed(also, out)], there=_there(place, now)) if evs else None
    if c is None:
        return None
    lead, notes = evs[c["lead"]], [event_note(*evs[i]) for i in c["said"]]
    if not also and render.word(render.display_pct(max(p for _, p in evs))) == "almost no chance":
        line = _quiet_line(place, rec, now, out)
        if line is None:
            return None
        c, notes = {**c, "line": line}, []
    told = {(n["variable"], n["value"]) for n in notes}
    rode = [r for r in riders if _rode(r, rec, now, c["line"]) or (GROUP_VAR.get(r["group"], ("",))[0], group_line(r["group"])) in told]
    return {"line": c["line"], "p": lead[1], "lead_event": event_note(*lead), "likely_utc": None, "inch_utc": None,
            "news": bool(c["act"] or out), "events": notes + [event_note(card_event(r, rec), r.get("p_max")) for r in rode if r in also], "rode": [r["id"] for r in rode]}


def morning(rec: dict, hist: list[dict], now: datetime, root: Path, heads: list[dict] = ()) -> list[dict]:
    """The plan pushes due now, not yet checked against the push table: [{kind, case, plan_id, line, ...}]. `heads`:
    the Heads-up cards that have not been pushed; the ones at a plan's place ride in its push."""
    out = []
    from bb import plans, wants
    reg = plans.read_registry(root)
    done = covered(hist, now, root)
    for p in active_plans(rec, now):
        if p["id"] in done or desk_working(p["id"], now, root):
            continue
        mine = [h for h in heads if h["place"] == p["id"] and in_plan(h, rec)]
        c = plan_line(p, rec, hist, now, mine,
                      snowy=p["id"] not in reg or wants.wants_snow(reg[p["id"]], now))
        if c and not c.pop("news") and not mine and briefed_here(p, hist, now, root):
            continue
        if c:
            out.append({"kind": "trip_daily", "case": f"trip-{p['id']}", "plan_id": p["id"],
                        "group": "snow" if c["p"] is not None and c["p"] >= 0.5 and c["lead_event"]["variable"] == SNOW else "trip",      # the storm reserve
                        "screen": rec["run"], **c})
    return out


# ---------------------------------------------------------------- it changed


def pcfg() -> dict:
    return config.load("tripwires")["watch"]["push"]


def _told_p(last: dict, group: str) -> float | None:
    """The number a push gave for 1 in or 4 in of snow; None when its words didn't say."""
    if group == "snow":
        return last["p"]
    return next((e["p"] for e in last.get("events") or [] if e.get("variable") == SNOW and e.get("p") is not None
                 and abs((e.get("value") or 0) - group_line(group)) < 1e-6), None)


def _newer(base: dict, cur: dict) -> list[str]:
    """The ensembles with a newer run than at the last push; older records without run times: whose votes differ."""
    key = "runs" if base.get("runs") and cur.get("runs") else "votes"
    x, y = base.get(key) or {}, cur.get(key) or {}
    return [f for f in y if x.get(f) != y[f]]


def _agree(base: dict, cur: dict, key: str, way: int) -> bool:
    """"""
    least = float(pcfg()["changed_family_points"]) / 100 - 1e-9
    va, vb = base.get("votes") or {}, cur.get("votes") or {}
    moved = [f for f in _newer(base, cur) if (va.get(f) or {}).get(key) is not None and (vb.get(f) or {}).get(key) is not None
             and (vb[f][key] - va[f][key]) * way >= least]
    return len(moved) >= 2


def change(rows: list[tuple[datetime, dict]], last: dict, now: datetime) -> dict | None:
    """The move since the last push, when it is real: {group (snow or snow_major), p, was, start_utc, why}. `rows`: the
    plan's recorded numbers, oldest first; `last`: the push {p, events, likely_utc, sending_utc}."""
    sent = _at(last)
    then = [r for at, r in rows if at <= sent]
    since = [r for at, r in rows if at > sent]
    if not then or not since:
        return None
    base, cur = then[-1], since[-1]
    other = [r for r in since if inputs_of(r) != inputs_of(cur)]
    if inputs_of(cur) == inputs_of(base) or not other:
        return None
    held = other[-1]
    if any(set(r.get("families") or []) != set(cur.get("families") or []) for r in (base, held)):
        return None
    line = float(pcfg()["changed_points"]) / 100 - 1e-9

    def moved(group: str, key: str) -> bool:
        told = _told_p(last, group)

        def far(r: dict) -> int:
            if r.get(key) is None or base.get(key) is None:
                return 0
            a = r[key] - base[key]
            b = a if told is None else r[key] - told
            return (1 if a > 0 else -1) if min(abs(a), abs(b)) >= line and a * b > 0 else 0
        return bool(far(cur)) and far(cur) == far(held) and _agree(base, cur, key, far(cur))
    down = pushwords.inch_down(inch(cur, now))          # an inch already down is not a change to plan for
    one, major = not down and moved("snow", "snow_lo"), moved("snow_major", "snow_hi")
    act = float(config.load("preferences")["act_at"]["trip"])
    group = "snow_major" if major and (not one or max(cur["snow_hi"], base["snow_hi"]) >= act) else "snow"
    was = _told_p(last, group)
    out = {"group": group, "p": cur["snow_hi" if group == "snow_major" else "snow_lo"], "start_utc": starts(cur),
           "was": was if was is not None else base.get("snow_hi"), "why": ["odds"] if one or major else []}
    # the time half the members reach an inch, not their first flurry (N1): logged until recorded storms show how much
    # it moves by itself
    begun, new, mid = last.get("inch_utc"), (inch(cur, now) or {}).get("likely_utc"), (inch(held, now) or {}).get("likely_utc")
    out["inch_utc"] = new
    if begun and new and mid and min(last["p"], cur["snow_lo"]) >= float(pcfg()["changed_timing_min_p"]) and _t(new) > now \
            and len(_newer(base, cur)) >= 2:
        h1, h2 = ((_t(x) - _t(begun)).total_seconds() / 3600 for x in (new, mid))
        if min(abs(h1), abs(h2)) >= float(pcfg()["changed_hours"]) - 1e-9 and h1 * h2 > 0:
            out["why"].append("timing")
    return out if out["why"] else None


def changed(rec: dict, hist: list[dict], now: datetime, root: Path) -> list[dict]:
    """The "it changed" pushes due now, not yet checked against the push table. `log_only`: a move in timing alone,
    recorded and not sent while `changed_timing` is log."""
    out = []
    from bb import plans, wants
    reg = plans.read_registry(root)
    quiet_timing = pcfg()["changed_timing"] != "push"
    for p in active_plans(rec, now):
        told = [h for h in plan_told(hist, p["id"]) if (h.get("lead_event") or {}).get("variable") == SNOW
                and abs((h["lead_event"].get("value") or 0) - group_line("snow")) < 1e-6]
        if p["id"] in reg and not wants.wants_snow(reg[p["id"]], now):
            continue
        if not told or _at(told[-1]).astimezone(TZ).date() != now.astimezone(TZ).date():
            continue                              # the morning push comes first
        c = change(series(p["id"], now, root), told[-1], now)
        if c is None:
            continue
        log_only = quiet_timing and c["why"] == ["timing"]
        said = c | {"why": ["odds"]} if quiet_timing and "odds" in c["why"] else c
        line = changed_line(p, rec, told[-1], said, now)
        evs = trip_events(p, rec)
        lead = evs[1][0] if c["group"] == "snow_major" else evs[0][0]
        notes = [event_note(lead, c["p"])]
        if c["group"] == "snow_major" and _inch(evs) in line:
            notes.append(event_note(*evs[0]))
        out.append({"kind": "sw_changed", "case": f"trip-{p['id']}", "plan_id": p["id"], "group": c["group"], "line": line,
                    "p": c["p"], "likely_utc": c["start_utc"], "inch_utc": c["inch_utc"], "lead_event": notes[0], "events": notes,
                    "why_changed": c["why"], "screen": rec["run"]} | ({"log_only": True} if log_only else {}))
    return out


def _inch(evs: list[tuple[dict, float | None]]) -> str:
    return pushwords._cap(pushwords.chance(pushwords.phrase(evs[0][0]), evs[0][1])) + "."


def changed_line(place: dict, rec: dict, last: dict, c: dict, now: datetime) -> str:
    """"""
    evs = trip_events(place, rec)
    at = 1 if c.get("group") == "snow_major" else 0
    evs[at] = (evs[at][0], c["p"])
    from bb import skeleton
    a = skeleton.advice(evs, place.get("plan_type") or "trip")
    out = pushofficial.standing(evs, now)
    if not a["act"] and (out is None or out):     # never "no need to change your plan" beside one, or not knowing
        a = {**a, "do": ""}
    name, what, ago = pushwords.place(place.get("name")), pushwords.phrase(evs[at][0]), pushwords.ago(cards.utc_text(_at(last)), now)
    d, was = render.display_pct(c["p"]), render.pct_text(c.get("was", last["p"]))
    if "odds" in c["why"]:
        head = f"{name}: {what} now {render.word(d)} ({d}%), was {was} {ago}."
        if render.word(d) in ("almost no chance", "roughly even odds"):
            head = f"{name}: now {render.word(d)} of {what} ({d}%), was {was} {ago}."
    else:
        head = f"{name}: the timing moved. {what[:1].upper() + what[1:]} still at {d}%."
    timing = None
    if c.get("start_utc") and _t(c["start_utc"]) > now and c["p"] >= 0.35:
        timing = f"Likely starting {pushwords.clock(c['start_utc'])}."
    if "timing" in c["why"]:
        timing = f"Likely there by {pushwords.clock(c['inch_utc'])}, was {pushwords.clock(last['inch_utc'])}."
        return pushwords.fit([head, timing, pushofficial.fitted(out, name, int(pushwords.cfg()["max_chars"]) - len(head) - len(a["do"]) - 2), a["do"]], [])
    return pushwords.fit([head, pushofficial.fitted(out, name, int(pushwords.cfg()["max_chars"]) - len(head) - len(a["do"]) - 2), a["do"]], [_inch(evs) if at and evs[0][1] is not None else None, timing])
