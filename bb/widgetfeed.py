"""What the Home Screen widget shows (step 4 V3): one small file the hourly run publishes to the widget's own artifact.

    python -m bb.widgetfeed [--now UTC] [--out FILE]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, land, pictures, planpush, plans, pushwords, render, units, wants, watch, watchpush, whereabouts

UTC = timezone.utc


def cfg() -> dict:
    return config.load("widget")


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _chance(p: float) -> dict:
    d = render.display_pct(p)
    return {"pct": f"{d}%", "p": d, "word": render.word(d)}


def _snow_days(rec: dict, pid: str, group: str = "snow") -> dict[str, float]:
    days = {r["date"] for r in rec.get("trip_days") or [] if r.get("place") == pid and r.get("date") != "stay"}
    by = {d: planpush.snow_number({"group": group, "place": pid, "first": d, "last": d}, rec) for d in days}
    return {d: p for d, p in by.items() if p is not None}


def _days(rec: dict, pid: str, group: str, c: dict, first: str | None = None, last: str | None = None) -> list[dict]:
    """The chance of the same thing on each day the screen covers, today on."""
    by = _snow_days(rec, pid, group) if group in ("snow", "snow_major") else {}
    if group == "snow" or by:
        pass
    else:
        for w in rec.get("wires") or []:
            if w.get("place") == pid and w.get("group") == group and w.get("p") is not None:
                by[w["date"]] = max(float(w["p"]), by.get(w["date"], 0.0))
    keep = [d for d in sorted(by) if d >= rec["local_date"] and (not first or d >= first) and (not last or d <= last)]
    return [{"day": d, "p": render.display_pct(by[d])} for d in keep[:int(c["days"])]]


def brief(group: str) -> str:
    """The question in about 13 letters, for the smallest size: '45+ mph gusts', '1+ in of snow'."""
    v = planpush.group_line(group)
    if v is None:
        return ""
    if group == "cold":
        return f"{units.render(v, 'temperature', 0)} or colder"
    if group == "wind":
        return f"{units.from_si(v, 'speed', 'mph'):.0f}+ mph gusts"
    if group == "ice":
        return "Freezing rain"
    n, kind = f"{round(units.from_si(v, 'length', 'inch'), 1):g}", {"rain": "rain", "ice_hi": "ice"}.get(group, "snow")
    return f"{n}+ in of {kind}"


def _amount(a: dict | None) -> str | None:
    """'Likely 2 to 3 in.': the middle eight in ten futures, in whole inches; None when that says nothing."""
    if not a or a.get("p10") is None or a.get("p90") is None:
        return None
    lo, hi = (int(units.from_si(a[k], "length", "inch") + 0.5) for k in ("p10", "p90"))
    if hi < 1:
        return None
    return f"Likely {lo} in" if lo == hi else f"Likely {lo} to {hi} in" if lo else f"Up to {hi} in"


def plan_items(rec: dict | None, now: datetime, root: Path, c: dict) -> list[dict]:
    out = []
    for p in plans.read_registry(root).values():
        start, end = (wants._parse(p.get(k)) for k in ("start", "end"))
        if p.get("status") != "active" or p.get("type") != "trip" or start is None or end is None or end <= now \
                or start > now + timedelta(days=int(c["plan_ahead_days"])):
            continue
        if not wants.wants_snow(p, now):        # any other trip shows here through what is on watch there (watch_items)
            continue
        a = wants._answer(p, root)
        if not a or a.get("p") is None:
            continue
        tz = p.get("tz") or "America/New_York"
        last = (end - timedelta(minutes=1)).astimezone(ZoneInfo(tz)).date().isoformat()
        stay = start.astimezone(ZoneInfo(tz)).date().isoformat() != last
        down = pushwords.inch_down(planpush.inch(planpush.newest_row(p["id"], now, root), now))
        what = pushwords.phrase({"variable": planpush.SNOW, "threshold": {"op": ">=", "value": a["line_m"]}})
        ch = _chance(a["p"])
        if a.get("shown"):                      # rounded once, when the record was written
            ch["pct"], ch["p"] = a["shown"], int(a["shown"].rstrip("%"))
            ch["word"] = render.word(ch["p"])
        out.append({"kind": "trip", "rank": 9 if down else 2, "title": _cap(what), "brief": brief("snow"), "where": pushwords.place((p.get("place") or {}).get("name")),
                    "when": "this trip" if down else pushwords.when(p["start"], p["end"], now, tz), "last": last, **ch,
                    "note": "The models think it has already fallen" if down else _amount(a.get("amount")) if a["p"] >= 0.5 else None,
                    "days": _days(rec, p["id"], "snow", c) if rec else [], "plan": p["id"], "stay": stay})
    return out


def open_cards(rec: dict | None) -> list[dict]:
    """"""
    return [w for w in (rec or {}).get("cards") or [] if not planpush.gone_by(w, rec) and w["last"] >= rec["local_date"]
            and (watchpush.warnings(w) or not planpush.elsewhere(w, rec))]


def watch_items(rec: dict, now: datetime, c: dict, with_answer: set[str]) -> list[dict]:
    out, named = [], set()
    for w in open_cards(rec):
        ev = planpush.card_event(w, rec)
        base = {"where": pushwords.place(ev["place"]["name"]), "when": pushwords.when(ev["window"]["start_utc"], ev["window"]["end_utc"], now),
                "last": w["last"], "note": None, "plan": None, "card": w.get("id"),
                "soon": w["first"] <= (date.fromisoformat(rec["local_date"]) + timedelta(days=int(c["official_days"]))).isoformat()}
        blank = {"pct": None, "p": None, "word": None, "days": []}
        for name in w.get("warnings") or ([w["official"]] if w.get("official") else []):
            if (name, base["where"]) in named:
                continue
            named.add((name, base["where"]))
            warn, text = watch.is_warning(name), _cap(name.removeprefix("SPC "))
            out.append({"kind": "warning" if warn else "official", "rank": 0 if warn else 1, "title": text, "brief": text if name[:1].isupper() and not name.startswith("SPC ") else watchpush.WHAT.get(w["group"], text), **base, **blank})
        at = planpush.in_plan(w, rec)
        if w["group"] in ("snow", "snow_major") and at and at.get("plan_id") in with_answer:
            continue                             # the trip's own answer says it
        one = planpush.snow_number(w, rec)
        p = w.get("p_max") if one is None else one
        if not ev.get("threshold") or w.get("p_max") is None:
            if not w.get("official"):            # storms, heat or a model shift: named, since no single chance says it
                title = f"Strong wind likely at {w['airport']}, nearby" if w.get("airport") else _cap(str(w.get("why") or "").removeprefix("SPC "))
                out.append({"kind": "open", "rank": 3, "title": title or watchpush.WHAT.get(w["group"], "On watch"),
                            "brief": watchpush.WHAT.get(w["group"], "On watch"), **base, **blank})
            continue
        out.append({"kind": "watch", "rank": 2, "heads_up": w.get("level") == "heads_up", "title": _cap(pushwords.phrase(ev)), "brief": brief(w["group"]),
                    **base, **_chance(p), "days": _days(rec, w["place"], w["group"], c)})
    return out


def quiet_item(rec: dict, now: datetime, c: dict, rows: dict[str, dict]) -> dict | None:
    """"""
    stays = {r["place"]: r for r in rec.get("trip_days") or [] if r.get("date") == "stay" and r.get("snow_lo") is not None}
    home = next((p for p in rows.values() if p["id"] in stays and not p.get("away")), None)
    if not home:
        return None
    stay = stays[home["id"]]
    days = _days(rec, home["id"], "snow", c)
    unchecked = any(str(g).startswith("nws alerts") for g in rec.get("gaps") or [])
    line = planpush.group_line("snow")
    return {"kind": "quiet", "rank": 5, "title": _cap(pushwords.phrase({"variable": planpush.SNOW, "threshold": {"op": ">=", "value": line}})), "brief": brief("snow"),
            "where": pushwords.place(home["name"]), "when": pushwords.when(*home["window"], now) if home.get("window") else f"next {len(days)} days", "last": days[-1]["day"] if days else rec["local_date"],
            **_chance(float(stay["snow_lo"])), "days": days, "plan": None,
            "note": None if open_cards(rec) else "Official warnings not checked" if unchecked else "Nothing on watch"}


# ----- how far apart the models are ----------------------------------------------------------------------------------

UNIT = {"precip_m": ("length", "inch"), "snow_m": ("length", "inch"), "gust_ms": ("speed", "mph"), "high_k": ("temperature", "degF"), "low_k": ("temperature", "degF")}
KIND = {"precip_m": "rain", "snow_m": "snow", "gust_ms": "wind", "high_k": "temp", "low_k": "temp"}
LEAN = {"precip_m": ("wetter", "drier"), "snow_m": ("snowier", "less snowy"), "gust_ms": ("windier", "calmer"), "low_k": ("colder", "milder"), "high_k": ("hotter", "cooler")}


def _shown(v: float, q: str) -> float:
    return units.from_si(v, *UNIT[q])


def _num(x: float, fine: bool) -> str:
    return f"{x:.1f}" if fine else str(int(x + 0.5) if x >= 0 else -int(-x + 0.5))


NAME = {"precip_m": "rain", "snow_m": "snow", "gust_ms": "gusts", "high_k": "high", "low_k": "low"}


def amounts(lo: float, hi: float, q: str) -> tuple[str, str] | None:
    """('1 to 5 inches of rain', '1 to 5 in'), ('gusts of 37 to 66 mph', '37 to 66 mph'): the lowest and highest of the models'
    runs, in a sentence and on its own. None when every run says next to nothing."""
    if KIND[q] in ("wind", "temp"):
        a, b = _num(lo, False), _num(hi, False)
        span, unit = a if a == b else f"{a} to {b}", " mph" if q == "gust_ms" else "°F"
        return {"gust_ms": "gusts of ", "high_k": "a high of ", "low_k": "a low of "}[q] + span + unit, span + unit
    if hi < 0.1:
        return None
    fine = hi < 2
    a, b = "none" if lo < 0.05 else _num(lo, fine), _num(hi, fine)
    if not fine and a == "0":
        a = "under 1"
    span = b if a == b else f"{a} to {b}"
    return f"{span} {'inch' if span == '1' else 'inches'} of {KIND[q]}", span + " in"


def spread(place: str, day: str, q: str | None, line: float | None, hours: dict[str, dict]) -> dict | None:
    """How far apart the models are on one quantity on one day at one place, from the app's own hour-by-hour card
    (bb.pictures): ten evenly spaced runs of each ensemble, and its middle as the app names it. Display units."""
    card = hours.get(place)
    row = next((d for d in (card or {}).get("days") or [] if d["date"] == day), None)
    if not row or not q:
        return None
    models = []
    for m in card["models"]:
        v = (row["models"].get(m["id"]) or {}).get(q)
        if m["ensemble"] and isinstance(v, list) and v:
            v = [_shown(x, q) for x in v]
            models.append({"name": cfg()["short_names"].get(m["id"], m["label"]), "v": [round(x, 2 if KIND[q] in ("rain", "snow") else 1) for x in v], "mid": v[len(v) // 2]})
    if len(models) < int(cfg()["min_models"]):
        return None
    every = [x for m in models for x in m["v"]]
    said = amounts(min(every), max(every), q)
    if not said:
        return None
    fine, unit = KIND[q] in ("rain", "snow"), {"rain": " in", "snow": " in", "wind": " mph", "temp": "°F"}[KIND[q]]
    for m in models:
        m["mid"] = "none" if fine and m["mid"] < 0.05 else _num(m["mid"], fine) + unit
    at = date.fromisoformat(day).strftime("%A")
    home = pushwords.place(card.get("name"))
    return {"of": KIND[q], "day": day, "where": home, "name": f"{at}'s {NAME[q]}", "headline": f"{at}: {said[0]} across {len(every)} model runs", "short": said[1],
            "line": None if line is None else round(_shown(line, q), 1), "lineText": None if line is None else f"{round(_shown(line, q), 1):g}{unit}",
            "under": q == "low_k", "models": models}


def lean(p: float | None, s: dict | None, q: str | None) -> str | None:
    """'Raw models lean wetter', or 'Raw models agree': the share of the models' own runs past the line on that day, against
    Bluebird's chance for the same day. None when there is nothing to compare."""
    if p is None or not s or s["line"] is None:
        return None
    runs = [x for m in s["models"] for x in m["v"]]
    raw = sum(x <= s["line"] if s["under"] else x >= s["line"] for x in runs) / len(runs)
    if abs(raw - p) < float(cfg()["lean_points"]) / 100:
        return "Raw models agree"
    return f"Raw models lean {LEAN[q][raw < p]}"


