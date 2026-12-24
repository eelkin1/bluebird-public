"""ECMWF's own snowfall against Open-Meteo's version of it, on past storms (ops/prereg/ecmwf-snow-cutoff.md).

Open-Meteo passes on ECMWF's own snowfall (`sf`), except where the model's ground and the place's looked-up height differ by
more than 100 m: there it deletes the snow of every hour whose 2 m temperature, moved to the place's height, is 0 C or above
(its `VariableHourly.swift`, "corrections if elevation difference exceeds 100m"). Its ensemble runs are not archived, but
ECMWF's files are, so both versions are rebuilt here from the same run, members, grid cell and window.

    Every step but heights takes `--region app` for the held-out states (default: New England).

    python -m bb.snowcut heights            Open-Meteo's own ground heights for the box (needs `omfiles`; build only)
    python -m bb.snowcut truth              measured snowfall (ACIS)
    python -m bb.snowcut fetch [--part i/n] the runs, cut to the boxes (resumes; about 1 GB a run read, 191 runs)
    python -m bb.snowcut table              one line per station, day and lead -> data/snowcut/table_<region>.csv.gz
    python -m bb.snowcut score              reports/snowcut_<region>.json
"""

from __future__ import annotations

import csv
import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

UTC = timezone.utc
OUT = Path("data/snowcut")
RAW = Path("out/snowcut")                   # the cut-down runs: big, not committed
BASES = ["https://storage.googleapis.com/ecmwf-open-data", "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com"]
SPANS = [(date(2025, 11, 22), date(2026, 4, 10)), (date(2026, 11, 1), date(2026, 12, 21))]
LEADS = {1: 12, 3: 60, 5: 108}              # lead day -> the window's first hour; each window is 24 h
STEP = 3
# "ne" is the test; "app" is the held-out check of the 1 C line (amendment 2). box: lat0, lat1, lon0, lon1.
REGIONS = {"ne": {"states": "VT,NH,ME,MA,CT,RI", "box": (40.5, 47.75, -74.0, -66.5)},
           "app": {"states": "NY,PA,MD,WV,VA,NC", "box": (35.0, 45.25, -83.75, -71.75)}}
RULE_M, LAPSE = 100.0, 0.0065
INCH_MM = 2.54                              # an inch of snow at 10:1, in mm of water
WARM_LINES = (0.5, 1.0, 1.5, 2.0)           # exploratory


# ----- Open-Meteo's rule --------------------------------------------------------------------------------------
def hermite(a, b, c, d, x):
    """The curve Open-Meteo draws between two model steps b and c."""
    p = -a / 2 + 1.5 * b - 1.5 * c + d / 2
    q = a - 2.5 * b + 2 * c - d / 2
    r = -a / 2 + c / 2
    return p * x ** 3 + q * x ** 2 + r * x + b


def hourly_temps(t: np.ndarray) -> np.ndarray:
    """t[step, ...] at steps -1..n+1 around n whole blocks (n + 3 rows) -> the 3n hours ending each block hour, rounded to
    0.05 C as Open-Meteo stores them."""
    out = []
    for i in range(1, t.shape[0] - 2):
        for h in range(1, STEP + 1):
            v = t[i + 1] if h == STEP else hermite(t[i - 1], t[i], t[i + 1], t[i + 2], h / STEP)
            out.append(np.round(v * 20) / 20)
    return np.stack(out)


def cut_total(sf: np.ndarray, t: np.ndarray, model_m: float, place_m: float, line_c: float = 0.0,
              always: bool = False) -> np.ndarray:
    """Window snow water by member after the deletion. sf[block, member] mm; t[block + 3, member] C at the model's ground."""
    if not always and abs(model_m - place_m) <= RULE_M:
        return sf.sum(axis=0)
    th = hourly_temps(t) + (model_m - place_m) * LAPSE
    return (np.repeat(sf / STEP, STEP, axis=0) * (th < line_c)).sum(axis=0)


