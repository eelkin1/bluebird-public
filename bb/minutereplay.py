"""Whole days through the minute alerts, scan by scan, as the server would have run them: how many buzzes, how good
(step 4 V2). Builder only; reads NOAA's open archive."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pickle
import random
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from bb import config
from bb.minute import alerts as A
from bb.minute import hrrr as H
from bb.minute import lightning as L
from bb.minute import nowcast as N
from bb.minute import product as P
from bb.minute import radar as R
from bb.minute import score as S
from bb.minutebt import SEED, get
from bb.minute.service import _get_range
from bb.minutescore import FIT, OUT, windows

UTC, NY = dt.timezone.utc, ZoneInfo("America/New_York")
HALVES = {"cold": (11, 12, 1, 2, 3), "warm": (4, 5, 6, 7, 8, 9, 10)}
PLACES, EACH = ("boston", "durham"), 2


def midnight(day: str) -> dt.datetime:
    return dt.datetime.fromisoformat(day).replace(tzinfo=NY).astimezone(UTC)


def spot(place: str, c: dict) -> R.Box:
    h = c["radar"]["half_deg"]
    m = next(r["minute"] for r in config.load("whereabouts")["home_bases"] if r["place"].lower().startswith(place) and r.get("minute"))
    return R.Box(m["lat"], m["lon"], round(h[0] * 100), round(h[1] * 100))


def pick(job: tuple[str, str]) -> list[dict]:
    place, half = job
    c = config.load("minute")
    b, rng, got = spot(place, c), random.Random(f"{SEED}-day-{place}-{half}"), []
    used = [dt.datetime.fromisoformat(w["start"]) for w in windows() if w["region"] == place]
    lo = dt.date(2023, 11, 1)
    while len(got) < EACH:
        d = lo + dt.timedelta(days=rng.randrange((dt.date(2026, 12, 20) - lo).days))
        t0 = midnight(d.isoformat())
        if d.month not in HALVES[half] or any(abs(t0 + dt.timedelta(hours=12) - u) < dt.timedelta(hours=36) for u in used):
            continue

        def wet(h: int) -> bool:
            ks = R.listing(R.FLAG, t0 + dt.timedelta(hours=h), t0 + dt.timedelta(hours=h, minutes=3), get)
            return bool(ks) and R.crop(R.decode(get(f"{R.BUCKET}/{next(iter(ks.values()))}")), b, R.NO_COVER)[b.half_rows, b.half_cols] > 0
        with ThreadPoolExecutor(4) as ex:
            n = sum(ex.map(wet, range(24)))
        if n >= 2:
            got.append({"place": place, "half": half, "day": d.isoformat(), "wet_hours": int(n)})
            used.append(t0)
    return got


def pick_mixed(want: int = 2) -> list[dict]:
    c = config.load("minute")
    b, rng, got = spot("boston", c), random.Random(f"{SEED}-mixed-boston"), []
    used = [dt.datetime.fromisoformat(w["start"]) for w in windows() if w["region"] == "boston"]
    lo = dt.date(2023, 11, 1)
    while len(got) < want:
        d = lo + dt.timedelta(days=rng.randrange((dt.date(2026, 12, 20) - lo).days))
        t0 = midnight(d.isoformat())
        if d.month not in HALVES["cold"] or any(abs(t0 + dt.timedelta(hours=12) - u) < dt.timedelta(hours=36) for u in used):
            continue

        def flag(h: int) -> int:
            ks = R.listing(R.FLAG, t0 + dt.timedelta(hours=h), t0 + dt.timedelta(hours=h, minutes=3), get)
            return int(R.crop(R.decode(get(f"{R.BUCKET}/{next(iter(ks.values()))}")), b, R.NO_COVER)[b.half_rows, b.half_cols]) if ks else 0
        with ThreadPoolExecutor(8) as ex:
            fs = list(ex.map(flag, range(24)))
        snow, rain = sum(f == R.SNOW for f in fs), sum(f > 0 and f != R.SNOW for f in fs)
        if snow >= 3 and rain >= 3:
            got.append({"place": "boston", "half": "cold", "day": d.isoformat(), "wet_hours": snow + rain, "mixed": True})
            used.append(t0 + dt.timedelta(hours=12))
    return got


def models(job: tuple[dict, str]) -> str:
    """The HRRR steps the server would have held at each hour of a cold day."""
    d, folder = job
    out = Path(folder) / f"hrrr-{d['place']}-{d['day']}.pkl"
    if d["half"] != "cold" or out.exists():
        return "have"
    c, b = config.load("minute"), spot(d["place"], config.load("minute"))
    near, got = H.Near(b.lat, b.lon, c["hrrr"]["near_km"]), {}
    for h in range(-2, 24):
        run = midnight(d["day"]) + dt.timedelta(hours=h)
        try:
            got[run] = H.fetch(run, [1, 2, 3, 4], near, c["wet"], _get_range)
        except (OSError, ValueError):
            got[run] = []
    out.write_bytes(pickle.dumps(got))
    return f"{out.stem} {sum(bool(v) for v in got.values())} runs"


def chunk(job: tuple[dict, int, str]) -> str:
    """Two hours of one day's scans, cropped, on disk."""
    d, h, folder = job
    out = Path(folder) / f"day-{d['place']}-{d['day']}-{h:02d}.pkl"
    if out.exists():
        return "have"
    c = config.load("minute")
    b, t0 = spot(d["place"], c), midnight(d["day"]) + dt.timedelta(hours=h)
    end = t0 + dt.timedelta(hours=2, seconds=-1)
    prods = [(R.HSR, -999.0), (R.FLAG, R.NO_COVER)] + ([(L.STRIKES, L.fill(L.STRIKES)), (L.CHANCE, L.fill(L.CHANCE))] if d["half"] == "warm" else [])
    ks = {p: R.listing(p, t0 - dt.timedelta(minutes=6), end, get) for p, _ in prods}
    got = []
    for t in [t for t in ks[R.HSR] if t >= t0]:
        row = {"t": t}
        for p, fill in prods:
            u = t if p in (R.HSR, R.FLAG) else max((x for x in ks[p] if x <= t + dt.timedelta(seconds=60)), default=None)
            if u not in ks[p] or (t - u).total_seconds() > 480:
                row[p] = None
                continue
            try:
                g = R.crop(R.decode(get(f"{R.BUCKET}/{ks[p][u]}")), b, fill)
            except (OSError, ValueError):
                row[p] = None
                continue
            if p == L.STRIKES:
                g = L.nearest(g, b.km)
                g = {**g, "at": u} if g else False
            elif p == L.CHANCE:
                g = L.chance(g, b.km, c["lightning"]["watch_km"])
            else:
                g = np.round(g * 2).astype("i2") if p == R.HSR else g.astype("i1")
            row[p] = g
        got.append(row)
    tmp = out.with_suffix(".part")
    tmp.write_bytes(pickle.dumps(got))
    tmp.rename(out)
    return f"{out.stem} {len(got)}"