def moved(history: list[list], now: datetime) -> dict | None:
    """{from, at, up}: what the same chance was a day ago, or when it was first tracked if that is later, when the shown
    number has moved by `move_points` since."""
    c, since = cfg(), now - timedelta(hours=float(cfg()["move_hours"]))
    run = []
    for at, p in history:                       # only the stretch it has been tracked without a break
        run = [] if p is None else run + [(wants._parse(at), p)]
    if len(run) < 2:
        return None
    before = [x for x in run if x[0] <= since]
    at, p = (since, before[-1][1]) if before else run[0]
    a, b = render.display_pct(p), render.display_pct(run[-1][1])
    return {"from": f"{a}%", "at": pushwords.utc_text(at), "up": b > a} if abs(b - a) >= int(c["move_points"]) else None


def ranges(rows: dict[str, dict], hours: dict[str, dict], today: str, had: set, c: dict) -> list[dict]:
    """"""
    out = []
    for home, d in ((p, d) for day, p in rows.items() for d in (hours.get(p["id"]) or {}).get("days") or [] if d["date"] == day):
        if d.get("partial") or not today < d["date"] <= (date.fromisoformat(today) + timedelta(days=int(c["range_days"]))).isoformat():
            continue
        for q, wide in c["wide"].items():
            runs = sorted(x for m in d["models"].values() for x in (m.get(q) if isinstance(m.get(q), list) else []))
            s = spread(home["id"], d["date"], q, None, hours) if runs and (KIND[q], d["date"]) not in had else None
            if s:
                cut = len(runs) // 10
                out.append(((runs[-1 - cut] - runs[cut]) / float(wide), d["date"], q, s, home))
    out.sort(key=lambda x: (-x[0], x[1], x[2]))
    keep, seen = [], set()
    for _, day, q, s, home in out:
        if day in seen or q in seen:            # one row a day and one a quantity, so three rows say three things
            continue
        seen |= {day, q}
        title = s["name"]
        keep.append({"kind": "range", "rank": 6, "title": title, "brief": title, "where": pushwords.place(home["name"]), "when": pushwords.day(date.fromisoformat(day)),
                     "last": day, "pct": None, "p": None, "word": None, "days": [], "note": None, "plan": None, "spread": s})
    return keep


