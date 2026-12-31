"""Now tab cards for the Standing Watch (Product Document sections 18 and 22; level 4.5 segment 8).

One morning screen (`bb.watch`) becomes these cards, all written by the morning slot:

Numbers stay SI in the payload (`probability` 0-1); the `why` text is rendered here by code (°F, mph
only at render). Cards expire at the next morning slot plus the footer grace.

    python -m bb.watchcards batch --screen RUN --slot SLOT [--batch out/watch_batch.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from bb import cards, config, lastgood, planpush, render, rivers, units, watch, watchpush

HIDE_CLOSED_H = 24


def _next_morning(now: datetime) -> datetime:
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("America/New_York")
    local = now.astimezone(tz)
    nxt = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), tz).replace(hour=7, minute=12)
    grace = int(config.load("dispatch")["footer_grace_minutes"])
    return (nxt + timedelta(minutes=grace)).astimezone(timezone.utc)


def _card(card_id: str, slot: str, now: datetime, payload: dict, runs: list[dict] | None = None,
          version: str | None = None) -> dict:
    return cards.validate_card({
        "card_id": card_id, "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(_next_morning(now)), "desk_version": version or cards.desk_version(),
        "writer": slot, "model_runs": runs or [], "payload": payload})


def chance_of(group: str, place: str) -> str | None:
    """"""
    hz = config.load("tripwires")["hazards"]
    if group == "wind":
        return f"gusts over {units.render(hz['wind']['event_gust_ms'], 'speed', 0)}"
    if group in ("snow", "snow_major"):
        m = hz[group]["event_m"].get(place, hz[group]["event_m"].get("krdu"))
        return f"{units.render(m, 'length', 0)} or more of snow" if m else "snow"
    if group == "cold":
        return f"a low of {units.render(hz['cold']['event_min_k'], 'temperature', 0)} or colder"
    if group == "rain":
        return f"{units.render(hz['rain']['event_24h_m'], 'length', 0)} or more of rain in a day"
    if group == "ice":
        return "freezing rain"
    if group == "ice_hi":
        return "a glaze of ice (0.1 in or more)"
    return None


SOURCE = {"gefs": "the American ensemble", "nbm": "the National Blend"}


def card_chance_of(c: dict) -> str | None:
    """The same words for a case, saying so when its number covers only what is left of today."""
    of = chance_of(c["group"], c["place"])
    return f"{of} in the rest of today" if of and c.get("rest_of_day") else of


def tested_words(p: dict | None, group: str = "snow") -> str:
    """What was tested at a place: its line, or (level D2, once on) the snow chances themselves, at towns across the country."""
    from bb import snowlive
    p = p or {}
    if p.get("line_place") is not None:
        return "Tested place."
    if group in ("snow", "snow_major") and p.get("lat") is not None and snowlive.on("ecmwf", p["lat"], p["lon"]):
        return "Snow chances tested at towns across the country."
    return "Line not tested here."


def storm_of(c: dict) -> str:
    """What a heavy-rain card's own number is a chance of, when it covers the whole storm."""
    return f"{units.render(c['storm']['odds'][0]['m'], 'length', 0)} or more of rain in all, {watchpush.storm_when(c)}"


CENTRE = {"noaa": "American", "ecmwf": "European", "canada": "Canadian"}


def storm_words(c: dict) -> str:
    """'Chance of 2 in or more of rain in all, Thu-Fri: 90%. 3 in or more: 30%. The American and European models' average, ...'"""
    s = c["storm"]
    first, *more = s["odds"]
    *some, end = [CENTRE.get(f, f) for f in s.get("used") or sorted(s["votes"])]
    whose = f"{', '.join(some)} and {end} models' average"
    n = config.load("tripwires")["watch"]["rain_storm"]["tested"]["forecasts"]
    how = f"which held up on {n} past forecasts" if s.get("tested") else "not tested for a case like this"
    return (f"Chance of {storm_of(c)}: {render.pct_text(first['p'])}."
            + "".join(f" {units.render(x['m'], 'length', 0)} or more: {render.pct_text(x['p'])}." for x in more)
            + f" That's the {whose}, {how}."
            + (" It counts the rain these models say has already fallen." if s.get("first", c["first"]) < c["first"] else ""))


