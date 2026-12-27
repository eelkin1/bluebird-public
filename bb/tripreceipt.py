"""Every trip ends with its receipt (step 4 P1 segment 6, JC-P1-5): what Bluebird said, what happened, and whether it beat
the official forecast. One card part on the trip's Past plans entry and one push."""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, events, grib, outcomes, planpush, pushwords, render, units

VERDICTS = {"both_right": "Both were right.", "we_won": "Bluebird was right and the official forecast wasn't.",
            "they_won": "The official forecast was right and Bluebird wasn't.", "both_wrong": "Both were wrong.",
            "no_lean": "Bluebird sat near even odds, so it wasn't right or wrong."}
ONE_DAY = " on the likeliest day"
UNIT = {"snow": "m", "rain": "m", "wind": "m s-1", "cold": "K"}


def cfg() -> dict:
    return config.load("receipts")["every_trip"]


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def due(now: datetime, root: Path) -> list[dict]:
    """Trips that are over, have no finished receipt and aren't set up by hand."""
    from bb import plans, receipt
    c = cfg()
    by_hand = {r["plan"] for r in config.load("receipts").get("receipts") or []}
    out = []
    for p in plans.read_registry(root).values():
        if p.get("status") not in ("active", "ended") or p.get("type") not in c["types"] or p["id"] in by_hand:
            continue
        over = now - _t(p["end"])
        if timedelta(hours=c["settle_h"]) <= over <= timedelta(days=c["look_back_days"]) and not (receipt.read(p["id"], root) or {}).get("complete"):
            out.append(p)
    return out


def _when(utc: str, tz: ZoneInfo) -> str:
    at = _t(utc).astimezone(tz)
    return f"{at:%a} {at.day} {at:%b}, {at.strftime('%I').lstrip('0')}:{at:%M} {at.strftime('%p').lower()}"


# ----- what Bluebird said --------------------------------------------------------------------------
def said(plan: dict, root: Path) -> dict | None:
    """{"at_utc", "late", "p": {group: chance}, "at": {group: when}, "one_day": [groups]}: the last record before the trip with
    any number for it, else the first after. Snow takes the newest whole-stay chance on that same side of the start, so a
    number from after the trip began never replaces one from before. `one_day`: the chance is the likeliest day's.
    `days`: {group: {date: chance}} for all but snow."""
    from bb import wants
    c, start = cfg(), _t(plan["start"])
    recs = [r for r in wants.records(root, _t(plan["end"])) if r.get("at_utc")]
    before = [r for r in recs if _t(r["at_utc"]) <= start]
    after = [r for r in recs if start < _t(r["at_utc"]) <= start + timedelta(hours=c["first_seen_h"])]
    many = len(trip_days(plan)) > 1
    for late, side in ((False, before[::-1]), (True, after)):
        stay = next(((r["at_utc"], v) for r in side if (v := wants._stay(plan, r, "snow")) is not None), None)
        newest, p, days = None, {}, []
        for rec in side:
            days = wants._days(plan, rec, c["groups"])
            p = {g: float(v) for g in c["groups"] if (v := wants._best(days, g)) is not None}
            if p:
                newest = rec["at_utc"]
                break
        at = dict.fromkeys(p, newest)
        if stay and "snow" in c["groups"]:
            at["snow"], p["snow"] = stay[0], float(stay[1])
        if p:
            return {"at_utc": newest or stay[0], "late": late, "p": p, "at": at,
                    "one_day": [g for g in p if many and not (g == "snow" and stay)],
                    "days": {g: {d["date"]: float(d[g]["p"]) for d in days if d.get(g) and d[g]["p"] is not None}
                             for g in p if g != "snow"}}
    return None


# ----- what happened -------------------------------------------------------------------------------
def _event(plan: dict, group: str, a: datetime, b: datetime, place: dict | None = None) -> dict:
    var, op = planpush.GROUP_VAR[group]
    pl = plan["place"]
    return {"id": group, "variable": var, "statistic": {"cold": "min", "wind": "max"}.get(group, "total"), "wording": "",
            "place": {"kind": "point", "station": "", "name": pl["name"], "lat": pl["lat"], "lon": pl["lon"], **(place or {})},
            "threshold": {"op": op, "units": UNIT[group], "value": planpush.group_line(group)},
            "window": {"start_utc": _utc(a), "end_utc": _utc(b), "tz": plan.get("tz") or "America/New_York"}}