# ----- the sky and the ground behind it ---------------------------------------------------------------------------------

def sky(spots: list[tuple[dict | None, datetime | None]], now: datetime, c: dict) -> dict | None:
    """"""
    rows: list = []
    for card, leaves in spots:
        if not card:
            break
        rows += [s for s in card.get("steps") or [] if wants._parse(s[0]) > (wants._parse(rows[-1][0]) if rows else now - timedelta(hours=3))
                 and (leaves is None or wants._parse(s[0]) <= leaves)]
    rows = rows[:int(c["sky_steps"])]
    if len(rows) < 2:
        return None
    pc = lambda x: round((x or 0) * 100)
    return {"times": [r[0] for r in rows], "cloud": [r[3] if r[3] is not None else 0 for r in rows], "rain": [pc(r[4]) for r in rows], "snow": [pc(r[5]) for r in rows]}


def horizon(lat: float, lon: float, root: Path) -> dict | None:
    """The real skyline of hills and towers from a place (bb.land), worked out once and kept: land never changes. None
    when the heights can't be fetched: the widget then draws plain hills."""
    f = root / cfg()["out_dir"] / "land" / f"{land.doc_id(lat, lon)}.json"
    try:
        return json.loads(f.read_text())
    except (OSError, ValueError):
        pass
    try:
        got = land.horizon((BAKE or land.bake)(lat, lon))
    except Exception as e:  # noqa: BLE001 - a drawing failing never holds back the numbers
        print(f"widget land: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
        return None
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(got, separators=(",", ":")) + "\n")
    return got


