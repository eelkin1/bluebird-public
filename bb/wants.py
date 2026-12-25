"""    python -m bb.wants [--now UTC]          (prints the payloads)
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config  # noqa: E402


def settings() -> dict:
    return config.load("wants")


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s) -> datetime | None:
    try:
        return datetime.strptime(str(s), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def want_for(p: dict, now: datetime) -> dict | None:
    if isinstance(p.get("want"), dict):
        return p["want"]
    c = settings()
    start = _parse(p.get("start")) or now
    season = "cold" if start.month in c["cold_months"] else "warm"
    return ((c["defaults"].get(p.get("type")) or {}).get(season))


def wants_snow(p: dict | None, now: datetime | None = None) -> bool:
    """"""
    w = want_for(p or {}, now or datetime.now(timezone.utc)) or {}
    return w.get("prefer") == "yes" and "snow" in (w.get("groups") or [])


def records(root: Path, now: datetime) -> list[dict]:
    """The Standing Watch records of the last `series_days`, oldest first (refresh and morning runs)."""
    since = _utc(now - timedelta(days=int(settings()["series_days"])))
    out = []
    for p in list((root / "watch" / "refresh").glob("w*.json")) + list((root / "watch" / "runs").glob("m*.json")):
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        at = d.get("at_utc") or ""
        if since <= at <= _utc(now):
            out.append(d)
    return sorted(out, key=lambda d: d["at_utc"])


SAME_PLACE_DEG = 0.06         # the watch rounds a plan's place to 0.1 degree at most


def _ends(p: dict) -> list[dict]:
    """The plan's own places: where it is, and where it goes (a flight's landing airport)."""
    return [x for x in (p.get("place"), p.get("to")) if isinstance(x, dict) and x.get("lat") is not None]


def _row(p: dict, end: dict, rec: dict) -> dict | None:
    """The record's place row that covers this end of the plan"""
    from bb import watch
    rows = [pl for pl in rec.get("places") or [] if pl.get("id")]
    own = next((pl for pl in rows if pl.get("covered_by") and pl.get("plan_id") == p["id"]), None)
    if own:
        return own
    for pl in rows:
        if pl.get("lat") is not None and abs(pl["lat"] - end["lat"]) <= SAME_PLACE_DEG and abs(pl["lon"] - end["lon"]) <= SAME_PLACE_DEG:
            return pl
    same = watch.row_at(rec, end["lat"], end["lon"])
    if same:
        return same
    lp = watch.line_place(end["lat"], end["lon"])
    near = next((pl for pl in rows if lp and pl["id"] == lp and pl.get("role") == "home"), None)   # never a flight's airport
    if near or end is not p.get("place"):
        return near
    return next((pl for pl in rows if pl.get("plan_id") == p["id"] and pl.get("lat") is None), None)      # an older record


def _place_id(p: dict, rec: dict) -> str | None:
    ends = _ends(p)
    row = _row(p, ends[0], rec) if ends else None
    return row["id"] if row else None


TRIP_HAZARD = {"snow": "snow_lo", "snow_major": "snow_hi"}      # a want group -> the trip line's own number