def trip_days(plan: dict) -> list[date]:
    tz = ZoneInfo(plan.get("tz") or "America/New_York")
    a, b = _t(plan["start"]).astimezone(tz).date(), (_t(plan["end"]) - timedelta(minutes=1)).astimezone(tz).date()
    return [a + timedelta(days=k) for k in range((b - a).days + 1)]


def _climate_day(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc) + outcomes.LST


def snow_window(plan: dict, day_ends_h: int) -> tuple[datetime, datetime]:
    """The station's own days that hold the whole trip, so no report is cut."""
    off = timedelta(hours=day_ends_h - 24)
    day0 = lambda t: _climate_day((t.astimezone(timezone.utc) - outcomes.LST - off).date()) + off
    return day0(_t(plan["start"])), day0(_t(plan["end"]) - timedelta(minutes=1)) + timedelta(days=1)


def happened(plan: dict, group: str, now: datetime, get, day: date | None = None) -> dict | None:
    """{"hit", "value" (SI), "source", "why"}; None while a report may still come. Snow over the whole trip, the rest on `day`."""
    if group == "snow":
        from bb import watchspots
        tried: list[str] = []
        while len(tried) < cfg()["snow_stations"]:       # a volunteer who missed a morning: the next nearest answers instead
            try:
                st = watchspots.snow_station(float(plan["place"]["lat"]), float(plan["place"]["lon"]), now, get, tuple(tried))
            except Exception:  # noqa: BLE001 - no answer is a gap, asked again next time
                return None
            if not st:
                break
            o = _decide(_event(plan, group, *snow_window(plan, int(st.get("day_ends_h", 24))), {"snow_station": st}), now, get)
            if o and o["hit"] is not None:
                return o
            tried.append(st["id"])
        return None if tried else {"hit": None, "value": None, "source": None, "why": "no snow station close enough"}
    return _decide(_event(plan, group, _climate_day(day), _climate_day(day) + timedelta(days=1)), now, get)


def _decide(ev: dict, now: datetime, get) -> dict | None:
    o = outcomes.decide(ev, events.classify(ev), now, get)
    if o is None:
        return None
    ok = o["status"] == "verified"
    return {"hit": o["hit"] if ok else None, "value": o.get("value"), "source": o.get("source"), "why": None if ok else o["reason"]}


# ----- the official forecast -----------------------------------------------------------------------
def official(plan: dict, group: str, made: datetime, saved: list[dict], day: date | None = None) -> dict | None:
    """The Weather Service's side: snow over the whole trip, the rest on `day`."""
    from bb import officialcall
    if group == "snow":
        return officialcall.for_event(saved, _event(plan, group, _t(plan["start"]), _t(plan["end"])), made)
    return officialcall.for_event(saved, _event(plan, group, _climate_day(day), _climate_day(day) + timedelta(days=1)), made)


# ----- the words -----------------------------------------------------------------------------------
def _measured(group: str, value: float | None, hit: bool | None) -> str:
    if value is None:
        return "not known"
    return {"snow": lambda: "no snow" if value < 0.00127 else f"{units.render(value, 'length', 1)} of snow",
            "rain": lambda: "no rain" if value < 0.000127 else f"{units.render(value, 'length', 1)} of rain" if value >= 0.00254 else "a little rain",
            "wind": lambda: f"gusts to {units.render(value, 'speed', 0)}", "cold": lambda: f"a low of {units.render(value, 'temperature', 0)}"}[group]()


def _line_of(group: str) -> str:
    var, op = planpush.GROUP_VAR[group]
    return pushwords.phrase({"variable": var, "threshold": {"op": op, "value": planpush.group_line(group)}, "wording": ""})


def row(group: str, p: float, at_utc: str, hap: dict, off: dict | None, one_day: bool = False, day: date | None = None) -> dict:
    from bb import officialcall
    hit = hap["hit"]
    return {"group": group, "what": _line_of(group) + (f" on {day:%a} {day.day} {day:%b}" if day else ""), "pct": render.display_pct(p), "said_utc": at_utc, "one_day": one_day,
            "happened": hit, "measured": _measured(group, hap["value"], hit), "why": hap.get("why"),
            "official": None if off is None else {"words": off["words"], "yes": off["yes"], "made_utc": off["made_utc"],
                                                  "right": None if hit is None else off["yes"] == hit},
            "against_official": None if hit is None else officialcall.verdict(p, off, hit)}


