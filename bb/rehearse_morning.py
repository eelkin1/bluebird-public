"""Replay a recorded real week through the morning run's compute path (level 4.5 segment 7; rules B9, B10).

The 2.6/4.5 replay tables hold exactly what `bb.tripnbm.issuance_rows` and `bb.tripgefs` returned for
each real morning, so a week of them is a recorded week of the screen's inputs. This replays such a
week, morning by morning on a recorded clock (7:15 am ET), through the real `bb.watch.screen`,
`bb.watchpush.decide`/`record` and `bb.watchcards.build`, in a scratch root (B10: nothing in the
repository changes; claims, commits and network are stubbed). SPC outlooks come from the recorded
`data/tripwire/spc_<place>.csv`; NWS alerts, heat index, cones and WeatherNext are empty (not recorded).

    python -m bb.rehearse_morning --start 2025-02-03 [--days 7] [--home kbos] [--season 2024-25] [--plan-from DATE]

Prints one block per morning (cards, pushes or shadow records, budget used) and a week line:
Standing Watch pushes in the rolling week against the cap of 3. Exit 0 when the week stayed within
the cap, 1 when it didn't.
"""

from __future__ import annotations

import argparse
import csv
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, plans, pushtable, tripreplay, watch, watchcards, watchpush, whereabouts

TZ = ZoneInfo("America/New_York")


def season_of(d: date) -> str:
    for name, (a, b) in tripreplay.seasons().items():
        if date.fromisoformat(a) <= d <= date.fromisoformat(b):
            return name
    raise ValueError(f"{d} is in no replay season")


def recorded_sources(season: str) -> watch.Sources:
    rows: dict[tuple[str, str], list[dict]] = {}
    for src in ("nbm", "gefs"):
        p = tripreplay.out_dir() / f"{src}_{season}.csv"
        if p.exists():
            with open(p) as f:
                for r in csv.DictReader(f):
                    rows.setdefault((src, r["issued"]), []).append(r)
    spc: dict[str, list[dict]] = {}
    for pl in config.load("tripwires")["replay"]["places"]:
        p = tripreplay.out_dir() / f"spc_{pl}.csv"
        if p.exists():
            with open(p) as f:
                spc[pl] = list(csv.DictReader(f))

    def pick(src):
        def f(d: date, pts: dict) -> list[dict]:
            return [r for r in rows.get((src, d.isoformat()), []) if r.get("place") in pts or r["hazard"] == "gap"]
        return f

    def spc_at(lat: float, lon: float, today: date) -> list[dict]:
        pl = watch.line_place(lat, lon)
        out = []
        for r in spc.get(pl, []):
            day, valid = int(r["day"]), date.fromisoformat(r["valid"])
            if valid - timedelta(days=day - 1) == today:     # the outlook issued that morning
                out.append({"date": r["valid"], "day": day, "threshold": r["threshold"]})
        return out

    return watch.Sources(pick("nbm"), pick("gefs"), spc_at, lambda la, lo: [], lambda la, lo: {},
                         lambda la, lo: [])


@contextmanager
def _home(place: str, plan_from: date | None = None):
    """"""
    old_at, old_wp = whereabouts.at, plans.watch_places
    if plan_from is None:
        whereabouts.at = lambda now, root=None, **k: {"place": place, "tz": "America/New_York",
                                                       "stations": [place], "source": "home"}
        plans.watch_places = lambda now, root=None, c=None: []
    else:
        pl = config.place(place)
        start = datetime.combine(plan_from, time(12, 0), TZ).astimezone(timezone.utc).isoformat()
        whereabouts.at = lambda now, root=None, **k: {"place": "Abroad", "tz": "Etc/UTC", "stations": [],
                                                       "source": "home"}
        plans.watch_places = lambda now, root=None, c=None: [
            {"plan_id": "rehearsal-flight", "id": "rehearsal-flight", "type": "flight", "name": pl["name"],
             "lat": pl["lat"], "lon": pl["lon"], "start": start, "end": start}]
    try:
        yield
    finally:
        whereabouts.at, plans.watch_places = old_at, old_wp


def rehearse(start: date, days: int, home: str, season: str | None = None, plan_from: date | None = None) -> dict:
    season = season or season_of(start)
    src = recorded_sources(season)
    out = {"start": start.isoformat(), "home": home, "season": season, "mornings": []}
    with tempfile.TemporaryDirectory(prefix="bb-rehearse-morning-") as tmp, _home(home, plan_from):
        root = Path(tmp)
        prev = None
        for i in range(days):
            d = start + timedelta(days=i)
            now = datetime.combine(d, time(7, 15), TZ).astimezone(timezone.utc)
            run = f"m{now:%Y%m%dT%H%M%SZ}"
            rec = watch.screen(now, run, src, root, prev=prev, use_gefs=True)
            watch.write(rec, root)
            pushes = []
            for p in watchpush.decide(rec, prev, watchpush.history(root), now, root):
                code, msg = watchpush.record(p, run, now, root, do_commit=False)
                pushes.append(msg if code == watchpush.SENT else f"held: {p['why']}")
            cs = watchcards.build(rec, prev, f"dm-{d:%Y%m%d}", now, version="rehearsal")
            used = pushtable.spent(watchpush.counted(watchpush.history(root), "shadow"), now)
            out["mornings"].append({"date": d.isoformat(), "cards": [c["payload"]["title"] for c in cs],
                                    "pushes": pushes, "day_used": used, "gaps": rec["gaps"],
                                    "doubled": doubled(rec), "folded": sum(1 for c in rec["cards"] if c.get("shift"))})
            prev = rec
    cap = pushtable.limit()
    out["max_day_used"] = max((m["day_used"] for m in out["mornings"]), default=0)
    out["within_cap"] = out["max_day_used"] <= cap
    out["doubled"] = sum(len(m["doubled"]) for m in out["mornings"])
    return out


def doubled(rec: dict) -> list[str]:
    """"""
    bad = []
    for j in rec["jumps"]:
        inside = any(c["place"] == j["place"] and c["group"] == j["group"] and c["first"] <= j["date"] <= c["last"]
                     for c in rec["cards"])
        alone = any(c["place"] == j["place"] and c["group"] == "jump" and c["first"] <= j["date"] <= c["last"]
                    for c in rec["cards"])
        if inside and alone:
            bad.append(f"{j['place']} {j['group']} {j['date']}")
    return bad


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.rehearse_morning", description=__doc__.splitlines()[0])
    ap.add_argument("--start", required=True)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--home", default="kbos")
    ap.add_argument("--season")
    ap.add_argument("--plan-from", help="screen --home as a plan place he reaches this day (home outside the screen)")
    a = ap.parse_args(argv)
    r = rehearse(date.fromisoformat(a.start), a.days, a.home, a.season,
                 date.fromisoformat(a.plan_from) if a.plan_from else None)
    for m in r["mornings"]:
        print(f"{m['date']}  (pushes that day: {m['day_used']})")
        for c in m["cards"]:
            print(f"    card: {c}")
        for p in m["pushes"]:
            print(f"    {p}")
        for g in m["gaps"]:
            print(f"    gap: {g}")
        for b in m["doubled"]:
            print(f"    DOUBLED: a model shift shown beside its own case ({b})")
    print(f"shifts folded into their case: {sum(m['folded'] for m in r['mornings'])}; doubled: {r['doubled']}")
    print(f"at most {r['max_day_used']} pushes in a day "
          f"({'within' if r['within_cap'] else 'OVER'} the limit of {pushtable.limit()})")
    return 0 if r["within_cap"] and not r["doubled"] else 1


if __name__ == "__main__":
    sys.exit(main())
