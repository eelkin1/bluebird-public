"""WeatherNext 3's past forecasts at the town test's 2,666 towns and 60 airports, for ops/prereg/engine-wn3.md. A one-off job for the example-models
environment, from Google's free summary files; nothing the desk says reads it.

    python -m bb.wn3history --minutes 9        the next mornings, saved to the branch in config/wn3history.yaml; run it again until it says DONE
    python -m bb.wn3history --daily --minutes 9    this morning's run, and any since `daily.from_day` that is missing, for the silent second version (bb/enginewn3.py)

Each morning reads the 00Z run alone, which Google aims to post 7 h 45 min later, before the 6:15 am ET cut-off. Google stores each hour as one map of
the world, so a morning costs hundreds of maps however few places are wanted. Mornings from `clean_from` on go first, every other one of them, so a pull
cut short still spans the seasons. A saved morning is never changed and never read twice.

<stamp>.npz holds, for each place in `places()` order: `<high|low>_<p10|p50|p90>_<days>` (hours x places, hundredths of a degree C) and
`<field>_<number>_<days>` (mm over the twelve hours; see `fold`). also/<stamp>.npz holds the same for the config's `also` days. meta/ holds what Google's files say about themselves.
new/<yyyymmdd>.npz is a live morning, all of `daily.days`; new/<yyyymmdd>.json says when it was read.
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from bb import beside, config, enginestore, net, towntemp, wn3, zarr3

MM = {"m": 1000., "meters": 1000., "metres": 1000., "m of water equivalent": 1000., "mm": 1., "kg m-2": 1., "kg m**-2": 1., "kg/m^2": 1.}
STATS = {"p50": .5, "p75": .25, "p90": .1}                # the chance of more than each point


def _cfg() -> dict:
    return config.load("wn3history")


def places() -> np.ndarray:
    """(lat, lon) of the towns, then the airports: engine_pull.PTS's order."""
    s = importlib.util.spec_from_file_location("study_places", config.ROOT / "study/places.py")
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return np.array([(p["lat"], p["lon"]) for p in towntemp.places()] + [(p[2], p[3]) for p in m.PLACES])


def mornings(cfg: dict) -> list[str]:
    every = sorted(set(beside.held()["rain_stamp"].tolist()))
    first = date.fromisoformat(str(cfg["clean_from"])).strftime("%Y%m%d")
    new, old = [s for s in every if s >= first], [s for s in every if s < first]
    return new[::2] + new[1::2] + old[::2] + old[1::2]