def pick_cell(h: np.ndarray, lat: float, lon: float, el: float) -> tuple[int, int, float]:
    """Open-Meteo's grid cell for a place (its `Gridable.findPointTerrainOptimised`): the nearest, unless its height is over
    100 m off and a cell of the 3 x 3 around it fits better even after 30 m of height for each km of distance. The nearest
    cell's own distance isn't charged. h: heights, south to north from 90 S, west to east from 180 W; -999 is sea."""
    y, x = math.floor((lat + 90) * 4 + 0.5), math.floor((lon + 180) * 4 + 0.5)
    c = float(h[y, x])
    if abs(c - el) <= RULE_M:
        return y, x, c
    least, best = abs(c - el), None
    for yy in (y - 1, y, y + 1):
        for xx in (x - 1, x, x + 1):
            e = float(h[yy, xx])
            km = math.hypot(yy / 4 - 90 - lat, xx / 4 - 180 - lon) * 111
            if e > -999 and km < 50 and abs(e - el) + km * 30 < least:
                least, best = abs(e - el) + km * 30, (yy, xx, e)
    return best if best and least <= 1500 else (y, x, c)


# ----- the runs -----------------------------------------------------------------------------------------------
def days() -> list[date]:
    return [a + timedelta(days=i) for a, b in SPANS for i in range((b - a).days + 1)]


def _get(path: str, rng: str | None = None) -> bytes:
    from bb import net
    err: Exception | None = None
    for base in BASES:
        try:
            return net.default().get(f"{base}/{path}", rng, cache=False)
        except OSError as x:
            err = x
    raise err or OSError(path)


def _box(msg: bytes, box: tuple) -> np.ndarray:
    import eccodes
    g = eccodes.codes_new_from_message(msg)
    try:
        if (eccodes.codes_get(g, "Ni"), eccodes.codes_get(g, "Nj")) != (1440, 721):
            raise ValueError("not the 0.25 degree grid")
        lon0 = eccodes.codes_get(g, "longitudeOfFirstGridPointInDegrees")
        v = eccodes.codes_get_values(g).reshape(721, 1440)[::-1]
    finally:
        eccodes.codes_release(g)
    v = np.roll(v, round((lon0 + 180) * 4) % 1440, axis=1)
    a, b, c, d = box
    return v[round((a + 90) * 4):round((b + 90) * 4) + 1, round((c + 180) * 4):round((d + 180) * 4) + 1].astype("f4")


def _index(d: date, f: int) -> dict[tuple[str, int], tuple[int, int]]:
    text = _get(f"{d:%Y%m%d}/00z/ifs/0p25/enfo/{d:%Y%m%d}000000-{f}h-enfo-ef.index").decode()
    rows = [json.loads(x) for x in text.splitlines() if x.strip()]
    return {(r["param"], int(r.get("number", 0))): (int(r["_offset"]), int(r["_length"]))
            for r in rows if r.get("levtype") == "sfc" and r["param"] in ("sf", "2t")}


def fetch_day(d: date, pool: ThreadPoolExecutor, region: str = "ne") -> str:
    """One run, cut to the box. The steps inside a window are read only for the members with an inch at some station the
    rule reaches: for the rest the window's two ends say it all, since the rule only ever takes snow away."""
    out = RAW / region / f"{d:%Y%m%d}.npz"
    cells = {(s["i"], s["j"]) for s in stations(region) if s["inside"] and s["reached"]}
    idx: dict[int, dict] = {}
    got: dict[tuple[str, int, int], np.ndarray] = {}
    if out.exists():                    # a member missing from an earlier read is topped up
        z = np.load(out)
        for k in z.files:
            if k not in ("members", "full"):
                p, f = k.split("_")
                a = z[k]
                got |= {(p, int(f), int(m)): a[i] for i, m in enumerate(z["members"]) if not np.isnan(a[i]).all()}
    had = len(got)

    def read(want: list[tuple[str, int]], only: dict[tuple[str, int], set[int]] | None = None) -> dict:
        if only is not None:
            only = {k: v - {m for p, f, m in got if (p, f) == k} for k, v in only.items()}
            want = [k for k in want if only[k]]
        for f in {f for _, f in want} - set(idx):
            idx[f] = _index(d, f)
        jobs = [(p, f, m, *at) for p, f in want for (q, m), at in idx[f].items()
                if q == p and (only is None or m in only[(p, f)])]

        def one(j):
            p, f, m, o, n = j
            return (p, f, m), _box(_get(f"{d:%Y%m%d}/00z/ifs/0p25/enfo/{d:%Y%m%d}000000-{f}h-enfo-ef.grib2", f"bytes={o}-{o + n - 1}"),
                                    REGIONS[region]["box"])
        return dict(pool.map(one, jobs))

    if not had:
        got = read([("sf", f0 + x) for f0 in LEADS.values() for x in (0, 24)])
    only: dict[tuple[str, int], set[int]] = {}
    full = []
    for lead, f0 in LEADS.items():
        ms = {m for p, f, m in got if f == f0} & {m for p, f, m in got if f == f0 + 24}
        wet = {m for m in ms if any(float(got[("sf", f0 + 24, m)][i, j] - got[("sf", f0, m)][i, j]) * 1000 >= INCH_MM - 1e-6 for i, j in cells)}
        if wet:
            full.append(lead)
            for key in [("sf", f0 + x) for x in range(STEP, 24, STEP)] + [("2t", f0 + x) for x in range(-STEP, 24 + 2 * STEP, STEP)]:
                only[key] = wet
    got |= read(list(only), only)
    if had == len(got):
        return "had"
    mem = sorted({m for _, _, m in got})
    arr = {"members": np.array(mem), "full": np.array(full)}
    for p, f in sorted({(p, f) for p, f, _ in got}):
        ref = next(v for (q, g, _), v in got.items() if (q, g) == (p, f))
        arr[f"{p}_{f}"] = np.stack([got.get((p, f, m), np.full_like(ref, np.nan)) for m in mem])
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".part.npz")
    np.savez_compressed(tmp, **arr)
    tmp.rename(out)
    return f"{len(mem)} members, leads {full}"