BAKE = None            # tests set a fake; None = bb.land.bake


def _trip_day(rec: dict, i: dict) -> str | None:
    """The day of a trip its snow is likeliest: the one whose models are worth showing."""
    rows = [x for x in rec.get("trip_days") or [] if x.get("place") == i["plan"] and x.get("date") != "stay" and rec["local_date"] <= str(x["date"]) <= i["last"]]
    return max(rows, key=lambda x: (x.get("snow_lo") or 0, [-ord(ch) for ch in x["date"]]))["date"] if rows else None


def tell(items: list[dict], rec: dict, hours: dict[str, dict], now: datetime, root: Path) -> None:
    """Give each item its picture: how far apart the models are, which way they lean from Bluebird's chance, and how
    that chance has moved. A card with both an official product and a chance keeps the picture on its chance."""
    by, recs = {w["id"]: w for w in rec.get("cards") or [] if w.get("id")}, None
    chanced = {i["card"] for i in items if i.get("card") and i["p"] is not None}
    for i in items:
        w = by.get(i.get("card"))
        if i["kind"] == "trip" and (d := _trip_day(rec, i)):
            i["spread"] = spread(i["plan"], d, "snow_m", planpush.group_line("snow"), hours)
            i["lean"] = None if i["stay"] else lean(i["p"] / 100, i["spread"], "snow_m")
        elif w and (i["p"] is not None or i["card"] not in chanced):
            recs = wants.records(root, now) if recs is None else recs
            pic = pictures.case(w, rec, recs)
            i["spread"] = spread(w["place"], pic["date"], pic["quantity"], pic["line"], hours)
            if i["p"] is not None:
                i["lean"], i["moved"] = lean(i["p"] / 100, i["spread"], pic["quantity"]), moved(pic["history"], now)


