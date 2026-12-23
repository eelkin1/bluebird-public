"""What the Home Screen widget shows (step 4 V3): one small file the hourly run publishes to the widget's own artifact.

    python -m bb.widgetfeed [--now UTC] [--card FILE ...] [--out FILE]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, dashboard, planpush, plans, pushwords, render, units, wants, watch, watchpush, whereabouts

UTC = timezone.utc
WEATHER, MINUTES, READ = "now/weather/here", "now/minute/here", "now/dashboard/top"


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
        a = wants._answer(p, root)
        if not a or a.get("p") is None:
            continue
        tz = p.get("tz") or "America/New_York"
        last = (end - timedelta(minutes=1)).astimezone(ZoneInfo(tz)).date().isoformat()
        down = pushwords.inch_down(planpush.inch(planpush.newest_row(p["id"], now, root), now))
        what = pushwords.phrase({"variable": planpush.SNOW, "threshold": {"op": ">=", "value": a["line_m"]}})
        ch = _chance(a["p"])
        if a.get("shown"):                      # rounded once, when the record was written
            ch["pct"], ch["p"] = a["shown"], int(a["shown"].rstrip("%"))
            ch["word"] = render.word(ch["p"])
        out.append({"kind": "trip", "rank": 9 if down else 2, "title": _cap(what), "brief": brief("snow"), "where": pushwords.place((p.get("place") or {}).get("name")),
                    "when": "this trip" if down else pushwords.when(p["start"], p["end"], now, tz), "last": last, **ch,
                    "note": "The models think it has already fallen" if down else _amount(a.get("amount")) if a["p"] >= 0.5 else None,
                    "days": _days(rec, p["id"], "snow", c) if rec else [], "plan": p["id"]})
    return out


def open_cards(rec: dict | None) -> list[dict]:
    return [w for w in (rec or {}).get("cards") or [] if not planpush.gone_by(w, rec) and w["last"] >= rec["local_date"]]


def watch_items(rec: dict, now: datetime, c: dict, with_answer: set[str]) -> list[dict]:
    out, named = [], set()
    for w in open_cards(rec):
        ev = planpush.card_event(w, rec)
        base = {"where": pushwords.place(ev["place"]["name"]), "when": pushwords.when(ev["window"]["start_utc"], ev["window"]["end_utc"], now),
                "last": w["last"], "note": None, "plan": None}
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
                near = next((x["airport"] for x in rec.get("airport_wind") or [] if w["group"] == "wind" and x["said"] and x["place"] == w["place"]
                             and x["date"] == w["first"]), None)
                title = f"Strong wind likely at {near}, nearby" if near else _cap(str(w.get("why") or "").removeprefix("SPC "))
                out.append({"kind": "open", "rank": 3, "title": title or watchpush.WHAT.get(w["group"], "On watch"),
                            "brief": watchpush.WHAT.get(w["group"], "On watch"), **base, **blank})
            continue
        out.append({"kind": "watch", "rank": 2, "heads_up": w.get("level") == "heads_up", "title": _cap(pushwords.phrase(ev)), "brief": brief(w["group"]),
                    **base, **_chance(p), "days": _days(rec, w["place"], w["group"], c)})
    return out


def quiet_item(rec: dict, c: dict) -> dict | None:
    home = next((p for p in rec.get("places") or [] if p.get("role") == "home"), None)
    stay = next((r for r in rec.get("trip_days") or [] if home and r.get("place") == home["id"] and r.get("date") == "stay"), None)
    if not stay or stay.get("snow_lo") is None:
        return None
    days = _days(rec, home["id"], "snow", c)
    unchecked = any(str(g).startswith("nws alerts") for g in rec.get("gaps") or [])
    line = planpush.group_line("snow")
    return {"kind": "quiet", "rank": 5, "title": _cap(pushwords.phrase({"variable": planpush.SNOW, "threshold": {"op": ">=", "value": line}})), "brief": brief("snow"),
            "where": pushwords.place(home["name"]), "when": f"next {len(days)} days", "last": days[-1]["day"] if days else rec["local_date"],
            **_chance(float(stay["snow_lo"])), "days": days, "plan": None,
            "note": None if open_cards(rec) else "Official warnings not checked" if unchecked else "Nothing on watch"}


def _card(cards_in: list[dict], card_id: str) -> dict:
    return next((x.get("payload") or {} for x in reversed(cards_in) if x.get("card_id") == card_id), {})


SKY = {"SKC": "clear", "CLR": "clear", "NSC": "clear", "CAV": "clear", "FEW": "mostly clear", "SCT": "partly cloudy", "BKN": "mostly cloudy",
       "OVC": "overcast", "VV": "fog"}               # the app's own words (app/src/js/20-data.js METAR_COVER)
KIND = {**dict.fromkeys((71, 73, 75, 77, 85, 86), "Snow"), **dict.fromkeys((56, 57, 66, 67), "Ice"), **dict.fromkeys((95, 96, 99), "Storms")}


def temperature(wx: dict, now: datetime | None = None, tz: str = "America/New_York") -> dict | None:
    """The Dashboard's weather line: the station's reading unless it is old, else the model's; the sky in the app's words;
    and what comes next, the likeliest hour of rain or snow from 20% up, or gusts from 20 mph (model.weatherNow)."""
    obs, model = wx.get("obs") or {}, wx.get("model") or {}
    cur = model.get("current") or {}
    use = obs.get("temp_c") is not None and not obs.get("old")
    t, at = (obs["temp_c"], obs.get("obs_utc")) if use else (cur.get("temp_c"), cur.get("t_utc"))
    if t is None or not at:
        return None
    cover = str(obs.get("cover") or "").upper()
    sky = (SKY.get(cover[:3]) or SKY.get(cover[:2]) or "") if use else ""
    nxt, best = None, None
    for h in model.get("hours") or []:
        p, start = h.get("precip_prob"), wants._parse(h.get("t_utc"))
        if p is None or p < 20 or start is None or (now and start + timedelta(hours=1) <= now) or (best and p <= best[0]):
            continue
        best = (p, start, KIND.get(h.get("code"), "Rain"))
    gust = obs.get("gust_ms") if use and obs.get("gust_ms") is not None else cur.get("gust_ms")
    if best:
        loc = best[1].astimezone(ZoneInfo(tz))
        nxt = f"{best[2]} {loc.hour % 12 or 12} {'am' if loc.hour < 12 else 'pm'} {round(best[0])}%"
    elif gust is not None and units.from_si(float(gust), "speed", "mph") >= 20:
        nxt = f"Gusts {units.from_si(float(gust), 'speed', 'mph'):.0f} mph"
    return {"text": units.render(float(t) + 273.15, "temperature", 0), "at": at, "where": pushwords.place(wx.get("place")), "sky": sky, "next": nxt}


def read_of(cards_in: list[dict], root: Path) -> dict | None:
    """Today's read as the Dashboard has it: this hour's card, or the Editor's last top when this hour wrote none.
    {at, headline, tone, points: the highlights' words}. The words are the Editor's, already checked by bb.dashboard."""
    card = next((x for x in reversed(cards_in) if x.get("card_id") == READ), None)
    if card:
        top, at = card.get("payload") or {}, (card.get("payload") or {}).get("updated_utc") or card.get("issued_utc")
    else:
        try:
            last = json.loads((root / dashboard.LAST).read_text())
            top, at = last.get("top") or {}, last.get("at_utc")
        except (OSError, ValueError, AttributeError):
            return None
    if not top.get("headline") or not at:
        return None
    return {"at": at, "headline": top["headline"], "tone": top.get("tone") or "calm",
            "points": [h["text"] for h in top.get("highlights") or [] if h.get("text")][:int(cfg()["points"])]}


def minutes(card: dict) -> dict | None:
    """The next 2 hours for the strip. The server sends a chance for every 2 minutes; a bar here is the highest chance in its slot, named
    by the slot's last minute, so 2 hours fit the widget's 24 bars and no short shower is averaged away."""
    if not card.get("minutes"):
        return None
    step, top = int(cfg()["strip_slot_min"]), {}
    for m, p in card["minutes"]:
        k = max(0, (int(m) - 1) // step)
        top[k] = (int(m), max(p, top[k][1]) if k in top else p)
    return {"at": card["at_utc"], "where": card.get("place"), "line": card["line"],
            "bars": [{"m": int(m), "p": render.display_pct(p)} for m, p in top.values()]}


def build(now: datetime, root: Path | None = None, cards_in: list[dict] = ()) -> dict:
    root, c, cards_in = root or config.ROOT, cfg(), list(cards_in)
    rec = planpush.newest(now, root)
    items = plan_items(rec, now, root, c)
    if rec:
        seen = watch_items(rec, now, c, {i["plan"] for i in items})
        best = {(i["where"], i["brief"]): i["p"] for i in seen if i["p"] is not None}
        items = [i for i in items if best.get((i["where"], i["brief"]), -1) < i["p"]] + seen
    items.sort(key=lambda i: (i["rank"], -((i["p"] or 0) + (int(c["near_tie"]) if i.get("heads_up") else 0)), i["last"]))
    q = quiet_item(rec, c) if rec else None
    if q and (not items or all(i["rank"] == 9 for i in items)):
        items.insert(0, q)
    elif q and not any(i["pct"] for i in items):     # only names so far: the week's snow keeps it company
        items.append(q)
    here = whereabouts.at(now, root=root)
    out = {"v": 1, "at": pushwords.utc_text(now), "numbersAt": rec["at_utc"] if rec else None, "tz": here["tz"],
           "place": pushwords.place(here["place"]), "read": read_of(cards_in, root), "temp": temperature(_card(cards_in, WEATHER), now, here["tz"]),
           "minutes": minutes(_card(cards_in, MINUTES)),
           "items": [{k: v for k, v in i.items() if k not in ("rank", "plan", "heads_up")} for i in items[:int(c["max_items"])]]}
    if len(json.dumps(out, ensure_ascii=False).encode()) > int(c["max_bytes"]):
        raise ValueError("the widget's data is over its size limit")
    return out


def cards_of(batches: list[Path]) -> list[dict]:
    """The cards inside batch files the run is about to write; a missing or broken batch is no cards."""
    out = []
    for b in batches:
        try:
            out += [w["data"] for w in json.loads(b.read_text())["writes"] if isinstance(w.get("data"), dict)]
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def write(now: datetime, root: Path | None = None, batches: list[Path] = ()) -> Path:
    root = root or config.ROOT
    f = root / cfg()["out_file"]
    data = build(now, root, cards_of(list(batches)))
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    return f


def record(run: str, now: datetime, result: str, root: Path | None = None) -> bool:
    """One line in the day's file when the answer on top changed, a publish failed or it is the day's first; an hour
    that repeats the last line writes nothing. -> whether a line was written."""
    root = root or config.ROOT
    data = json.loads((root / cfg()["out_file"]).read_text()) if (root / cfg()["out_file"]).is_file() else {}
    top = (data.get("items") or [None])[0]
    line = {"result": result, "top": top and {k: top[k] for k in ("kind", "title", "where", "when", "pct")}}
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
    ap.add_argument("--card", action="append", default=[], help="a file holding one card (weather now, minutes)")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else datetime.now(UTC)
    text = json.dumps(build(now, cards_in=[json.loads(Path(f).read_text()) for f in a.card]), ensure_ascii=False, indent=1)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text + "\n")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