# ----- the stations -------------------------------------------------------------------------------------------
def inches(x: str) -> float | None:
    if x in ("M", "S") or x.endswith("A"):          # missing, or a total over several days
        return None
    return 0.0 if x == "T" else float(x)


def truth(region: str = "ne") -> None:
    import urllib.request
    keep: dict = {}
    for a, b in SPANS:
        q = {"state": REGIONS[region]["states"], "sdate": str(a), "edate": str(b + timedelta(days=6)),
             "elems": [{"name": "snow", "interval": "dly", "duration": "dly", "add": "t"}], "meta": "name,ll,elev,sids,state"}
        q["edate"] = min(q["edate"], str(datetime.now(UTC).date()))
        r = urllib.request.Request("https://data.rcc-acis.org/MultiStnData", json.dumps(q).encode(), {"Content-Type": "application/json"})
        for s in json.load(urllib.request.urlopen(r, timeout=170))["data"]:
            m = s["meta"]
            if "elev" not in m or "ll" not in m:
                continue
            st = keep.setdefault(m["sids"][0].split()[0], {"name": m["name"], "state": m["state"], "lat": m["ll"][1], "lon": m["ll"][0],
                                                           "el": round(m["elev"] * 0.3048, 1), "snow": {}})
            for i, x in enumerate(s["data"]):
                v, hr = x[0]
                if hr in (5, 6, 7, 8, 9) and inches(v) is not None:
                    st["snow"][str(a + timedelta(days=i))] = inches(v)
    first = str(SPANS[0][1] + timedelta(days=6))
    keep = {k: v for k, v in keep.items() if sum(d <= first for d in v["snow"]) >= 100}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"truth_{region}.json").write_text(json.dumps(keep, separators=(",", ":"), sort_keys=True))
    print(len(keep), "stations")


def heights() -> None:
    import urllib.request

    import omfiles
    OUT.mkdir(parents=True, exist_ok=True)
    RAW.mkdir(parents=True, exist_ok=True)
    f = RAW / "HSURF.om"
    f.write_bytes(urllib.request.urlopen("https://openmeteo.s3.amazonaws.com/data/ecmwf_ifs025_ensemble/static/HSURF.om", timeout=60).read())
    h = np.array(omfiles.OmFileReader(str(f))[:])
    h[np.isnan(h)] = -999
    np.savez_compressed(OUT / "heights.npz", h=np.round(h).astype("i2"))


def stations(region: str = "ne") -> list[dict]:
    h = np.load(OUT / "heights.npz")["h"]
    out = []
    for k, s in json.loads((OUT / f"truth_{region}.json").read_text()).items():
        y, x, e = pick_cell(h, s["lat"], s["lon"], s["el"])
        if e <= -999:
            continue
        a, b, c, d = REGIONS[region]["box"]
        i, j = y - round((a + 90) * 4), x - round((c + 180) * 4)
        inside = 0 <= i <= round((b - a) * 4) and 0 <= j <= round((d - c) * 4)
        out.append(s | {"id": k, "inside": inside, "i": i, "j": j, "model_m": e, "reached": abs(e - s["el"]) > RULE_M})
    return out