def _days(p: dict, rec: dict, groups: list[str]) -> list[dict]:
    """Per local day of the plan: the chance for each group and its line, the worse of the two airports for a flight. Snow
    shows the trip line's own number (rec["trip_days"], three ensembles with the Blend) where the record has it; the rest
    show the watch's. On a trip, a day partly gone shows only a number that counts what already fell: never the chance in
    what is left of it. For any other plan, what is left of the day is what matters."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(p.get("tz") or "America/New_York")
    s, e = _parse(p.get("start")), _parse(p.get("end"))
    if s is None or e is None:
        return []
    first, last = s.astimezone(tz).date().isoformat(), e.astimezone(tz).date().isoformat()
    pids = {r["id"] for r in (_row(p, x, rec) for x in _ends(p)) if r}
    out: dict[str, dict] = {}
    own = {(r.get("place"), r["date"]): r for r in rec.get("trip_days") or [] if str(r.get("basis") or "").startswith("ensembles")}
    for w in rec.get("wires") or []:
        if w.get("place") not in pids or w.get("group") not in groups or not (first <= w.get("date", "") <= last):
            continue
        mine = (own.get((w["place"], w["date"])) or {}).get(TRIP_HAZARD.get(w["group"]))
        if mine is None and w.get("partial") and p.get("type") == "trip":
            continue
        cell = {"p": w.get("p") if mine is None else round(mine, 4), "line": w.get("line"),
                "source": w.get("source") if mine is None else "ensembles", "untested": bool(w.get("untested"))}
        row = out.setdefault(w["date"], {"date": w["date"]})
        if w["group"] not in row or (cell["p"] or 0) > (row[w["group"]]["p"] or 0):
            row[w["group"]] = cell
    return [out[k] for k in sorted(out)]


def _no_odds_yet(p: dict, rec: dict, groups: list[str], now: datetime) -> str:
    """Why a plan has no odds yet, with the day they start: never a bare "not covered"."""
    from bb import watch
    from zoneinfo import ZoneInfo
    ends = _ends(p)
    if ends and not any(watch._in_box(x["lat"], x["lon"]) for x in ends):
        return "Bluebird's odds stop at the lower 48 states, so it can't watch the weather here."
    dates = [w["date"] for w in rec.get("wires") or [] if w.get("group") in groups and w.get("date")]
    start = _parse(p.get("start"))
    if dates and start and rec.get("local_date"):
        day = start.astimezone(ZoneInfo(p.get("tz") or "America/New_York")).date()
        opens = day - (date.fromisoformat(max(dates)) - date.fromisoformat(rec["local_date"]))
        if opens > date.fromisoformat(rec["local_date"]):
            return f"Too early for odds. They start {opens.strftime('%a')} {opens.day} {opens.strftime('%b')}."
    return "The first odds come with the next hourly check."


def _measured_at(p: dict, rec: dict) -> str | None:
    """Where the odds are measured, when that isn't the plan's own spot ("Boston Logan (KBOS)")."""
    ends = _ends(p)
    row = _row(p, ends[0], rec) if ends else None
    if not row or row.get("lat") is None or row.get("plan_id") == p["id"]:
        return None
    here = abs(row["lat"] - ends[0]["lat"]) <= 0.02 and abs(row["lon"] - ends[0]["lon"]) <= 0.02
    return None if here else row.get("name")


def _stay(p: dict, rec: dict, group: str) -> float | None:
    """The whole stay's chance in that record, for a trip; None when the record has none."""
    row = next((r for r in rec.get("trip_days") or [] if r.get("plan_id") == p["id"] and r.get("date") == "stay"), None)
    return (row or {}).get(TRIP_HAZARD.get(group)) if p.get("type") == "trip" else None


def _chance(p: dict, rec: dict, days: list[dict], group: str) -> float | None:
    """The one chance a wanted-weather plan is about: the whole stay's where the record has it, else the best day's."""
    v = _stay(p, rec, group)
    return _best(days, group) if v is None else v


def _best(days: list[dict], group: str) -> float | None:
    ps = [d[group]["p"] for d in days if d.get(group) and d[group]["p"] is not None]
    return max(ps) if ps else None


def _share(days: list[dict], groups: list[str]) -> float | None:
    """The largest p / line over the plan's days and groups (1.0 = at its push line)."""
    shares = [d[g]["p"] / d[g]["line"] for d in days for g in groups
              if d.get(g) and d[g]["p"] is not None and d[g].get("line")]
    return max(shares) if shares else None