def here_of(now: datetime, rec: dict | None, root: Path) -> tuple[dict, dict | None]:
    """"""
    at = whereabouts.at(now, root=root)
    rows = (rec or {}).get("places") or []
    row = next((p for p in rows if at.get("plan_id") and p.get("plan_id") == at["plan_id"]), None)
    return at, row or next((p for p in rows if p.get("role") == "home"), None)


def _row(s: dict, rec: dict) -> dict | None:
    """The screen's row for one stay (whereabouts.stays): the trip's own, else the one at that town."""
    rows = rec.get("places") or []
    return next((p for p in rows if s.get("plan_id") and p.get("plan_id") == s["plan_id"]), None) \
        or (watch.row_at(rec, s["lat"], s["lon"]) if s.get("lat") is not None else None)


def town_rows(rec: dict, now: datetime, root: Path, c: dict) -> dict[str, dict]:
    """{date"""
    got = whereabouts.stays(now, root=root)
    days = [(date.fromisoformat(rec["local_date"]) + timedelta(days=n)).isoformat() for n in range(int(c["days"]) + 1)]
    by = {d: _row(whereabouts.town_on(d, got), rec) for d in days}
    return {d: p for d, p in by.items() if p}


def build(now: datetime, root: Path | None = None) -> dict:
    root, c = root or config.ROOT, cfg()
    rec = planpush.newest(now, root, float(c["carry_h"]))
    if rec:                                         # numbers from just before midnight are read as of today
        rec = {**rec, "local_date": now.astimezone(planpush.TZ).date().isoformat()}
    items = plan_items(rec, now, root, c)
    here, home = here_of(now, rec, root)
    hours = {x["payload"]["place"]: x["payload"] for x in pictures.build(rec.get("places") or [], now, "widget", root, "widget")} if rec else {}
    if rec:
        seen = watch_items(rec, now, c, {i["plan"] for i in items})
        best = {(i["where"], i["brief"]): i["p"] for i in seen if i["p"] is not None}
        items = [i for i in items if best.get((i["where"], i["brief"]), -1) < i["p"]] + seen
        tell(items, rec, hours, now, root)
    items.sort(key=lambda i: (i["rank"], -((i["p"] or 0) + (int(c["near_tie"]) if i.get("heads_up") else 0)), i["last"]))
    rows = town_rows(rec, now, root, c) if rec else {}
    q = quiet_item(rec, now, c, rows) if rec else None
    if q and (not items or all(i["rank"] == 9 for i in items)):
        items.insert(0, q)
    elif q and not any(i["pct"] for i in items):     # only names so far: the week's snow keeps it company
        items.append(q)
    if rows:
        had = {(i["spread"]["of"], i["spread"]["day"]) for i in items if i.get("spread")}
        items += ranges(rows, hours, rec["local_date"], had, c)
    more = sum(i["kind"] != "range" for i in items[int(c["max_items"]):])
    items = items[:int(c["max_items"])]
    warned, official = ({i.get("card") for i in items if i["kind"] == k and i["soon"]} - {None} for k in ("warning", "official"))
    pics = [n for n, i in enumerate(items) if i.get("spread")]
    first = lambda i: 0 if i.get("card") in warned else 1 if (i["p"] or 0) >= int(c["beats_official"]) else 2 if i.get("card") in official else 3
    lead = min(pics, key=lambda n: (first(items[n]), items[n]["pct"] is None, items[n]["kind"] == "range", n), default=None)
    spots = [(hours.get(p["id"]), wants._parse(s["until_utc"]) if s["until_utc"] else None) if (p := _row(s, rec)) else (None, None)
             for s in whereabouts.stays(now, root=root)] if rec else []
    # at: when the numbers were made, not when the file was written: the widget says its age from it
    out = {"v": 2, "at": rec["at_utc"] if rec else pushwords.utc_text(now), "numbersAt": rec["at_utc"] if rec else None, "tz": here["tz"], "place": pushwords.place(here["place"]),
           "lat": home["lat"] if home else None, "lon": home["lon"] if home else None, "sky": sky(spots, now, c),
           "land": horizon(home["lat"], home["lon"], root) if home else None, "lead": lead, "more": more,
           "items": [{k: v for k, v in i.items() if k not in ("rank", "plan", "heads_up", "card", "stay")} for i in items]}
    if len(json.dumps(out, ensure_ascii=False).encode()) > int(c["max_bytes"]):
        raise ValueError("the widget's data is over its size limit")
    return out


