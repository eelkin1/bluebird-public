"""Does a "snow soon" alert come true on the ground, not just on radar? (step 4 V2 N1; ops/prereg/n1-snow-ground.md)

Builder only; reads NOAA's open archive and Iowa State's airport reports.

    python -m bb.minutesnow pick               windows by the written rule -> data/minute/snow_windows.json
    python -m bb.minutesnow run --dir DIR      the server's code at every airport, every 4 minutes -> DIR/<window>.json
    python -m bb.minutesnow ground --dir DIR   what the airports reported -> data/minute/snow_cases.json
    python -m bb.minutesnow train | test       the lines on training; then the one chosen, once, on test
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from bb import config
from bb.minute import product as P
from bb.minute import radar as R
from bb.minutebt import SEED, WINDOWS, get
from bb.minutescore import FIT, OUT

UTC = dt.timezone.utc
AIRPORTS = {"BOS": (42.361, -71.010), "ORH": (42.267, -71.876), "MHT": (42.933, -71.436), "CON": (43.203, -71.502),
            "PVD": (41.724, -71.428), "BDL": (41.939, -72.683), "ALB": (42.748, -73.802), "BTV": (44.472, -73.153),
            "PWM": (43.646, -70.309), "IAD": (38.944, -77.456), "DCA": (38.852, -77.038),
            "RIC": (37.505, -77.320), "ROA": (37.325, -79.975), "GSO": (36.098, -79.937), "RDU": (35.878, -78.787)}
SPLITS = {"train": (dt.datetime(2023, 11, 1, tzinfo=UTC), dt.datetime(2025, 4, 1, tzinfo=UTC)),
          "test": (dt.datetime(2025, 11, 1, tzinfo=UTC), dt.datetime(2026, 12, 20, tzinfo=UTC))}
WANT, HOURS, EVERY = 20, 4, 2
CASES, FILE = OUT / "snow_cases.json", OUT / "snow_windows.json"
RATES, SPREADS = (0.25, 0.5, 1.0, 1.5), (None, 6.0, 4.0, 3.0, 2.0)
IEM = "https://mesonet.agron.iastate.edu/cgi-bin/request/"


def box(a: str) -> R.Box:
    h = config.load("minute")["radar"]["half_deg"]
    return R.Box(*AIRPORTS[a], round(h[0] * 100), round(h[1] * 100))


def near(flag: np.ndarray, b: R.Box) -> tuple[bool, bool]:
    """(dry within 5 km and seen, snow-flagged echo within 100 km)."""
    y, x = np.ogrid[-b.half_rows:b.half_rows + 1, -b.half_cols:b.half_cols + 1]
    d2 = (y * b.km[0]) ** 2 + (x * b.km[1]) ** 2
    here = flag[d2 <= 25]
    return bool((here == 0).all()), bool((flag[d2 <= 1e4] == R.SNOW).any())


def used() -> list[dt.datetime]:
    out = [w["start"] for c in json.loads(WINDOWS.read_text())["cells"] for w in c["windows"]]
    out += [w["start"] for w in json.loads((config.ROOT / "reports/reviews/step4-V2/windows.json").read_text())]
    return [dt.datetime.fromisoformat(s) for s in out]


def pick(split: str) -> list[dict]:
    lo, hi = SPLITS[split]
    rng, got, taken = random.Random(f"{SEED}-n1-{split}"), [], used()
    for _ in range(4000):
        if len(got) == WANT:
            break
        t0 = lo + dt.timedelta(minutes=10 * rng.randrange(int((hi - lo).total_seconds() // 600)))
        if t0.month not in (11, 12, 1, 2, 3) or any(abs(t0 - u) < dt.timedelta(hours=36) for u in taken):
            continue
        try:
            ks = R.listing(R.FLAG, t0, t0 + dt.timedelta(minutes=4), get)
            if not ks:
                continue
            g = R.decode(get(f"{R.BUCKET}/{next(iter(ks.values()))}"))
        except (OSError, ValueError):
            continue
        ok = [a for a in AIRPORTS if near(R.crop(g, box(a), R.NO_COVER), box(a)) == (True, True)]
        if len(ok) >= 2:
            got.append({"id": f"{split}-{t0:%Y%m%dT%H%M}", "split": split, "start": t0.isoformat(), "airports": ok})
            taken.append(t0)
    return got


def run(job: tuple[dict, str]) -> str:
    """The server's own look at each airport that started dry with snow about, every EVERY scans until it is wet on radar."""
    w, folder = job
    out = Path(folder) / f"{w['id']}.json"
    if out.exists():
        return f"{w['id']} have"
    c, fit = config.load("minute"), json.loads(FIT.read_text())
    t0 = dt.datetime.fromisoformat(w["start"])
    ks = {p: R.listing(p, t0, t0 + dt.timedelta(hours=HOURS), get) for p in (R.HSR, R.FLAG)}
    bx = {a: box(a) for a in w["airports"]}
    scans, rows, wet = {a: [] for a in bx}, {a: [] for a in bx}, {a: [] for a in bx}
    n = 0
    for t in [t for t in ks[R.HSR] if t in ks[R.FLAG]]:
        try:
            z, f = (R.decode(get(f"{R.BUCKET}/{ks[p][t]}")) for p in (R.HSR, R.FLAG))
        except (OSError, ValueError):
            continue
        n += 1
        for a, b in bx.items():
            s = {"t": t, "z": R.crop(z, b, -999.0), "f": R.crop(f, b, R.NO_COVER)}
            scans[a] = (scans[a] + [s])[-13:]
            wet[a].append([int(t.timestamp()), wet_here(s, b, c)])
            if n % EVERY or len(scans[a]) < 9 or any(x[1] for x in wet[a][-8:]) or not (s["f"] > 0).any():
                continue
            k, _ = P.look(scans[a], b, c, fit)
            if k.dry and k.start and k.rates:
                rows[a].append({"t": int(t.timestamp()), "p60": k.p_start.get(60, 0.0), "mid": k.start[1], "lo": k.start[0], "hi": k.start[2],
                                "r1": round(k.rates[1], 3), "kind": k.radar_kind})
    out.write_text(json.dumps({**w, "scans": n, "looks": rows, "wet": wet}))
    return f"{w['id']} {n} scans, {sum(map(len, rows.values()))} looks"