class Run:
    """One 00Z run's maps, each read once and kept only at the places."""

    def __init__(self, group: zarr3.Group, pts: np.ndarray, init: datetime, base: dict):
        self.g, self.pts, self.base = group, pts, base
        lead = group.array(base["dims"]["lead"])
        self.lead = {round(h): i for i, h in enumerate(wn3._cf_hours(lead.read_all(), lead.attrs).tolist())}
        t = group.array(base["dims"]["init"])
        if wn3._cf_datetimes(t.read_all(), t.attrs) != [init]:
            raise ValueError(f"the file isn't the run of {init:%Y-%m-%d %HZ}")
        self.at = {}                                                               # the 0.1% lets a place exactly between two cells take one of them
        for name, c in base["grids"].items():
            lat, lon = group.array(c["lat"]).read_all(), group.array(c["lon"]).read_all()
            self.at[name] = tuple(np.array([wn3.nearest_index(a, v, c["step_deg"] * 1.001, lon=x) for v in pts[:, k]]) for k, (a, x) in enumerate(((lat, False), (lon, True))))

    def map(self, name: str, hour: int, grid: str) -> np.ndarray:
        a, c, d = self.g.array(name), self.base["grids"][grid], self.base["dims"]
        if set(a.dims) - {c["lat"], c["lon"], d["lead"], d["init"]} or any(u != n for x, u, n in zip(a.dims, a.unit, a.shape) if x in (c["lat"], c["lon"])):
            raise zarr3.ZarrError(f"{name}: laid out another way: {a.dims} {a.unit}")
        k = self.lead[hour]
        v = a._unit_fetch(tuple(k // u if x == d["lead"] else 0 for x, u in zip(a.dims, a.unit)))
        if v is None:
            raise FileNotFoundError(f"{name} hour {hour}")
        i, j = self.at[grid]
        pick = {c["lat"]: i, c["lon"]: j}
        return v[tuple(pick[x] if x in pick else k % u if x == d["lead"] else 0 for x, u in zip(a.dims, a.unit))].astype("f8")


def wet(P: dict, t: float) -> np.ndarray:
    """An hour's chance of at least `t`, read off its 50, 75 and 90% points: straight lines between them, and falling away as 1/x past the last."""
    out = np.full(len(P["p50"]), 0.)
    x0, c0 = np.zeros(len(out)), 1.
    for s, c in STATS.items():
        x1 = P[s]
        k = (x0 < t) & (t <= x1)
        out[k] = c0 + (c - c0) * ((t - x0[k]) / np.maximum(x1[k] - x0[k], 1e-9))
        x0, c0 = x1, c
    k = x0 < t
    out[k] = .1 * x0[k] / t
    return out


def fold(H: dict, line: float) -> dict:
    """The twelve hours as one row per place. H: {statistic: hours x places, mm}. Sums, the wettest hour, and, where the 50 and 75% points are there, the
    wettest hour's chance of rain (`top`) and the chance of any if the hours were strangers to each other (`any`): the truth lies between."""
    out = {f"sum_{s}": v.sum(0) for s, v in H.items()} | {f"max_{s}": v.max(0) for s, v in H.items() if s != "mean"}
    if set(STATS) <= set(H):
        c = np.array([wet({s: H[s][i] for s in STATS}, line) for i in range(len(H["p50"]))])
        out |= {"top": c.max(0), "any": 1 - np.prod(1 - c, 0)}
    return out


def to_mm(attrs: dict) -> float:
    """What turns a rain field's own unit into mm. Google's guides disagree about one field, so the file decides; unsaid means meters, as in the rest."""
    u = str(attrs.get("units", "m")).strip().lower()
    if u not in MM:
        raise ValueError(f"rain in an unknown unit: {u!r}")
    return MM[u]


def morning(run: Run, cfg: dict, pool) -> dict:
    jobs = [((kind, s, d, h), cfg["temperature"], s, 24 * d + h, "station") for d in cfg["days"] for kind, S in cfg["hours"].items() for s, H in S.items() for h in H]
    a, b = cfg["rain"]["hours"]
    jobs += [((v, s, d, h), v, s, 24 * d + h, "surface") for d in cfg["days"] for v, S in cfg["rain"]["maps"].items() for s in S for h in range(a, b + 1)]
    mm = {(v, s): to_mm(run.g.array(f"{v}_{s}").attrs) for v, S in cfg["rain"]["maps"].items() for s in S}
    V = dict(pool.map(lambda j: (j[0], run.map(f"{j[1]}_{j[2]}", j[3], j[4])), jobs))
    out = {}
    for d in cfg["days"]:
        for kind, S in cfg["hours"].items():
            for s, H in S.items():
                v = np.array([V[kind, s, d, h] for h in H])
                if not ((v > 200) & (v < 335)).all():
                    raise ValueError(f"{kind} {s} {d}: temperatures from {np.nanmin(v)} to {np.nanmax(v)} K")
                out[f"{kind}_{s}_{d}"] = np.round((v - 273.15) * 100).astype("i2")
        for v, S in cfg["rain"]["maps"].items():
            H = {s: np.array([V[v, s, d, h] for h in range(a, b + 1)]) * mm[v, s] for s in S}
            if not all((x > -.01).all() and (x < 400).all() for x in H.values()):
                raise ValueError(f"{v} {d}: amounts out of range: { {s: (float(x.min()), float(x.max())) for s, x in H.items()} } mm")
            out |= {f"{v}_{k}_{d}": x.astype("f4") for k, x in fold({s: np.maximum(x, 0) for s, x in H.items()}, cfg["rain"]["wet_mm"]).items()}
    return out


def about(group: zarr3.Group, cfg: dict) -> dict:
    """What the file says of itself: its own notes, and each field's unit and layout."""
    names = [f"{cfg['temperature']}_p50", *[f"{v}_mean" for v in cfg["rain"]["maps"]]]
    return {"file": group.meta.get("attributes") or {}, "fields": {n: {"attributes": a.attrs, "dims": a.dims, "chunk": a.unit} for n in names for a in [group.array(n)]}}


def google(size: list[int]):
    """Opens a run's file; `size` adds up what is read."""
    get = wn3.make_getter(net.Session(run_id=None, use_cache=False))

    def counted(url, rng=None):
        b = get(url, rng)
        size[0] += len(b)
        return b
    return lambda url: zarr3.Group(url, counted)


def zipped(out: dict) -> bytes:
    b = io.BytesIO()
    np.savez_compressed(b, **out)
    return b.getvalue()


def daily(minutes: float, store=None, opener=None, clock=lambda: datetime.now(UTC), sleep=time.sleep, say=print) -> str:
    """This morning first, then any earlier one that is missing. A run still being posted is asked for again until `daily.until`, New York time."""
    cfg, base, t0 = _cfg(), config.load("wn3"), clock()
    if base["purged"]:
        return "STOPPED: WeatherNext is switched off (config/wn3.yaml)"
    c, size = cfg["daily"], [0]
    store, opener, pts, today = store or enginestore.Store(branch=cfg["branch"]), opener or google(size), places(), t0.date()
    h, m = map(int, c["until"].split(":"))
    until = t0.astimezone(ZoneInfo(c["tz"])).replace(hour=h, minute=m, second=0, microsecond=0)
    have, first = set(store.names()), date.fromisoformat(str(c["from_day"]))
    left = [d for k in range((today - first).days + 1) if f"new/{(d := today - timedelta(days=k)):%Y%m%d}.npz" not in have]
    bad: dict = {}
    with ThreadPoolExecutor(cfg["workers"]) as pool:
        while left:
            for d in list(left):
                init, t = datetime(d.year, d.month, d.day, tzinfo=UTC), clock()
                try:
                    out = morning(Run(opener(wn3.store_url(init, base)), pts, init, base), {**cfg, "days": c["days"]}, pool)
                    store.add({f"new/{d:%Y%m%d}.npz": zipped(out), f"new/{d:%Y%m%d}.json": json.dumps({"read": f"{clock():%Y-%m-%dT%H:%M:%SZ}"}).encode()}, f"WeatherNext 3's 00Z run for {d}")
                    say(f"{d} saved: {(clock() - t).total_seconds():.0f} s, {size[0] / 1e9:.1f} GB read so far")
                    bad.pop(d, None)
                    left.remove(d)
                except (OSError, ValueError, LookupError, RuntimeError) as e:
                    bad[d] = f"{type(e).__name__}: {e}"[:200]
                    if not isinstance(e, (OSError, LookupError)):      # not a file still on its way
                        left.remove(d)
            if today not in left:
                break                                                  # an earlier morning that can't be read never holds this one's report
            if clock() >= until:
                return f"LATE: this morning's run wasn't whole by {c['until']} in New York. {bad[today]}"
            if (clock() - t0).total_seconds() > minutes * 60 - 150:
                return f"AGAIN: this morning's run isn't whole yet. {bad[today]}"
            sleep(60)
    return "DONE: every live morning is saved" if not bad else f"{'STOPPED' if today in bad else 'DONE'}, but these can't be read: { {str(d): w for d, w in bad.items()} }"


def pull(minutes: float, store=None, opener=None, clock=time.monotonic, say=print) -> str:
    cfg, base, t0 = _cfg(), config.load("wn3"), clock()
    if base["purged"]:
        return "STOPPED: WeatherNext is switched off (config/wn3.yaml)"
    store = store or enginestore.Store(branch=cfg["branch"])
    size = [0]
    opener = opener or google(size)
    have, pts, longest, bad = set(store.names()), places(), 0.0, {}
    passes = [("", cfg["days"]), ("also/", cfg["also"])]
    todo, saved = [(p, days, s) for p, days in passes if days for s in mornings(cfg) if f"{p}{s}.npz" not in have], 0
    with ThreadPoolExecutor(cfg["workers"]) as pool:
        for part, days, st in todo:
            t = clock()
            if t - t0 + longest * 1.2 > minutes * 60:
                break
            init, n0 = datetime(int(st[:4]), int(st[4:6]), int(st[6:8]), tzinfo=UTC), size[0]
            try:
                g = opener(wn3.store_url(init, base))
                files = {} if part else {f"meta/{st}.json": json.dumps(about(g, cfg), sort_keys=True, default=str).encode()}
                b = zipped(morning(Run(g, pts, init, base), {**cfg, "days": days}, pool))
                store.add(files | {f"{part}{st}.npz": b}, f"WeatherNext 3's 00Z run for {st}")
                saved += 1
            except (OSError, ValueError, LookupError, RuntimeError) as e:     # one morning failing never stops the rest; the next run asks again
                bad[part + st] = f"{type(e).__name__}: {e}"[:200]
                say(f"{part}{st} NOT {bad[part + st]}")
                if len(bad) >= 3 and not saved:
                    return f"STOPPED: three mornings failed and none worked. {bad}"
                continue
            longest = max(longest, clock() - t)
            say(f"{part}{st} saved: {clock() - t:.0f} s, {(size[0] - n0) / 1e9:.1f} GB")
    left = len(todo) - saved
    if left and not saved and len(bad) == left:
        return f"DONE, but {left} mornings can't be read: {bad}"
    return "DONE: every morning is saved" if not left else f"MORE: {saved} saved now, {left} to go"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.wn3history")
    ap.add_argument("--minutes", type=float, default=9)
    ap.add_argument("--daily", action="store_true")
    a = ap.parse_args(argv)
    if os.environ.get("BLUEBIRD_ROLE") != "wn3":
        print("STOPPED: this runs only in the example-models environment", file=sys.stderr)
        return 2
    print((daily if a.daily else pull)(a.minutes), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