def _status(want: dict | None, days: list[dict], where: str = "the airport", chance: float | None = None,
            left: float | None = None, flight: bool = True, why_none: str = "") -> tuple[str, dict | None]:
    c = settings()["words"]
    if not want:
        return "No particular weather wanted: status only.", None
    if want["prefer"] == "yes":
        best = _best(days, want["groups"][0]) if chance is None else chance
        if best is None:
            return why_none, None
        if left is not None and best >= c["fallen"]["whole"] and left < c["fallen"]["left"]:
            return c["fallen"]["text"].format(what=want["what"]), None
        for lo, text in c["wanted"]:
            if best >= lo - 1e-9:
                return text.format(what=want["what"], What=want["what"].capitalize()), None
    share = _share(days, want["groups"])
    if share is None:
        return why_none, None
    for lo, level, text in c["meter" if flight else "meter_other"]:
        if share >= lo - 1e-9:
            return text, {"level": level, "share": round(share, 2), "groups": want["groups"],
                          "label": f"Weather at {where} only; not airline delays." if flight else f"Weather at {where} that day"}
    return "", None


def _outcome(p: dict, root: Path, pid: str | None, groups: list[str]) -> list[dict]:
    if not pid:
        return []
    out = []
    for f in sorted((root / "ledger").glob("*/*/*/*.jsonl")):
        for line in f.read_text().splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            ev = str(d.get("event") or "")
            if d.get("kind") != "outcome_event" or not ev.startswith(f"watch:{pid}:"):
                continue
            parts = ev.split(":")
            if len(parts) >= 4 and parts[3] in groups:
                out.append({"date": parts[2], "group": parts[3], "happened": bool(d.get("hit"))})
    uniq = {(o["date"], o["group"]): o for o in out}
    return [uniq[k] for k in sorted(uniq)]


def _with_gaps(points: list[dict]) -> list[dict]:
    """A null value where a stretch longer than config/pictures.yaml `gap_h` begins: the page breaks the line there."""
    gap = timedelta(hours=float(config.load("pictures")["gap_h"]))
    out: list[dict] = []
    for x in points:
        if out and _parse(x["at_utc"]) - _parse(out[-1]["at_utc"]) > gap:
            out.append({"at_utc": out[-1]["at_utc"], "value": None})
        out.append(x)
    return out


def _wind_words(p: dict, rec: dict, days: list[dict], groups: list[str]) -> str:
    """Beside a wind number at a town: what the Weather Service says for those days, else that the Blend can read low there."""
    from bb import watch
    row = _row(p, _ends(p)[0], rec) if "wind" in groups and any(d.get("wind") for d in days) else None
    if not row or row.get("lat") is None or watch.at_station(row["lat"], row["lon"]):
        return ""
    on = {d["date"] for d in days}
    said = list(dict.fromkeys(f["what"] for f in rec.get("flags") or [] if f["group"] == "wind" and f["place"] in (row.get("covered_by"), row["id"])
                              and f["date"] in on))
    return f" Wind: {'; '.join(said)}." if said else " The chance of strong wind can read low away from airports."


def _official(p: dict, rec: dict, days_of: dict, groups: list[str]) -> list[str]:
    """The Weather Service's products and gust forecasts standing at the plan's own places on its days."""
    ids = {i for x in _ends(p) if (r := _row(p, x, rec)) for i in (r["id"], r.get("covered_by")) if i}
    return list(dict.fromkeys(f["what"] for f in rec.get("flags") or [] if f.get("source") in ("nws", "nws_grid") and f["place"] in ids
                              and f["group"] in groups + ["coastal"] and days_of["first"] <= f["date"] <= days_of["last"]))