def _watch_alone(c: dict) -> bool:
    """"""
    return bool(c.get("storm") and c.get("official") and c.get("p_max") is None
                and render.word(render.display_pct(c["storm"]["odds"][0]["p"])) in ("almost no chance", "very unlikely", "unlikely"))


def case_text(c: dict, rec: dict, today: date) -> tuple[str, str]:
    what = watchpush.WHAT.get(c["group"], c["group"])
    title = f"{'Heads-up' if c['level'] == 'heads_up' else 'Watching'}: {what.lower()} {watchpush.place_words(c, rec)} " \
            f"{watchpush._when(c['first'], c['last'])}"
    alone = _watch_alone(c)
    if alone:
        title = f"Heads-up: {c['official']} {watchpush.place_words(c, rec)} {watchpush._when(c['first'], c['last'])}"
    of = card_chance_of(c)
    one = planpush.snow_number(c, rec)      # the number every screen shows; p_max is the single source that opened the case
    if one is not None and of and c.get("p_max") is not None:
        shown, top = render.pct_text(one), render.pct_text(c["p_max"])
        why = f"Highest chance of {of}: {shown}."
        if c.get("below_line"):
            why += " It has dropped below the watch line since the 7:12 am check; that check decides whether it closes."
        elif shown != top:
            why += f" It's on watch because {SOURCE.get(c.get('source'), 'one model')} alone says {top}."
    elif c.get("below_line"):   # hourly refresh: a morning case whose odds fell below its line stays open until 7:12 am
        now_p = render.pct_text(c['p_max']) if c.get("p_max") is not None else "no longer in the newest runs"
        why = (f"Highest chance of {of} now: {now_p}" if of and c.get("p_max") is not None else
               f"{(c['why'][:1].upper() + c['why'][1:]) if c.get('why') else 'This case'}: {now_p}") + \
            ", below the watch line since the 7:12 am check; that check decides whether it closes."
    elif of and c.get("p_max") is not None:
        why = f"Highest chance of {of}: {render.pct_text(c['p_max'])}."
    else:
        why = c["why"][:1].upper() + c["why"][1:] + "."
    if c.get("reads_low"):
        why += " The National Blend tends to read low for wind away from airports."
        if c.get("airport_words"):
            why += f" {c['airport_words']}."
    if c.get("more"):
        m, low = c["more"], config.load("tripwires")["watch"]["rain_more"]["say_from"]
        why += f" Chance of {units.render(m['event_m'], 'length', 0)} or more in a day: " + (render.pct_text(m["p"]) if m["p"] >= low else f"under {render.pct_text(low)}") + "."
    if c.get("storm"):       # the whole storm leads; what opened the case, and the day's chances, follow
        why = f"This is here for the {c['official']}, not for the chance of more heavy rain. {storm_words(c)}" if alone else f"{storm_words(c)} {why}"
    if c.get("rest_of_day"):
        why += " What fell earlier today isn't in this number."
    if c.get("warnings") and not all(n in why for n in c["warnings"]):   # a push names it, so the card does too
        why += f" Official: {', '.join(c['warnings'])}."
    if c.get("official") and c["official"] not in why and not c.get("warnings"):      # a Flood Watch beside the odds of heavy rain
        why += f" Official: {c['official']}."
    if c.get("town") and c["town"]["words"] not in why:
        why += f" {c['town']['words']}."
    if c.get("tide"):
        from bb import tide
        why += " " + tide.card_words(c["tide"], datetime.fromisoformat(rec["at_utc"].replace("Z", "+00:00")))
    if c.get("shift"):
        sh = c["shift"]
        why += (f" Big model shift for {watchpush._day(sh['date'])}: the chance moved from "
                f"{render.pct_text(sh['from'])} to {render.pct_text(sh['to'])} "
                + ("between yesterday's check and the 7:12 am check." if sh.get("at_check") else "since the last check."))
    if c.get("new_since_check"):
        why += " New since the 7:12 am check."
    if c.get("untested"):
        why += " " + tested_words(next((dict(p, line_place=None) for p in rec["places"] if p["id"] == c["place"]), None), c["group"])
    if c["level"] == "heads_up":
        why += f" {watchpush._cap(watchpush.sharpen(c['first'], today))}."
    if (town := planpush.elsewhere(c, rec)):
        why += f" You'll be in {town} then."
    return title, why


