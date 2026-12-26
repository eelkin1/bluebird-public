"""Two things people ask that one chance over the whole window can't answer:

- "odds for each day?": `by_day` gives the chance of the same line for each local day of the window: rain and snow from the same
  three ensembles, one equal vote each, as the quick take's number; lows, highs and gusts from bb.dayodds. When the window itself has
  no number (two weeks is past what any one source covers), `whole` fills it from the days that were reached;
- "has it changed since this morning?": `before` runs the American ensemble (NOAA's own files) twice, from the run that
  was out then and from the newest one, so the before and the after are the same model counted the same way.

- "how windy will it get?": `gusts` gives the Weather Service's own top gust for each local day of the window, and for "has it
  changed" the one a watch record held then (`was_ms`), so both are the same forecaster's;
- "will it flood at the beach?": `water` gives the nearest tide gauge's highest water ahead (bb.tide). No chance is made up for it.

`bb pull --quick` calls them only when the question asks (bb.askcheck.parts), and keeps what they give on the event's
row, so a chat answer and a briefing can both cite it.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import askcheck, cards, config

KINDS = ("snow_total", "precip_total")
SHORT = "day by day: nothing reaches past"


def wants(q: dict) -> set[str]:
    got = {p["want"] for p in askcheck.parts(q.get("question") or "")}
    return got | ({"daily"} if "advice" in got else set())       # "Sunday or Monday?" is decided on each day's chance


def day_windows(start: datetime, end: datetime, tz: ZoneInfo, most: int) -> list[tuple[str, datetime, datetime]]:
    """The window cut at local midnights: [(YYYY-MM-DD, start, end)], the first `most` days."""
    out, a = [], start
    while a < end and len(out) < most:
        d = a.astimezone(tz).date()
        b = min(end, datetime.combine(d + timedelta(days=1), time(0), tzinfo=tz).astimezone(start.tzinfo))
        out.append((d.isoformat(), a, b))
        a = b
    return out


def by_day(ev, tz: str, now: datetime, windows_fn=None, build_fn=None) -> tuple[list[dict], float | None, list[str]]:
    """([{day, p, votes, sure}], the chance over the days reached, gaps) for each local day at least one ensemble reaches."""
    from bb import dayodds, snowfamilies, snowlive
    if ev.kind in dayodds.KINDS:
        return (build_fn or dayodds.build)(ev, tz, now)
    if ev.kind not in KINDS:
        return [], None, []
    days = day_windows(max(ev.start, now), ev.end, ZoneInfo(tz), int(config.load("askcheck")["most_days"]))
    if not days:
        return [], None, []
    got, gaps = (windows_fn or snowfamilies.windows)(
        ev.lat, ev.lon, days, {}, now, fams=snowfamilies.QUICK_FAMILIES,
        var="precipitation" if ev.kind == "precip_total" else "snowfall")
    chance = lambda tot, town: snowlive.chance(tot, ev.threshold) if town else sum(1 for v in tot if ev.hit(v)) / len(tot)  # noqa: E731
    near, out, sums = config.load("dayodds")["sure_days"], [], {}
    for d, a, _ in days:
        fams = got.get(d) or {}
        votes = {f: chance(list(e["members"].values()), e.get("town")) for f, e in fams.items()}
        if not votes:
            continue
        ahead = (a - now).total_seconds() / 86400
        out.append({"day": d, "p": round(sum(votes.values()) / len(votes), 4), "votes": votes,
                    "sure": "rough" if len(votes) < 2 else "good" if ahead <= near["good"] else "fair" if ahead <= near["fair"] else "rough"})
        for f, e in fams.items():
            t = sums.setdefault(f, {"town": e.get("town"), "tot": {}})
            for m, v in e["members"].items():
                t["tot"][m] = t["tot"].get(m, 0.0) + v
    each = [chance(list(t["tot"].values()), t["town"]) for t in sums.values()]
    whole = round(sum(each) / len(each), 4) if each else None
    if out and out[-1]["day"] != days[-1][0]:
        gaps = gaps + [f"{SHORT} {out[-1]['day']}"]
    return out, whole, gaps


def since(question: str, now: datetime, tz: str) -> tuple[datetime, str]:
    """The moment "since ..." points at, and the words for it. A morning still going on, or no moment named, is a day ago."""
    local = now.astimezone(ZoneInfo(tz))
    morning = local.replace(hour=8, minute=0, second=0, microsecond=0)
    if re.search(r"\bthis morning\b|\bearlier today\b", question, re.I) and local - morning >= timedelta(hours=4):
        return morning, "this morning"
    if re.search(r"\blast night\b", question, re.I):
        return local.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(hours=2), "last night"
    return local - timedelta(days=1), "this time yesterday"


def before(ev, question: str, tz: str, now: datetime, entry_fn=None) -> tuple[dict | None, list[str]]:
    """{when, p, init_utc, now_p, now_init_utc}: the same members' share then and now."""
    from bb import snowens
    if ev.kind not in KINDS:
        return None, []
    at, words = since(question, now, tz)
    fn = entry_fn or snowens.event_entry
    with ThreadPoolExecutor(2) as pool:
        (old, g1), (new, g2) = pool.map(lambda t: fn(ev, t), (at.astimezone(now.tzinfo), now))
    if not old or not new:
        return None, ["earlier run: " + "; ".join(g1 + g2)[:160]]
    if old["init_utc"] == new["init_utc"]:
        return None, ["earlier run: no newer run is out yet, so there is nothing to compare"]
    return {"when": words, "at_utc": cards.utc_text(at), "p": old["p"], "init_utc": old["init_utc"],
            "now_p": new["p"], "now_init_utc": new["init_utc"], "n": new["n"]}, []