def _never_a_false_calm(p: dict, rec: dict, groups: list[str], status: str, meter: dict | None) -> tuple[str, dict | None]:
    """"""
    from bb import lastgood, watch
    from zoneinfo import ZoneInfo
    s, e = _parse(p.get("start")), _parse(p.get("end"))
    if s is None or e is None or (meter or {}).get("level") == "high":
        return status, meter
    tz = ZoneInfo(p.get("tz") or "America/New_York")
    said = _official(p, rec, {"first": s.astimezone(tz).date().isoformat(), "last": e.astimezone(tz).date().isoformat()}, groups)
    level = "high" if any(watch.is_warning(x) for x in said) else "watch" if said else "low"
    table = settings()["words"]["meter" if p.get("type") == "flight" else "meter_other"]
    if level != "low" and (meter is None or meter["level"] == "low" or level == "high"):
        text = next(t for _, lv, t in table if lv == level)
        base = meter or {"share": None, "groups": groups, "label": "Weather there that day"}
        return f"{text}: {'; '.join(said)}", dict(base, level=level)
    if lastgood.blind(rec) and (meter is None or meter["level"] == "low"):
        return settings()["words"]["blind"], None
    return status, meter


def payload(p: dict, now: datetime, root: Path, recs: list[dict], hours: list[dict] | None = None) -> dict:
    from bb import plans, whereabouts
    want = want_for(p, now)
    groups = (want or {}).get("groups") or []
    snowy = wants_snow(p, now)
    latest = recs[-1] if recs else {}
    days = _days(p, latest, groups)
    ended = (_parse(p.get("end")) or now) < now
    answer = None if ended or not snowy else _answer(p, root)
    chance = answer["p"] if answer and answer.get("p") is not None else \
        _chance(p, latest, days, groups[0]) if groups else None
    trip, flight = p.get("type") == "trip", p.get("type") == "flight"
    names = [x["name"] for x in _ends(p) if x.get("name") and (not latest or _row(p, x, latest))]
    where = " and ".join(names) or (p.get("place") or {}).get("name") or "the airport"
    status, meter = _status(want, days, where, chance,
                           _best(days, groups[0]) if trip and groups and (_parse(p.get("start")) or now) < now - timedelta(hours=12) else None,
                           flight, _no_odds_yet(p, latest, groups, now))
    if groups and want.get("prefer") != "yes" and not ended:
        status, meter = _never_a_false_calm(p, latest, groups, status, meter)
    if trip and meter:
        meter["label"] = f"Weather at {where} during your stay"
    wind = _wind_words(p, latest, days, groups)
    wind = "" if wind and all(x in status for x in wind.removeprefix(" Wind: ").rstrip(".").split("; ")) else wind     # said already
    status = (status.rstrip(".") + "." if wind and status else status) + wind
    points = []
    for r in recs:
        d = _days(p, r, groups)
        v = _chance(p, r, d, groups[0]) if (want or {}).get("prefer") == "yes" else _share(d, groups)
        points.append((r["at_utc"], v, _stay(p, r, groups[0]) if groups else None))
    whole = (want or {}).get("prefer") == "yes" and any(x[2] is not None for x in points)
    series = [{"at_utc": at, "value": round(v, 3)} for at, any_, stay in points if (v := stay if whole else any_) is not None]
    series = _with_gaps(series)
    from bb import watch
    pl = p.get("place") or {}
    pid = _place_id(p, latest) or (watch.line_place(pl["lat"], pl["lon"]) if pl.get("lat") is not None else None) or p["id"]
    # the stay's pictures belong to a trip with its own row: another place's stay covers other days
    own = pid if trip and any(r.get("id") == pid and r.get("plan_id") == p["id"] for r in latest.get("places") or []) else None
    outcome = _outcome(p, root, pid, groups) if ended else []
    if ended:
        hit = [o for o in outcome if o["happened"]]
        status = ("Over. " + (f"{want['what'].capitalize()} happened on {len({o['date'] for o in hit})} day(s)."
                              if hit else f"No {want['what']} on record." if want and outcome else "Not scored."))
    tz = p.get("tz") or whereabouts.tz(now, root=root)
    dots = None if ended or not snowy else _dots(own, latest)
    band = None if ended or not snowy else _band(own, latest)
    changed = None if ended or not snowy else _changed(own, recs, groups, days)
    return {"plan_id": p["id"], "type": p.get("type"), "title": plans.describe(p, tz),
            "spot": {k: pl.get(k) for k in ("name", "lat", "lon")} if pl.get("lat") is not None else None, "start": p.get("start"),
            "end": p.get("end"), "want": want, "status_line": status, "meter": meter if not ended else None,
            "days": days, "series": {"what": "whole stay" if whole else "best chance" if (want or {}).get("prefer") == "yes" else "share of line",
                                     "points": series},
            "chart": None if ended else _place_id(p, latest),
            "at_home": any(r.get("covered_by") in {h["id"] for h in latest["places"] if h.get("role") == "home"} and r.get("plan_id") == p["id"]
                           for r in latest.get("places") or []),
            "ended": ended, "outcome": outcome, "as_of_utc": latest.get("at_utc"),
            "receipt": _receipt(p["id"], root) if ended else None, "dots": dots, "band": band,
            "changed": changed, "answer": answer, "hours": None if ended else hours or None,
            "measured_at": None if ended or flight or not days else _measured_at(p, latest)}