def _away_words(p: dict, rows: list[dict]) -> str:
    """' You'll be in Exampleton Sun and Mon.'"""
    by: dict[str, list[str]] = {}
    for r in rows:
        if r.get("date") in (p.get("away") or {}):
            by.setdefault(p["away"][r["date"]], []).append(watchpush._day(r["date"]))
    said = [f"in {t} " + (d[0] if len(d) == 1 else ", ".join(d[:-1]) + " and " + d[-1]) for t, d in by.items()]
    return f" You'll be {'; '.join(said)}." if said else ""


def wn3_text(w: dict) -> str:
    days = [d for d in w.get("days", []) if d.get("hours", 0) >= 24]
    if not days:
        return "No full days in WeatherNext's newest run yet."
    cold = min(days, key=lambda d: d["low_k"])
    warm = max(days, key=lambda d: d["high_k"])
    windy = max((d for d in days if d.get("wind_p90_ms") is not None), key=lambda d: d["wind_p90_ms"], default=None)
    wet = [d for d in days if d.get("wet_hours", 0) >= 3]
    bits = [f"Coldest {units.render(cold['low_k'], 'temperature', 0)} {date.fromisoformat(cold['date']):%a %-d %b}",
            f"warmest {units.render(warm['high_k'], 'temperature', 0)} {date.fromisoformat(warm['date']):%a %-d %b}"]
    if windy:
        bits.append(f"windiest {date.fromisoformat(windy['date']):%a %-d %b} (wind up to "
                    f"{units.render(windy['wind_p90_ms'], 'speed', 0)})")
    bits.append("rain likely on " + ", ".join(f"{date.fromisoformat(d['date']):%a %-d}" for d in wet[:5])
                if wet else "no day with several wet hours")
    return "; ".join(bits) + f". Run {w['init_utc']}, middle of WeatherNext's range; not part of Bluebird's odds. " \
        + config.load("wn3")["attribution"] + "."


def river_words(rec: dict) -> tuple[str, str] | None:
    """"""
    got = rec.get("rivers") or {}
    at = [p for p in rec["places"] if got.get(p["id"])]
    if not at:
        return None
    said = [f"{'Flood warnings' if len(got[p['id']]) > 1 else 'A flood warning'} near {p.get('name') or 'you'}: {rivers.words(got[p['id']])}." for p in at]
    return at[0].get("name") or "you", " ".join([*said, "Roads by the water may be closed, so check your route."])