def _held(lat: float, lon: float, at: datetime, root: Path) -> tuple[dict, str] | None:
    """The Weather Service gusts by day in the newest watch record made by `at` (and within a day of it) that has this town."""
    from bb import anyplace
    km = float(config.load("near")["same_town_km"])
    recs = []
    for d in ("runs", "refresh"):
        for f in (root / "watch" / d).glob("*.json"):
            m = re.search(r"(\d{8}T\d{6})Z", f.stem)
            t = datetime.strptime(m[1], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc) if m else None
            if t and timedelta(0) <= at - t <= timedelta(days=1):
                recs.append((t, f))
    for t, f in sorted(recs, reverse=True):
        try:
            rec = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        for p in rec.get("places") or []:
            got = (rec.get("nws_gusts") or {}).get(p.get("id"))
            if got and p.get("lat") is not None and anyplace.km(lat, lon, p["lat"], p["lon"]) <= km:
                return got, cards.utc_text(t)
    return None


def gusts(ev, question: str, tz: str, now: datetime, compare: bool = False, fn=None, root: Path | None = None) -> tuple[dict | None, list[str]]:
    """{days: [{day, ms, was_ms}], when, at_utc}: the Weather Service's top gust each local day, and what it was then."""
    if ev.kind != "gust_max":
        return None, []
    if fn is None:
        from bb import watch
        fn = watch.live_sources(now).gusts
    got = fn(ev.lat, ev.lon)
    want = [d for d, _, _ in day_windows(max(ev.start, now), ev.end, ZoneInfo(tz), int(config.load("askcheck")["most_days"]))]
    days = [{"day": d, "ms": round(got[d], 2)} for d in want if d in got]
    if not days:
        return None, ["gusts: the Weather Service's forecast doesn't reach these days"]
    out: dict = {"days": days}
    if compare:
        at, words = since(question, now, tz)
        held = _held(ev.lat, ev.lon, at, root or config.ROOT)
        if not held:
            return out, ["earlier gusts: Bluebird wasn't watching this town then"]
        out |= {"when": words, "at_utc": held[1]}
        for x in days:
            if x["day"] in held[0]:
                x["was_ms"] = held[0][x["day"]]
    return out, []


def water(ev, now: datetime, fn=None) -> tuple[dict | None, list[str]]:
    from bb import tide
    got = (fn or tide.reading)(ev.lat, ev.lon, max(ev.start, now), ev.end)
    if not got:
        return None, ["tide: no gauge with a forecast near enough"]
    return got | {"words": tide.card_words(got, now)}, []


def day_by_day(ev, row: dict, tz: str, now: datetime, asked: bool, fn=None) -> tuple[list[dict], list[str]]:
    """"""
    long = len(day_windows(max(ev.start, now), ev.end, ZoneInfo(tz), 3)) > 1
    past_years = row.get("basis") == "history"          # what past years did, used when no model had a number for the window
    if not (asked and long or row.get("p") is None or past_years):
        return [], []
    days, whole, gaps = (fn or by_day)(ev, tz, now)
    for d in days:
        k = official_k(d, row, ev.kind, tz)
        if k is not None:
            d["official_k"] = k
    if whole is not None and (row.get("p") is None or past_years and not any(SHORT in g for g in gaps)):
        row |= {"p": whole, "basis": "days", "source": {"product": f"the chance on at least one of {len(days)} {'nights' if days[0].get('night') else 'days'}, "
                                                        "from the Blend and the three ensembles; untested over a stretch this long"}}
    return (days if long else []), gaps