def _dots(pid: str | None, rec: dict) -> dict | None:
    """Step 3 C2: the stay's snow as 20 dots (bb.dots.pooled), from the same three ensembles as the trip line."""
    from bb import dots
    row = next((r for r in rec.get("trip_days") or [] if r.get("place") == pid and r.get("date") == "stay"
                and r.get("members_m")), None)
    if not row:
        return None
    hz = config.load("tripwires")["hazards"]
    d = dots.pooled(row["members_m"], min(hz["snow"]["event_m"].values()))
    if d:
        d["as_of_utc"] = rec.get("at_utc")
        d["by_model"] = dots.by_model(row["members_m"], d["line_m"], row.get("beside_m"))
    return d


def _band(pid: str | None, rec: dict) -> dict | None:
    """Step 3 C2: when snow falls over the stay (bb.dots.band_pooled), with the earliest reasonable start, from the
    same three ensembles as the trip line."""
    from bb import dots
    row = next((r for r in rec.get("trip_days") or [] if r.get("place") == pid and r.get("date") == "stay"
                and r.get("timing")), None)
    if not row:
        return None
    try:
        b = dots.band_pooled(row["timing"])
    except (KeyError, ValueError, TypeError, IndexError):     # a malformed record never stops the plan card
        return None
    if b:
        b["as_of_utc"] = rec.get("at_utc")
    return b


def _answer(p: dict, root: Path) -> dict | None:
    """Step 3 3.1: the plan's one answer (bb.answers) to its first snow question, as every surface shows it: the
    chance already rounded once (`shown`), the amount range, the timing, and which version."""
    from bb import answers
    try:
        qs = [q for q in answers.plan_questions(p) if q["kind"] == "snow_total"]
    except (KeyError, ValueError, TypeError):
        return None
    for q in sorted(qs, key=lambda q: q["line"]):
        doc = answers.get(q["id"], root)
        cur = (doc or {}).get("current")
        if not cur:
            continue
        h = cur["headline"]
        return {"question_id": q["id"], "line_m": q["line"], "p": h.get("p"), "shown": (cur.get("shown") or {}).get("p"),
                "amount": h.get("amount"), "window": h.get("window"), "lead": cur.get("lead"), "depth": cur["depth"],
                "version": cur.get("version"), "issued_utc": cur["issued_utc"], "inputs_utc": cur["inputs_utc"],
                "votes": {c: v.get("shown") for c, v in (cur.get("votes") or {}).items()},
                "team_earlier": next(({"shown": d.get("shown"), "at_utc": d.get("at_utc")}
                                      for d in cur.get("derived") or [] if d.get("id") == answers.TEAM_EARLIER), None)}
    return None


CHANGE_BACK_H = (20, 30)      # "yesterday": the newest record 20-30 hours before the latest