def build(rec: dict, prev: dict | None, slot: str, now: datetime, version: str | None = None,
          refresh: dict | None = None) -> list[dict]:
    """`refresh` (bb.nowrefresh, the hourly code-only refresh): {updated: text}; every card carries it
    as `updated`, and no case is closed (prev is None there: closing is the 7:12 am check's)."""
    today = date.fromisoformat(rec["local_date"])
    upd = {"updated": refresh["updated"]} if refresh else {}
    runs: list[dict] = []
    out = []
    open_ids = set()
    for c in rec["cards"]:
        title, why = case_text(c, rec, today)
        one = planpush.snow_number(c, rec)
        shown, of = c["p_max"] if one is None or c["p_max"] is None else one, card_chance_of(c)
        if shown is None and c.get("town"):
            shown, of = c["town"]["p"], c["town"]["words"].partition(" chance of ")[2]
        if c.get("storm"):
            shown, of = c["storm"]["odds"][0]["p"], storm_of(c)
        open_ids.add(c["id"])
        out.append(_card(f"now/{c['id']}/watch", slot, now,
                         {"kind": "standing_watch", "level": c["level"], "title": title,
                          "probability": shown, "probability_of": of,
                          "why": why, "first": c["first"], "last": c["last"],
                          **({"away": town} if (town := planpush.elsewhere(c, rec)) else {}), **upd},
                         runs, version))
    def merged(c: dict) -> bool:
        """Yesterday's case ran into one of today's (two cold days with a gap became one spell)."""
        a, b = date.fromisoformat(c["first"]), date.fromisoformat(c["last"])
        return any(x["place"] == c["place"] and x["group"] == c["group"]
                   and date.fromisoformat(x["first"]) <= b + timedelta(days=1)
                   and date.fromisoformat(x["last"]) >= a - timedelta(days=1) for x in rec["cards"])

    since = {p["id"]: p["from"] for p in rec["places"] if p.get("from") and not p.get("here")}
    until = {p["id"]: p["to_date"] for p in rec["places"] if p.get("role") == "plan" and p.get("to_date") and not p.get("here")}
    here = {p["id"] for p in rec["places"]}
    for c in rec.get("left", []) + [c for c in (prev or {}).get("cards", []) if c["place"] not in here]:
        if c["id"] not in open_ids:
            open_ids.add(c["id"])
            out.append(_card(f"now/{c['id']}/watch", slot, now, {"kind": "standing_watch", "level": "closed", "title": "No longer watching this place",
                                                                "hide_after_utc": cards.utc_text(now)}, runs, version))
    for c in (prev or {}).get("cards", []):
        if c["last"] < since.get(c["place"], "") or c["first"] > until.get(c["place"], "9999-12-31"):
            if c["id"] not in open_ids:
                open_ids.add(c["id"])
                out.append(_card(f"now/{c['id']}/watch", slot, now, {"kind": "standing_watch", "level": "closed", "title": "No longer watching these days",
                                                                    "hide_after_utc": cards.utc_text(now)}, runs, version))
            continue
        if c["id"] not in open_ids and not merged(c) and c["last"] >= (today - timedelta(days=1)).isoformat():
            what = watchpush.WHAT.get(c["group"], c["group"])
            how = "is over" if c["first"] < today.isoformat() else "fizzled"
            wet = (rec.get("rivers") or {}).get(c["place"]) if c["group"] == "rain" else None
            out.append(_card(f"now/{c['id']}/watch", slot, now,
                             {"kind": "standing_watch", "level": "closed",
                              "title": f"Closed: {what.lower()} {watchpush.place_words(c, prev)} "
                                       f"{watchpush._when(c['first'], c['last'])} {how}",
                              **({"why": f"Rivers nearby are still under a flood warning: {rivers.words(wet)}."} if wet else {}),
                              "hide_after_utc": cards.utc_text(now + timedelta(hours=HIDE_CLOSED_H))}, runs, version))
    n = len(rec["cards"])
    if not rec["places"]:
        title = "Standing Watch: nothing to screen"
        why = "; ".join(rec["notes"]) or "No US place to screen."
    elif n == 0:
        title = "Can't call it clear yet" if lastgood.blind(rec) else "All clear for the next 10 days"
        why = f"Screened {len(rec['places'])} place{'s' if len(rec['places']) != 1 else ''}. Next check: tomorrow 7:12 am."
    else:
        hu = sum(1 for c in rec["cards"] if c["level"] == "heads_up")
        title = f"Standing Watch: {n} case{'s' if n != 1 else ''}" + (f", {hu} Heads-up" if hu else "")
        why = "Next check: tomorrow 7:12 am."
    flooded = river_words(rec)
    if flooded and rec["places"]:
        if n == 0 and not lastgood.blind(rec):
            title = f"River flood warnings near {flooded[0]}"
            why = f"{flooded[1]} Nothing else to watch for the next 10 days. {why}"
        else:
            why = f"{flooded[1]} {why}"
    if refresh and rec["places"]:
        why = why.replace("Next check: tomorrow 7:12 am.", "Numbers refresh as new model runs come out; cases open "
                          "and close at the 7:12 am check.")
    if rec["places"] and rec.get("notes"):
        why += "".join(f" {n[0].upper()}{n[1:]}." for n in rec["notes"])   # W-8: say where it can't look
    why += lastgood.words(rec.get("kept") or [], watch.TZ)
    why += lastgood.missing_words(rec["gaps"])
    out.append(_card("now/watch/summary", slot, now, {"kind": "standing_watch", "level": "summary", "title": title,
                                                      "why": why, **upd}, runs, version))
    for p in rec["places"]:
        rows = [r for r in rec.get("trip_days", []) if r["place"] == p["id"]]
        home = p.get("role") == "home"
        if rows and p.get("role") != "place":
            out.append(_card(f"now/home-{p['id']}/watch" if home else f"now/{p['id']}/trip", slot, now,
                             {"kind": "standing_watch", "level": "shown",
                              "title": f"Snow in {p.get('base') or p.get('name') or 'where you are'}, day by day" if home else "Your trip, day by day",
                              "why": watchpush.trip_line(rows, home=home, name=p.get("name") if p.get("away") else None) + _away_words(p, rows) + " " + watchpush.trip_basis(rows)
                              + watchpush.trip_state(rows, rec, now) + " "
                              + tested_words(p), **upd},
                             runs, version))
    for pid, w in (rec.get("wn3") or {}).items():
        if pid == "label" or not isinstance(w, dict):
            continue
        pl = next((p for p in rec["places"] if p["id"] == pid), {"role": "plan"})
        title = f"WeatherNext, next 15 days, {pl.get('name') or ('where you are' if pl['role'] == 'home' else 'where you are headed')}"
        if w.get("station"):              # its nearest point is the airport's: say so, never pass it off as the town's
            title += f", at {config.place(w['station'])['name']}"
        out.append(_card(f"now/wn3-{pid}/watch", slot, now,
                         {"kind": "standing_watch", "level": "shown", "title": title,
                          "why": wn3_text(w), **upd}, [{"model": "wn3", "cycle_utc": w["init_utc"][:13] + ":00:00Z"}],
                         version))
    return out