def wet_here(s: dict, b: R.Box, c: dict) -> bool:
    from bb.minute import nowcast as N
    cy, cx = b.half_rows, b.half_cols
    cut = (slice(cy - 6, cy + 7), slice(cx - 6, cx + 7))
    return bool(N.near_max(N.margin(R.echo(s["z"][cut], s["f"][cut]), s["f"][cut], c["wet"]), b.km, c["wet"]["near_km"])[6, 6] > 0)


# the ground ------------------------------------------------------------------------------------------------------
WX = ("SN", "PL", "RA", "DZ", "SG", "GS", "FZRA", "UP", "IC")


def reports(a: str, t0: dt.datetime, t1: dt.datetime) -> dict:
    """{minutes: {epoch: wet} from the 1-minute sensor, metar: [[epoch, wet, temperature minus dew point °C]]}."""
    z = lambda t: t.strftime("%Y-%m-%dT%H:%MZ")
    one = get(IEM + f"asos1min.py?station={a}&vars=precip&vars=ptype&sts={z(t0)}&ets={z(t1)}&sample=1min&what=view&tz=UTC&delim=comma").decode()
    mins = {}
    for r in csv.DictReader(io.StringIO(one)):
        try:
            t = int(dt.datetime.strptime(r["valid(UTC)"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC).timestamp())
        except (KeyError, ValueError):
            continue
        ty, mm = (r.get("ptype") or "").strip(), (r.get("precip") or "").strip()
        if ty in ("", "M") and mm in ("", "M"):
            continue
        mins[t] = ty not in ("", "M", "NP") or (mm not in ("", "M") and float(mm) > 0)
    a0 = t0 - dt.timedelta(hours=2)
    q = "&".join([f"asos.py?station={a}", "data=tmpf&data=dwpf&data=wxcodes", f"sts={z(a0)}&ets={z(t1)}",
                  "tz=Etc/UTC&format=onlycomma&missing=null&trace=T&report_type=3&report_type=4"])
    met = []
    for r in csv.DictReader(io.StringIO(get(IEM + q).decode())):
        t = int(dt.datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC).timestamp())
        codes = [x for x in (r["wxcodes"] or "").split() if x != "null" and not x.startswith("VC")]
        dd = None if "null" in (r["tmpf"], r["dwpf"]) else round((float(r["tmpf"]) - float(r["dwpf"])) / 1.8, 1)
        met.append([t, any(w in x and not x.startswith("BL") for x in codes for w in WX), dd])
    return {"minutes": mins, "metar": met}


def ground(w: dict) -> dict:
    t0 = dt.datetime.fromisoformat(w["start"])
    got = {}
    for a in w["airports"]:
        try:
            got[a] = reports(a, t0, t0 + dt.timedelta(hours=HOURS + 2))
        except (OSError, ValueError, KeyError) as e:
            got[a] = {"minutes": {}, "metar": [], "gap": f"{type(e).__name__}"}
    return {**w, "ground": got}