def replay(job: tuple[dict, str]) -> dict:
    d, folder = job
    c, fit = config.load("minute"), json.loads(FIT.read_text())
    b, day0 = spot(d["place"], c), midnight(d["day"])
    rows = [r for h in range(0, 24, 2) for r in pickle.loads((Path(folder) / f"day-{d['place']}-{d['day']}-{h:02d}.pkl").read_bytes())]
    where = {"place": d["place"].capitalize(), "tz": "America/New_York", "daily_limit": 99, "reserve": 0, "quiet": {"start": "00:00", "end": "07:00"}}
    hf = Path(folder) / f"hrrr-{d['place']}-{d['day']}.pkl"
    runs = pickle.loads(hf.read_bytes()) if hf.exists() else {}
    st, scans, seen, waiting, sent, scored = A.State(), [], {}, [], [], []
    for r in rows:
        if r[R.HSR] is None or r[R.FLAG] is None:
            continue
        scans = (scans + [{"t": r["t"], "z": r[R.HSR].astype("f4") / 2, "f": r[R.FLAG]}])[-13:]
        ch = r.get(L.CHANCE)
        run = (r["t"] - dt.timedelta(minutes=c["hrrr"]["ready_min"])).replace(minute=0, second=0, microsecond=0)
        k, _ = P.look(scans, b, c, fit, runs.get(run), extra={"strike": r.get(L.STRIKES) or None,
                                               "strike_chance": None if ch is None else round(float(P.curve(ch, fit["lightning"]["curve"])), 2)})
        s = int(round(r["t"].timestamp() / 120) * 120)
        cy, cx = b.half_rows, b.half_cols
        cut = (slice(cy - 6, cy + 7), slice(cx - 6, cx + 7))
        now = N.near_max(N.margin(R.echo(scans[-1]["z"][cut], scans[-1]["f"][cut]), scans[-1]["f"][cut], c["wet"]), b.km, c["wet"]["near_km"])[6, 6]
        seen[s] = bool(now > 0)
        if s % 600 == 0 and k.seen and (k.dry or k.wet):
            waiting.append({"t": s, "what": "S" if k.dry else "E", "p": {str(h): float(v) for h, v in (k.p_start if k.dry else k.p_stop).items()},
                            "q": k.start if k.dry else k.stop})
        for g in A.decide(st, k, where, c):
            if g["send"]:
                A.delivered(st, g, k.at)
            elif not A.worth_logging(st, g, k.at, c, "held"):
                continue
            sent.append({"at": r["t"].astimezone(NY).strftime("%H:%M"), "s": s, "what": g["what"], "send": g["send"], "why": g["why"],
                         "title": g["text"][0], "text": g["text"][1],
                         "q": [float(x) for x in (k.start if g["what"] == "start" else k.stop)] if g["what"] in ("start", "stop") else None})
    done, _ = S.settle(waiting, seen, 1 << 40, c)
    done = [x for x in done if x["t"] + 8400 <= max(seen)]
    ts = sorted(seen)
    grid = np.array([seen.get(t, False) for t in range(ts[0], ts[-1] + 1, 120)])
    # Real starts: wet by the start rule after 90 dry minutes.
    starts, last, i = [], 0 if grid[0] else -45, 0
    while i < len(grid):
        j = int(N.first_start(grid[i:], c["start"]))
        if j < 0:
            break
        w = np.flatnonzero(grid[:i + j])
        if (i + j) - (w[-1] if len(w) else -45) >= 45:
            starts.append(ts[0] + 120 * (i + j))
        i += j + 1
        while i < len(grid) and grid[i]:
            i += 1
    for g in sent:
        if g["what"] in ("start", "stop"):
            i = (g["s"] - ts[0]) // 120 + 1
            f = grid[i:i + 70]
            j = int(N.first_start(f, c["start"]) if g["what"] == "start" else N.first_stop(f, c["stop"]))
            g["came_min"] = 2 * (j + 1) if j >= 0 else None
    told = [g["s"] for g in sent if g["what"] == "start"]
    out = {**d, "scans": len(seen), "wet_share": round(float(grid.mean()), 2), "alerts": sent,
           "real_starts": [{"at": dt.datetime.fromtimestamp(s, NY).strftime("%H:%M"), "told_min_before": min((round((s - t) / 60) for t in told if 0 <= s - t <= 5400), default=None)}
                           for s in starts], "scored": done}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.minutereplay", description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["pick", "mixed", "pull", "run"])
    ap.add_argument("--dir", required=True)
    ap.add_argument("--workers", type=int, default=5)
    a = ap.parse_args(argv)
    f = OUT / "days.json"
    with ProcessPoolExecutor(a.workers) as ex:
        if a.cmd == "pick":
            days = [x for part in ex.map(pick, [(p, h) for p in PLACES for h in HALVES]) for x in part]
            f.write_text(json.dumps(days, indent=1) + "\n")
            print(json.dumps(days))
        elif a.cmd == "mixed":
            days = [d for d in json.loads(f.read_text()) if not d.get("mixed")] + pick_mixed()
            f.write_text(json.dumps(days, indent=1) + "\n")
            print(json.dumps(days[-2:]))
        elif a.cmd == "pull":
            for line in ex.map(models, [(d, a.dir) for d in json.loads(f.read_text())]):
                print(line, flush=True)
            for line in ex.map(chunk, [(d, h, a.dir) for d in json.loads(f.read_text()) for h in range(0, 24, 2)]):
                print(line, flush=True)
        else:
            days = list(ex.map(replay, [(d, a.dir) for d in json.loads(f.read_text())]))
            every = [x for d in days for x in d.pop("scored")]
            out = {"days": days, "scores": S.summary(every), "bins": {}}
            for w, h in (("S", "60"), ("E", "30")):
                p = np.array([x["p"][h] for x in every if x["what"] == w and not x.get("unverified")])
                y = np.array([x["y"] is not None and x["y"] <= int(h) for x in every if x["what"] == w and not x.get("unverified")], float)
                b = np.minimum((p * 5).astype(int), 4)
                out["bins"][w + h] = [[round(float(p[b == i].mean()), 2), round(float(y[b == i].mean()), 2), int((b == i).sum())] for i in range(5) if (b == i).any()]
            (OUT / "replay.json").write_text(json.dumps(out, indent=1, default=str) + "\n")
            print(json.dumps({k: v for k, v in out.items() if k != "days"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