def spot_cards(rec: dict, slot: str, now: datetime, updated: str, root: Path | None = None, version: str | None = None) -> list[dict]:
    """Step 4 V3"""
    from bb import watch, watchspots
    out = []

    def put(pid: str, level: str, title: str, why: str, hours: float) -> None:
        out.append(_card(f"now/{pid}/watch", slot, now, {"kind": "standing_watch", "level": level, "title": title, "why": why, "updated": updated,
                                                         "hide_after_utc": cards.utc_text(now + timedelta(hours=hours))}, [], version))
    live = watchspots.active(root)
    for s in live:
        rows = [r for r in rec.get("trip_days", []) if r["place"] == s["id"]]
        same = next((p for p in [watch.row_at(rec, s["lat"], s["lon"])] if p and p["id"] != s["id"]), None)
        if rows:
            why = watchpush.trip_line(rows, home=True, name=s["name"]) + " " + watchpush.trip_basis(rows)
        elif same:
            rows = [r for r in rec.get("trip_days", []) if r["place"] == same["id"]]
            why = (watchpush.trip_line(rows, home=True, name=s["name"]) + " " if rows else "") + f"Watched with {same['name']}."
        else:
            why = "The first numbers come with the next hourly check."
        put(s["id"], "shown", f"Snow in {s['name']}, day by day", why + ("" if same else " " + watchspots.buzz_words(s)), 30)
    for s in watchspots.stopped(now - timedelta(days=2), root):
        put(s["id"], "closed", f"Stopped watching {s['name']}", "", 0)
    return out


def write_batch(rec: dict, prev: dict | None, slot: str, now: datetime, path: Path) -> int:
    path.unlink(missing_ok=True)
    n = 0
    built = build(rec, prev, slot, now)
    try:                       # step 4 V4: each case's chance over time
        from bb import pictures
        pictures.attach(built, rec, now)
    except Exception:  # noqa: BLE001 - a picture must never stop the morning's cards
        pass
    for c in built[: cards.MAX_WRITES]:
        cards.add_to_batch(path, c)
        n += 1
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.watchcards", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("batch")
    b.add_argument("--screen", required=True)
    b.add_argument("--slot", required=True)
    b.add_argument("--batch", default="out/watch_batch.json")
    b.add_argument("--at")
    a = ap.parse_args(argv)
    root = config.ROOT
    rec = json.loads((watch.runs_dir(root) / f"{a.screen}.json").read_text())
    prev = watch.latest(root, before=a.screen)
    now = cards.parse_utc(a.at, "--at") if a.at else datetime.now(timezone.utc).replace(microsecond=0)
    n = write_batch(rec, prev, a.slot, now, root / a.batch)
    print(f"{n} cards in {a.batch}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