def judge(w: dict, a: str, rate: float, spread: float | None, c: dict) -> dict | None:
    """The buzz this airport would have had under one line, and what the ground did. None when it wouldn't buzz."""
    g, s = w["ground"][a], c["alerts"]["start"]
    mins = {int(k): v for k, v in g["minutes"].items()}
    for k in w["looks"][a]:
        if k["kind"] != "snow" or k["p60"] < s["min_p60"] or k["mid"] > s["max_mid_min"] or k["r1"] < rate:
            continue
        past = [m for m in g["metar"] if m[0] <= k["t"] and m[2] is not None]
        if spread is not None and (not past or past[-1][2] > spread):
            continue
        t, end = k["t"], int(dt.datetime.fromisoformat(w["start"]).timestamp()) + 3600 * (HOURS + 2)
        have = sum(t < m <= t + 3600 for m in mins) >= 45
        hourly = [m for m in g["metar"] if t < m[0] <= t + 3600]
        if not have and not hourly:
            return {"t": t, "missing": True}
        now = any(mins.get(t - 60 * i) for i in range(0, 10)) or bool(past and past[-1][1] and t - past[-1][0] < 3600)
        wets = sorted([m for m, v in mins.items() if v and m > t] + [m[0] for m in g["metar"] if m[1] and m[0] > t])
        came = next((round((x - t) / 60) for x in wets if x <= end), None)
        r = next(((x[0] - t) // 60 for x in w["wet"][a] if x[0] > t and x[1]), None)
        return {"t": t, "already": now, "came_min": came, "radar_min": r, "p60": k["p60"], "r1": k["r1"], "spread": past[-1][2] if past else None}
    return None


def table(ws: list[dict], rate: float, spread: float | None, c: dict) -> dict:
    rows = [{**j, "id": w["id"], "airport": a} for w in ws for a in w["airports"] if (j := judge(w, a, rate, spread, c))]
    ok = [r for r in rows if not r.get("missing")]
    new = [r for r in ok if not r["already"]]
    hit = [r["came_min"] is not None and r["came_min"] <= 60 for r in new]
    storms = sorted({r["id"] for r in new})
    rng, boot = np.random.default_rng(SEED), []
    by = {s: [h for r, h in zip(new, hit) if r["id"] == s] for s in storms}
    for _ in range(2000 if storms else 0):
        x = [h for s in rng.choice(storms, len(storms)) for h in by[s]]
        boot.append(np.mean(x))
    return {"rate": rate, "spread": spread, "buzzes": len(new), "storms": len(storms), "already_wet": len(ok) - len(new), "missing": len(rows) - len(ok),
            "within_hour": round(float(np.mean(hit)), 3) if hit else None, "range90": [round(float(x), 2) for x in np.quantile(boot, [.05, .95])] if boot else None,
            "never": round(float(np.mean([r["came_min"] is None for r in new])), 3) if new else None, "real_starts_told": int(sum(hit)),
            "radar_within_hour": round(float(np.mean([r["radar_min"] is not None and r["radar_min"] <= 60 for r in new])), 3) if new else None,
            "middle_notice_min": float(np.median([r["came_min"] for r, h in zip(new, hit) if h])) if any(hit) else None, "rows": new}


def choose(tabs: list[dict]) -> dict | None:
    ok = [t for t in tabs if t["buzzes"] >= 8 and t["storms"] >= 5 and t["within_hour"] >= 0.70]
    simple = lambda t: (t["spread"] is not None) + (t["rate"] != RATES[0])
    return max(ok, key=lambda t: (t["real_starts_told"], -simple(t), t["within_hour"])) if ok else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.minutesnow", description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["pick", "run", "ground", "train", "test"])
    ap.add_argument("--dir")
    ap.add_argument("--workers", type=int, default=5)
    a = ap.parse_args(argv)
    c = config.load("minute")
    if a.cmd in ("pick", "run"):
        with ProcessPoolExecutor(a.workers) as ex:
            if a.cmd == "pick":
                ws = [w for part in ex.map(pick, SPLITS) for w in part]
                FILE.write_text(json.dumps(ws, indent=1) + "\n")
                print({s: sum(w["split"] == s for w in ws) for s in SPLITS}, sum(len(w["airports"]) for w in ws))
            else:
                Path(a.dir).mkdir(parents=True, exist_ok=True)
                for line in ex.map(run, [(w, a.dir) for w in json.loads(FILE.read_text())]):
                    print(line, flush=True)
        return 0
    if a.cmd == "ground":
        ws = [ground(json.loads((Path(a.dir) / f"{w['id']}.json").read_text())) for w in json.loads(FILE.read_text())]
        CASES.write_text(json.dumps(ws) + "\n")
        return 0
    ws = [w for w in json.loads(CASES.read_text()) if w["split"] == a.cmd]
    f = OUT / f"snow_{a.cmd}.json"
    if a.cmd == "train":
        tabs = [table(ws, r, s, c) for r in RATES for s in SPREADS]
        best = choose(tabs)
        f.write_text(json.dumps({"lines": tabs, "chosen": best and {k: best[k] for k in ("rate", "spread")}}, indent=1) + "\n")
        for t in tabs:
            print({k: v for k, v in t.items() if k != "rows"})
        print("chosen", best and (best["rate"], best["spread"]))
        return 0
    line = json.loads((OUT / "snow_train.json").read_text())["chosen"]
    if not line:
        print("nothing was chosen on training: the test isn't looked at")
        return 1
    t = table(ws, line["rate"], line["spread"], c)
    t["pass"] = bool(t["buzzes"] >= 12 and t["storms"] >= 6 and t["within_hour"] >= 0.60 and t["never"] <= 0.20)
    f.write_text(json.dumps({"chosen": t, "shipped": table(ws, RATES[0], None, c)}, indent=1) + "\n")
    print({k: v for k, v in t.items() if k != "rows"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