def write(now: datetime, root: Path | None = None) -> Path:
    root = root or config.ROOT
    f = root / cfg()["out_file"]
    data = build(now, root)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")
    return f


def record(run: str, now: datetime, result: str, root: Path | None = None) -> bool:
    """One line in the day's file when the answer on top changed, a place got its skyline, a publish failed or it is the day's first; an hour
    that repeats the last line writes nothing. -> whether a line was written."""
    root = root or config.ROOT
    data = json.loads((root / cfg()["out_file"]).read_text()) if (root / cfg()["out_file"]).is_file() else {}
    top = (data.get("items") or [None])[0]
    line = {"result": result, "top": top and {k: top[k] for k in ("kind", "title", "where", "when", "pct")}, "land": bool(data.get("land"))}
    f = root / cfg()["out_dir"] / f"{now.astimezone(timezone.utc):%Y-%m-%d}.jsonl"
    old = [json.loads(x) for x in f.read_text().splitlines() if x.strip()] if f.is_file() else []
    if old and {k: old[-1].get(k) for k in line} == line:
        return False
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a") as h:
        h.write(json.dumps({"run": run, "at": pushwords.utc_text(now), **line}, ensure_ascii=False) + "\n")
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.widgetfeed")
    ap.add_argument("--now")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else datetime.now(UTC)
    text = json.dumps(build(now), ensure_ascii=False, indent=1)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text + "\n")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
