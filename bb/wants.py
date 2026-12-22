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


def _place_id(p: dict, rec: dict) -> str | None:
    for pl in rec.get("places") or []:
        if pl.get("plan_id") == p["id"]:
            return pl["id"]
    return None


TRIP_HAZARD = {"snow": "snow_lo", "snow_major": "snow_hi"}      # a want group -> the trip line's own number


def _days(p: dict, rec: dict, groups: list[str]) -> list[dict]:
    """Per local day of the plan: the chance for each group and its line. A trip's snow days show the trip line's own
    number (rec["trip_days"], three ensembles with the Blend) where the record has it; the rest show the watch's. A day
    partly gone shows only a number that counts what already fell: never the chance in what is left of it."""
    pid = _place_id(p, rec)
    if pid is None:
        return []
    out: dict[str, dict] = {}
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(p.get("tz") or "America/New_York")
    s, e = _parse(p.get("start")), _parse(p.get("end"))
    if s is None or e is None:
        return []
    first, last = s.astimezone(tz).date().isoformat(), e.astimezone(tz).date().isoformat()
    own = {} if p.get("type") != "trip" else {
        r["date"]: r for r in rec.get("trip_days") or []
        if r.get("plan_id") == p["id"] and str(r.get("basis") or "").startswith("ensembles")}
    for w in rec.get("wires") or []:
        if w.get("place") != pid or w.get("group") not in groups or not (first <= w.get("date", "") <= last):
            continue
        mine = (own.get(w["date"]) or {}).get(TRIP_HAZARD.get(w["group"]))
        if mine is None and w.get("partial"):
            continue
        row = out.setdefault(w["date"], {"date": w["date"]})
        row[w["group"]] = {"p": w.get("p") if mine is None else round(mine, 4), "line": w.get("line"),
                           "source": w.get("source") if mine is None else "ensembles",
                           "untested": bool(w.get("untested"))}
    return [out[k] for k in sorted(out)]


def _chance(p: dict, rec: dict, days: list[dict], group: str) -> float | None:
    """The one chance a wanted-weather plan is about: the whole stay's where the record has it, else the best day's."""
    stay = next((r for r in rec.get("trip_days") or [] if r.get("plan_id") == p["id"] and r.get("date") == "stay"), None)
    v = (stay or {}).get(TRIP_HAZARD.get(group)) if p.get("type") == "trip" else None
    return _best(days, group) if v is None else v


def _best(days: list[dict], group: str) -> float | None:
    ps = [d[group]["p"] for d in days if d.get(group) and d[group]["p"] is not None]
    return max(ps) if ps else None


def _share(days: list[dict], groups: list[str]) -> float | None:
    """The largest p / line over the plan's days and groups (1.0 = at its push line)."""
    shares = [d[g]["p"] / d[g]["line"] for d in days for g in groups
              if d.get(g) and d[g]["p"] is not None and d[g].get("line")]
    return max(shares) if shares else None


def _status(want: dict | None, days: list[dict], airport: str = "the airport", chance: float | None = None,
            left: float | None = None) -> tuple[str, dict | None]:
    c = settings()["words"]
    if not want:
        return "No particular weather wanted: status only.", None
    if want["prefer"] == "yes":
        best = _best(days, want["groups"][0]) if chance is None else chance
        if best is None:
            return f"No odds for {want['what']} yet (too far out or not covered).", None
        if left is not None and best >= c["fallen"]["whole"] and left < c["fallen"]["left"]:
            return c["fallen"]["text"].format(what=want["what"]), None
        for lo, text in c["wanted"]:
            if best >= lo - 1e-9:
                return text.format(what=want["what"], What=want["what"].capitalize()), None
    share = _share(days, want["groups"])
    if share is None:
        return "No airport weather odds yet (too far out, or outside the US).", None
    for lo, level, text in c["meter"]:
        if share >= lo - 1e-9:
            return text, {"level": level, "share": round(share, 2), "groups": want["groups"],
                          "label": f"Weather at {airport} only; not airline delays."}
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


def payload(p: dict, now: datetime, root: Path, recs: list[dict]) -> dict:
    from bb import plans, whereabouts
    want = want_for(p, now)
    groups = (want or {}).get("groups") or ["snow"]
    latest = recs[-1] if recs else {}
    days = _days(p, latest, groups)
    ended = (_parse(p.get("end")) or now) < now
    answer = None if ended else _answer(p, root)
    chance = answer["p"] if answer and answer.get("p") is not None and groups[0] == "snow" else \
        _chance(p, latest, days, groups[0])
    status, meter = _status(want, days, (p.get("place") or {}).get("name") or "the airport", chance,
                           _best(days, groups[0]) if p.get("type") == "trip" and (_parse(p.get("start")) or now) < now - timedelta(hours=12) else None)
    series = []
    for r in recs:
        d = _days(p, r, groups)
        v = _chance(p, r, d, groups[0]) if (want or {}).get("prefer") == "yes" else _share(d, groups)
        if v is not None:
            series.append({"at_utc": r["at_utc"], "value": round(v, 3)})
    pid = _place_id(p, latest) or (p["id"] if p.get("type") == "trip" else (p.get("place") or {}).get("code"))
    outcome = _outcome(p, root, pid, groups) if ended else []
    if ended:
        hit = [o for o in outcome if o["happened"]]
        status = ("Over. " + (f"{want['what'].capitalize()} happened on {len({o['date'] for o in hit})} day(s)."
                              if hit else f"No {want['what']} on record." if want and outcome else "Not scored."))
    tz = p.get("tz") or whereabouts.tz(now, root=root)
    dots = None if ended else _dots(pid, latest)
    band = None if ended else _band(pid, latest)
    changed = None if ended else _changed(pid, recs, groups)
    return {"plan_id": p["id"], "type": p.get("type"), "title": plans.describe(p, tz), "start": p.get("start"),
            "end": p.get("end"), "want": want, "status_line": status, "meter": meter if not ended else None,
            "days": days, "series": {"what": "best chance" if (want or {}).get("prefer") == "yes" else "share of line",
                                     "points": series},
            "ended": ended, "outcome": outcome, "as_of_utc": latest.get("at_utc"),
            "receipt": _receipt(p["id"], root) if ended else None, "dots": dots, "band": band,
            "changed": changed, "answer": answer}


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


def _changed(pid: str | None, recs: list[dict], groups: list[str]) -> dict | None:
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
    if "chance" not in out:                       # no stay row: the best chance over the days both records cover
        def by_day(r: dict) -> dict:
            return {w["date"]: float(w["p"]) for w in r.get("wires") or []
                    if w.get("place") == pid and w.get("group") == groups[0] and w.get("p") is not None}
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


def plan_cards(now: datetime, root: Path | None = None, version: str | None = None, writer: str = "wants") -> list[dict]:
    from bb import plans
    root = root or config.ROOT
    c = settings()
    recs = records(root, now)
    keep = now - timedelta(days=int(c["outcome_days"]))
    out = []
    for p in plans.read_registry(root).values():
        end = _parse(p.get("end"))
        if p.get("status") != "active" or end is None or end < keep or p.get("type") not in c["defaults"]:
            continue
        out.append(cards.validate_card({
            "card_id": f"trips/{p['id']}/plan", "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
            "stale_after_utc": _utc(now + timedelta(hours=26)), "desk_version": version or cards.desk_version(),
            "writer": writer, "model_runs": [], "payload": payload(p, now, root, recs)}))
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