def row_words(r: dict, when: str = "") -> str:
    """One line of the receipt: what was said, what happened, who was right. `when`: only for a number of another time."""
    out = f"{r['what'][:1].upper() + r['what'][1:]}: Bluebird said {r['pct']}%{ONE_DAY if r.get('one_day') else ''}{when and f' ({when})'}. "
    out += f"It got {r['measured']}." if r["happened"] is not None else f"What happened isn't known ({r['why'] or 'no report'})."
    if r["official"]:
        out += f" The Weather Service said {r['official']['words']}."
        if r["against_official"]:
            out += " " + VERDICTS[r["against_official"]]
    return out


def push_line(place: str, r: dict | None) -> str:
    """"""
    head = f"{pushwords.place(place)} trip, how we did: "
    if r is None:
        return head + "a quiet one, as forecast. Tap for the receipt."
    must = [head + f"we said {r['pct']}%{ONE_DAY if r.get('one_day') else ''} for {r['what']}; it got {r['measured']}."]
    extra = []
    if r.get("official") and not r.get("beside"):            # set beside another day's number, it would mislead here
        extra = [f"The Weather Service said {r['official']['words']}."]
        extra += [VERDICTS[r["against_official"]]] if r["against_official"] in ("we_won", "they_won", "both_wrong") else []
    return pushwords.fit(must, extra)


def _or(groups: list[str]) -> str:
    return groups[0] if len(groups) == 1 else ", ".join(groups[:-1]) + " or " + groups[-1]


def compose(plan: dict, said_: dict | None, rows: list[dict], complete: bool, now: datetime, unknown: list[str] = ()) -> dict:
    """`unknown`: small chances whose weather no station settled. With any, the trip is never called quiet."""
    place = pushwords.place(plan["place"]["name"])
    if said_ is None:
        lines = ["Bluebird had no odds for this trip, so there is nothing to grade."]
    else:
        tz = plan.get("tz") or "America/New_York"
        when = _when(said_["at_utc"], ZoneInfo(tz))
        lines = [f"Bluebird's {'first numbers, after the trip had begun' if said_['late'] else 'last numbers before the trip'} ({when}) against what was measured nearby."]
        lines += [row_words(r, "" if r["said_utc"] == said_["at_utc"] else _when(r["said_utc"], ZoneInfo(tz))) for r in rows]
        if unknown:
            lines.append(f"No station nearby settled the {_or(unknown)}, so it isn't graded.")
        elif not rows:
            lines.append("No rough weather was forecast and none was measured.")
    top = next((r for r in rows if r["happened"] is not None), None)
    return {"schema": "receipt.v2", "plan_id": plan["id"], "title": f"How {place} turned out", "lines": lines, "rows": rows,
            "complete": complete, "ended_utc": plan["end"], "written_utc": _utc(now),
            # nothing to say, nothing pushed: no odds were given, or no report ever came
            "push": push_line(plan["place"]["name"], top) if complete and said_ is not None and (top or not (rows or unknown)) else None}


def build(plan: dict, now: datetime, root: Path, get=grib.http_get, saved: list[dict] | None = None) -> dict | None:
    """The receipt as it stands; None while nothing has come in yet."""
    from bb import officialcall, wants
    c = cfg()
    s = said(plan, root)
    late = now >= _t(plan["end"]) + timedelta(days=c["give_up_days"])
    if s is None:
        return compose(plan, None, [], True, now)
    saved = officialcall.saved(root) if saved is None else saved
    want = wants.want_for(plan, _t(plan["start"])) or {}
    wanted = [g for g in want.get("groups") or [] if g in s["p"]] if want.get("prefer") == "yes" else []
    rows, unknown, complete = [], [], True
    many = len(trip_days(plan)) > 1
    for g in sorted(s["p"], key=lambda g: (g not in wanted, -s["p"][g])):
        chances = {None: s["p"][g]} if g == "snow" else {date.fromisoformat(d): p for d, p in s["days"][g].items()}
        top, shown, silent = max(chances, key=chances.get), [], False
        for d, p in chances.items():
            hap = happened(plan, g, now, get, d)
            if hap is None:
                if not late:
                    complete = False
                    continue
                hap = {"hit": None, "value": None, "why": "no report came in"}
            silent |= hap["hit"] is None
            if hap["hit"] or (d is not None and p >= c["show_day_from"]) or (d == top and (g in wanted or p >= c["show_from"])):
                shown.append((d != top, d, row(g, p, s["at"][g], hap, official(plan, g, _t(s["at"][g]), saved, d),
                                               g in s["one_day"] and d is None, d if many else None)))
        rows += [r for *_, r in sorted(shown, key=lambda x: x[:2])]
        if silent and not shown:
            unknown.append(g)
    return compose(plan, s, rows, complete, now, unknown) if rows or complete else None