COLS = ["run", "lead", "day", "id", "obs_in", "n", "own1", "cut1", "own4", "cut4", "own_mm", "snow_t"] + [f"w{x}" for x in WARM_LINES] + ["w1.0_4"]


def day_rows(d: date, st: list[dict], region: str) -> list[list]:
    z = np.load(RAW / region / f"{d:%Y%m%d}.npz")
    rows, have = [], {}

    def field(k: str) -> np.ndarray:
        if k not in have:
            have[k] = z[k]
        return have[k]
    for lead, f0 in LEADS.items():
        day = str(d + timedelta(days=(f0 + 24) // 24))
        for s in st:
            obs = s["snow"].get(day)
            if obs is None:
                continue
            i, j = s["i"], s["j"]

            def p(v, inch):
                return round(float((v >= inch * INCH_MM - 1e-6).mean()), 4)
            own = (field(f"sf_{f0 + 24}")[:, i, j] - field(f"sf_{f0}")[:, i, j]).astype("f8") * 1000
            n = ~np.isnan(own)
            own = np.maximum(own[n], 0)
            one, four, mm = p(own, 1), p(own, 4), round(float(own.mean()), 2)
            cut, warm, snow_t = [one, four], [one] * len(WARM_LINES) + [four], ""
            wet = own >= INCH_MM - 1e-6
            if s["reached"] and wet.any():
                acc = np.stack([field(f"sf_{f0 + x}")[n, i, j][wet] for x in range(0, 25, STEP)]).astype("f8") * 1000
                t = np.stack([field(f"2t_{f0 + x}")[n, i, j][wet] for x in range(-STEP, 24 + 2 * STEP, STEP)]).astype("f8") - 273.15
                if np.isnan(acc).any() or np.isnan(t).any():
                    raise ValueError(f"{d} lead {lead}: a member with an inch lacks a step")
                sf = np.maximum(np.diff(acc, axis=0), 0)

                def after(line: float, inch: float) -> float:       # share of all members
                    return round(float((cut_total(sf, t, s["model_m"], s["el"], line) >= inch * INCH_MM - 1e-6).sum()) / len(own), 4)
                cut, warm = [after(0, 1), after(0, 4)], [after(w, 1) for w in WARM_LINES] + [after(1.0, 4)]
                snow_t = round(float(((t[1:-2] + t[2:-1]) / 2 * sf).sum() / sf.sum()), 2)
            rows.append([d, lead, day, s["id"], obs, len(own), one, cut[0], four, cut[1], mm, snow_t] + warm)
    return rows


def table(region: str = "ne") -> None:
    import gzip
    import io
    from concurrent.futures import ProcessPoolExecutor
    st = [s for s in stations(region) if s["inside"]]
    have = [d for d in days() if (RAW / region / f"{d:%Y%m%d}.npz").exists()]
    text = io.StringIO()
    with ProcessPoolExecutor(4) as ex:
        w = csv.writer(text, lineterminator="\n")
        w.writerow(COLS)
        for rows in ex.map(day_rows, have, [st] * len(have), [region] * len(have)):
            w.writerows(rows)
    (OUT / f"table_{region}.csv.gz").write_bytes(gzip.compress(text.getvalue().encode(), mtime=0))
    print(len(have), "runs of", len(days()), "missing:", [str(d) for d in days() if d not in have])


# ----- the score ----------------------------------------------------------------------------------------------
def brier_gap(rows: list[dict], a: str, b: str, inch: float, draws: int = 2000, seed: int = 23) -> dict:
    """Brier of a and b, and b less a (positive: a is closer) with its 90% interval over whole 3-day blocks of dates."""
    if not rows:
        return {"n": 0}
    y = np.array([r["obs_in"] >= inch - 1e-9 for r in rows], float)
    pa, pb = (np.array([r[k] for r in rows]) for k in (a, b))
    diff = (pb - y) ** 2 - (pa - y) ** 2
    block = np.array([date.fromisoformat(r["day"]).toordinal() // 3 for r in rows])
    u, inv = np.unique(block, return_inverse=True)
    tot, cnt = np.bincount(inv, diff), np.bincount(inv)
    pick = np.random.default_rng(seed).integers(0, len(u), (draws, len(u)))
    g = tot[pick].sum(axis=1) / cnt[pick].sum(axis=1)

    def calls(p):
        return {"hits": int(((p >= 0.5) & (y == 1)).sum()), "misses": int(((p < 0.5) & (y == 1)).sum()),
                "false_alarms": int(((p >= 0.5) & (y == 0)).sum())}
    return {"n": len(rows), "blocks": len(u), "stations": len({r["id"] for r in rows}), "happened": round(float(y.mean()), 4),
            a: {"brier": round(float(((pa - y) ** 2).mean()), 5), "mean_p": round(float(pa.mean()), 4)} | calls(pa),
            b: {"brier": round(float(((pb - y) ** 2).mean()), 5), "mean_p": round(float(pb.mean()), 4)} | calls(pb),
            "gap": round(float(diff.mean()), 5), "gap90": [round(float(np.quantile(g, q)), 5) for q in (0.05, 0.95)]}


def rows_in(region: str = "ne") -> list[dict]:
    import gzip
    st = {s["id"]: s for s in stations(region)}
    out = []
    with gzip.open(OUT / f"table_{region}.csv.gz", "rt") as f:
        for r in csv.DictReader(f):
            s = st[r["id"]]
            for k in COLS[4:]:
                r[k] = float(r[k]) if r[k] != "" else None
            out.append(r | {"lead": int(r["lead"]), "state": s["state"], "off_m": s["model_m"] - s["el"]})
    return out


def score(region: str = "ne") -> dict:
    rows = rows_in(region)
    main = [r for r in rows if abs(r["off_m"]) > RULE_M]
    near = [r for r in main if r["snow_t"] is not None and -1.5 <= r["snow_t"] <= 2]
    groups = {"primary": main} | {f"lead {k}": [r for r in main if r["lead"] == k] for k in LEADS} | {
        "winter 2025-26": [r for r in main if r["day"] < "2026-07"], "autumn 2026": [r for r in main if r["day"] > "2026-07"],
        "towns lower": [r for r in main if r["off_m"] > 0], "towns higher": [r for r in main if r["off_m"] < 0],
        "near freezing": near, "forecast, didn't come": [r for r in main if r["own1"] >= 0.3 and r["obs_in"] < 1],
        "an inch fell": [r for r in main if r["obs_in"] >= 1], "same height (no difference)": [r for r in rows if abs(r["off_m"]) <= RULE_M]}
    pairs = {"own_v_cut": ("own1", "cut1", "own4", "cut4"), "line1_v_cut": ("w1.0", "cut1", "w1.0_4", "cut4"),
             "line1_v_own": ("w1.0", "own1", "w1.0_4", "own4")}
    res = {k: {"one_inch": {g: brier_gap(v, a, b, 1) for g, v in groups.items()},
               "four_inch": {g: brier_gap(v, c, d, 4) for g, v in groups.items()}} for k, (a, b, c, d) in pairs.items()}
    res["exploratory_lines"] = {str(w): brier_gap(main, f"w{w}", "cut1", 1) for w in WARM_LINES}
    if region == "app":
        nc = [s for s in stations(region) if s["state"] == "NC" and 35.4 <= s["lat"] <= 36.5 and -79.6 <= s["lon"] <= -78.2]
        res["durham"] = {"stations_near": len(nc), "rule_reaches": sum(s["reached"] for s in nc),
                         "largest_height_gap_m": round(max(abs(s["model_m"] - s["el"]) for s in nc), 1)}
    g = res["own_v_cut"]["one_inch"]["primary"]["gap90"]
    res["verdict"] = "own" if g[0] > 0 else "cut" if g[1] < 0 else "too thin"
    Path(f"reports/snowcut_{region}.json").write_text(json.dumps(res, indent=1) + "\n")
    return res


def main(argv: list[str]) -> int:
    region = "ne"
    if "--region" in argv:
        k = argv.index("--region")
        region, argv = argv[k + 1], argv[:k] + argv[k + 2:]
    if argv[:1] == ["fetch"]:
        i, n = (int(x) for x in argv[2].split("/")) if argv[1:2] == ["--part"] else (0, 1)
        with ThreadPoolExecutor(16) as pool:
            for d in days()[i::n]:
                try:
                    print(d, fetch_day(d, pool, region), flush=True)
                except Exception as x:  # noqa: BLE001 - a run that can't be read is a named gap; a rerun tries it again
                    print(d, "FAILED", type(x).__name__, str(x)[:120], flush=True)
        return 0
    if argv == ["heights"]:
        heights()
    elif argv == ["truth"]:
        truth(region)
    elif argv == ["table"]:
        table(region)
    elif argv == ["score"]:
        print(json.dumps(score(region), indent=1))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