def _stay_now(pid: str | None, rec: dict) -> dict:
    """The stay's numbers a trip card shows"""
    from bb import dots
    row = next((r for r in rec.get("trip_days") or [] if r.get("place") == pid and r.get("date") == "stay"), None) or {}
    hz = config.load("tripwires")["hazards"]
    line = min(hz["snow"]["event_m"].values())
    out = {"chance": row.get("snow_lo"), "middle_m": None, "earliest_utc": None}
    try:
        d = dots.pooled(row["members_m"], line) if row.get("members_m") else None
        if d:
            out["middle_m"] = round((d["dots_m"][9] + d["dots_m"][10]) / 2, 4)
        b = dots.band_pooled(row["timing"]) if row.get("timing") else None
        if b:
            out["earliest_utc"] = b["earliest_utc"]
    except (KeyError, ValueError, TypeError, IndexError):
        pass
    return out


def _changed(pid: str | None, recs: list[dict], groups: list[str], days: list[dict] | None = None) -> dict | None:
    """Step 3 C2 (study A1, "what changed since yesterday")"""
    if not pid or not recs:
        return None
    latest = recs[-1]
    t1 = _parse(latest.get("at_utc"))
    if t1 is None:
        return None
    lo, hi = (t1 - timedelta(hours=CHANGE_BACK_H[1])), (t1 - timedelta(hours=CHANGE_BACK_H[0]))
    old = [r for r in recs if (t := _parse(r.get("at_utc"))) is not None and lo <= t <= hi]
    if not old:
        return None
    prev = old[-1]
    a, b = _stay_now(pid, prev), _stay_now(pid, latest)
    out = {"since_utc": prev["at_utc"], "as_of_utc": latest["at_utc"]}
    for k in ("chance", "middle_m", "earliest_utc"):
        if a[k] is not None and b[k] is not None:
            out[k] = {"then": a[k], "now": b[k]}
    mine = {d["date"] for d in days or []}       # never a day outside the plan
    if "chance" not in out:                       # no stay row: the best chance over the days both records cover
        def by_day(r: dict) -> dict:
            return {w["date"]: float(w["p"]) for w in r.get("wires") or []
                    if w.get("place") == pid and w.get("group") == groups[0] and w.get("p") is not None
                    and (days is None or w["date"] in mine)}
        da, db = by_day(prev), by_day(latest)
        both = set(da) & set(db)
        if both:
            out["best_day"] = {"then": max(da[d] for d in both), "now": max(db[d] for d in both)}
    return out if len(out) > 2 else None


def _receipt(pid: str, root: Path) -> dict | None:
    """How it turned out (bb.receipt; combined plan step 0): code's own lines, once written."""
    from bb import receipt
    try:
        return receipt.card_part(pid, root)
    except Exception:  # noqa: BLE001 - a bad receipt file never stops the plan card
        return None


def plan_cards(now: datetime, root: Path | None = None, version: str | None = None, writer: str = "wants", hours=None,
               only: str | None = None) -> list[dict]:
    """"""
    from bb import plans
    root = root or config.ROOT
    c = settings()
    recs = records(root, now)
    keep = now - timedelta(days=int(c["outcome_days"]))
    out = []
    for p in plans.read_registry(root).values():
        end = _parse(p.get("end"))
        if only and p["id"] != only:
            continue
        # "ended" (bb.plans, the morning after) keeps its card for outcome_days: how it turned out is still arriving
        if p.get("status") not in ("active", "ended") or end is None or end < keep or p.get("type") not in c["defaults"]:
            continue
        near = None
        if hours and end > now:
            try:
                near = hours(p, now)
            except Exception:  # noqa: BLE001 - the forecast service being down never stops the card
                near = None
        out.append(cards.validate_card({
            "card_id": f"trips/{p['id']}/plan", "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
            "stale_after_utc": _utc(now + timedelta(hours=26)), "desk_version": version or cards.desk_version(),
            "writer": writer, "model_runs": [], "payload": payload(p, now, root, recs, near)}))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.wants")
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    now = _parse(a.now) if a.now else datetime.now(timezone.utc)
    print(json.dumps([c["payload"] for c in plan_cards(now)], indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