def beside(rec: dict, plan: dict, root: Path, saved: list[dict] | None = None) -> dict:
    """A hand-made receipt (bb.receipt) with the same comparison"""
    from bb import officialcall
    saved = officialcall.saved(root) if saved is None else saved
    total, inner, start = rec["total_snow_m"], rec["inner_snow_m"], _t(plan["start"])
    rows = []
    for thr in sorted({i["threshold_si"] for r in rec["said"] for i in r["items"]}, reverse=True):
        ev = _event(plan, "snow", start, _t(plan["end"]))
        ev["threshold"]["value"] = thr
        pts = [(r["made_utc"], i["pct"]) for r in rec["said"] for i in r["items"] if i["threshold_si"] == thr]
        last = max((x for x in pts if _t(x[0]) < start), default=min(pts))
        pair = officialcall.nearest_pair(saved, ev, [t for t, _ in pts])
        beside_ = (pair[0], dict(pts)[pair[0]], pair[1]) if pair else None
        # the text's own rule: reports wholly inside the trip settle a yes, all of them together a no
        hit = True if inner >= thr - 1e-9 else None if rec["missing"] or total >= thr - 1e-9 else False
        t, pct, off = beside_ or (*last, None)
        r = row("snow", last[1] / 100, last[0], {"hit": hit, "value": total}, None)
        r["what"] = pushwords.phrase({"variable": "snow_depth_new", "threshold": {"op": ">=", "value": thr}})
        if off:
            r["official"] = {"words": off["words"], "yes": off["yes"], "made_utc": off["made_utc"], "right": None if hit is None else off["yes"] == hit}
            r["against_official"] = None if hit is None else officialcall.verdict(pct / 100, off, hit)
            r["beside"] = {"pct": pct, "said_utc": t}
        rows.append(r)
    lines = list(rec["lines"])
    top = rows[0] if rows else None
    if top and top["official"]:
        tz = ZoneInfo(plan.get("tz") or "America/New_York")
        lines.append(f"The official forecast on {_when(top['official']['made_utc'], tz)}: {top['official']['words']}. Bluebird's nearest number, "
                     f"{_when(top['beside']['said_utc'], tz)}: {top['beside']['pct']}% for {top['what']}."
                     + (f" {VERDICTS[top['against_official']]}" if top["against_official"] else ""))
    push = push_line(plan["place"]["name"], top) if rec["complete"] and top and top["happened"] is not None else None
    return {**rec, "lines": lines, "rows": rows, "push": push, "ended_utc": plan["end"]}


def update(now: datetime, root: Path, get=grib.http_get, dry_run: bool = False) -> list[str]:
    """Write or refresh the receipt of every trip that is over. Returns the plan ids that changed."""
    from bb import receipt
    if now.hour % int(cfg()["every_h"]):
        return []
    changed = []
    for plan in due(now, root):
        try:
            rec, old = build(plan, now, root, get), receipt.read(plan["id"], root)
        except Exception as e:  # noqa: BLE001 - one trip's trouble never holds up another's receipt; tried again next time
            print(f"bb.tripreceipt: {plan['id']}: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        if rec is None or (old and {k: old.get(k) for k in ("lines", "complete")} == {k: rec[k] for k in ("lines", "complete")}):
            continue
        if not dry_run:
            p = receipt.path_for(plan["id"], root)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(rec, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        changed.append(plan["id"])
    return changed


def pushable(told: set[str], now: datetime, root: Path) -> list[dict]:
    """[{"plan", "line"}]"""
    out = []
    for f in sorted((root / config.load("receipts")["out_dir"]).glob("*.json")):
        try:
            r = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if r.get("push") and r.get("complete") and r["plan_id"] not in told \
                and now - _t(r["ended_utc"]) <= timedelta(days=cfg()["push_within_days"]):
            out.append({"plan": r["plan_id"], "line": r["push"]})
    return out