def official_k(d: dict, row: dict, kind: str, tz: str) -> float | None:
    if kind not in ("temp_min", "temp_max"):
        return None
    for x in (row.get("official") or {}).get("periods") or []:
        t = datetime.fromisoformat(str(x["start"]).replace("Z", "+00:00")).astimezone(ZoneInfo(tz))
        eve = (t - timedelta(hours=6)).date().isoformat()         # a night period read after midnight still belongs to the evening before
        if bool(x.get("daytime")) == (kind == "temp_max") and x.get("temperature_k") is not None and (eve if kind == "temp_min" else t.date().isoformat()) == d["day"]:
            return x["temperature_k"]
    return None


def add(q: dict, rows: list[dict], now: datetime, by_day_fn=None, before_fn=None, gusts_fn=None, water_fn=None) -> None:
    """Put what the question asks for on each event's row (`by_day`, `before`, `gusts`, `water`); a failure is a gap, never a stop."""
    from bb import events
    w = wants(q)
    for ev_json, row in zip(q["events"], rows):
        tz = ev_json["window"].get("tz") or "America/New_York"
        jobs = [("by_day", lambda ev: day_by_day(ev, row, tz, now, "daily" in w, by_day_fn))]
        if "change" in w and ev_json is q["events"][0]:            # one line is enough, and each takes half a minute
            jobs.append(("before", lambda ev: (before_fn or before)(ev, q["question"], tz, now)))
        if ev_json.get("variable") == "wind_gust":
            jobs.append(("gusts", lambda ev: (gusts_fn or gusts)(ev, q["question"], tz, now, "change" in w)))
        if "flood" in askcheck.kinds(q.get("question") or "") and ev_json is q["events"][0]:
            jobs.append(("water", lambda ev: (water_fn or water)(ev, now)))
        for key, job in jobs:
            try:
                got, gaps = job(events.parse(ev_json))
            except Exception as x:  # noqa: BLE001
                got, gaps = None, [f"{key}: {type(x).__name__}: {x}"[:140]]
            row["gaps"] += gaps
            if got:
                row[key] = got


def day_words(d: dict) -> str:
    """"""
    from bb import render, units
    t = datetime.fromisoformat(d["day"])
    k = d.get("official_k", d.get("typical_k"))
    temp = f" ({'low' if d.get('night') else 'high'} {'' if 'official_k' in d else 'about '}{units.render(k, 'temperature')})" if k is not None else ""
    return f"{t:%a}{' night' if d.get('night') else ''} {t:%-d %b} {render.display_pct(d['p'])}%{temp}"


def say(row: dict, tz: str = "America/New_York") -> str:
    """The extras in the quick pull's words for a chat (bb.chat.quick_summary)."""
    from bb import render, units
    out = ""
    g = row.get("gusts")
    if g:
        mph = lambda ms: units.render(ms, "speed", 0)  # noqa: E731
        out += "; the Weather Service's top gust: " + ", ".join(
            f"{datetime.fromisoformat(d['day']):%a %-d %b} {mph(d['ms'])}" + (f" ({mph(d['was_ms'])} {g['when']})" if d.get("was_ms") is not None else "") for d in g["days"])
    if row.get("water"):
        out += "; " + row["water"]["words"]
    if row.get("by_day"):
        out += "; day by day: " + ", ".join(day_words(d) for d in row["by_day"])
        far = [d for d in row["by_day"] if d.get("sure") == "rough"]
        if far:
            out += f" (rough from {datetime.fromisoformat(far[0]['day']):%a %-d %b} on)"
    b = row.get("before")
    if b:
        run = lambda t: f"{datetime.fromisoformat(t.replace('Z', '+00:00')).astimezone(ZoneInfo(tz)):%-I %p %a}"  # noqa: E731
        out += (f"; since {b['when']}, by the American ensemble alone: {render.display_pct(b['p'])}% then (its {run(b['init_utc'])} run), "
                f"{render.display_pct(b['now_p'])}% now (its {run(b['now_init_utc'])} run)")
    for g in row.get("gaps") or []:
        if g.startswith(("earlier run:", "earlier gusts:", "tide:", "day by day:")):
            out += f"; {g}"
    return out
