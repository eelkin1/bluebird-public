"""Does the satellite's cloud agree with what airports report? (the live look at the sky; builder only, needs h5py)

At each hour, over about 100 airports in the lower 48: the share of sky within 4 km that the satellite says is cloudy and the
height of its top (bb.minute.sky, the same code the app's picture uses), against the airport's own report within 10 minutes.
Automated airports see nothing above 12,000 ft, so a clear report there is only held against cloud lower than that. High cloud is
held against the airports whose observers report it: those that did so at least once in the period.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from bb import config
from bb.minute import sky as K
from bb.minute.radar import http_get
from bb.minute.service import _get_range

UTC, FT = dt.timezone.utc, 0.3048
STATIONS = ("BOS BTV PWM ALB BUF JFK EWR PHL PIT BWI IAD RIC ORF RDU GSO CLT CAE CHS SAV JAX MCO TPA MIA ATL BHM MOB JAN MSY MEM BNA TYS SDF CVG CMH CLE DTW GRR "
            "FWA IND ORD MKE MSN GRB MSP DLH INL FAR BIS RAP FSD OMA DSM STL SGF MCI ICT TUL OKC DFW AUS SAT IAH CRP BRO LIT SHV AMA LBB MAF ABQ DEN PUB GLD "
            "CYS CPR BIL GTF MSO BOI SLC LAS PHX TUS FLG RNO SFO SMF FAT LAX SAN PDX SEA GEG YKM MFR EUG ELP GJT").split()
SHARE = {"CLR": 0.0, "SKC": 0.0, "FEW": 0.19, "SCT": 0.44, "BKN": 0.75, "OVC": 1.0, "VV": 1.0}
HIGH_M = 3660.0


def reports(start: dt.datetime, end: dt.datetime) -> list[dict]:
    q = [("station", s) for s in STATIONS] + [("data", d) for d in [f"{k}{i}" for i in range(1, 5) for k in ("skyc", "skyl")]]
    a, b = start - dt.timedelta(minutes=15), end + dt.timedelta(minutes=15)
    q += [("sts", a.strftime("%Y-%m-%dT%H:%MZ")), ("ets", b.strftime("%Y-%m-%dT%H:%MZ")), ("tz", "UTC"), ("format", "onlycomma"), ("latlon", "yes"),
          ("missing", "empty"), ("report_type", "3"), ("report_type", "4")]
    text = http_get("https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?" + urllib.parse.urlencode(q), 90).decode()
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        lay = [(r[f"skyc{i}"].strip(), float(r[f"skyl{i}"] or 0) * FT) for i in range(1, 5) if r.get(f"skyc{i}", "").strip() in SHARE]
        if lay:
            out.append({"id": r["station"], "at": dt.datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC), "lat": float(r["lat"]), "lon": float(r["lon"]), "layers": lay})
    return out


def one_hour(at: dt.datetime, rep: list[dict], cfg: dict) -> list[dict]:
    rows = []
    for sat in cfg["satellites"]:
        mine = [r for r in rep if abs((r["at"] - at).total_seconds()) <= 600 and K.satellite(r["lat"], r["lon"], cfg)["id"] == sat["id"]]    # every airport must be in some satellite's picture
        if not mine:
            continue
        lists = {k: K.scans(sat, p, "", at - dt.timedelta(minutes=12), at + dt.timedelta(minutes=4), http_get) for k, (p, _) in K.PRODUCTS.items()}
        whole = [s for s in lists["top"] if all(s in v for v in lists.values())]
        if not whole:
            continue
        s, lon0 = whole[-1], sat["lon0"]
        box = [f(v) for f, v in zip((min, max, min, max), zip(*(K.bounds(r["lat"], r["lon"], 20, lon0, 18000.0) for r in mine)))]
        p = {k: K.Piece(f"{sat['bucket']}/{lists[k][s][0]}", lists[k][s][1], v, tuple(box), _get_range) for k, (_, v) in K.PRODUCTS.items()}
        K.ready(p, cfg)
        for r in {q["id"]: q for q in mine}.values():
            c = K.clouds(p, *K.ground(r["lat"], r["lon"], 6, 1), cfg)
            rows.append({"id": r["id"], "at": r["at"].isoformat(), "scan": K.started(s).isoformat(), "layers": r["layers"], **K.over(c, 1, cfg["over"]["km"])})
    return rows


def score(rows: list[dict]) -> dict:
    blind = sum(r.get("cover") is None for r in rows)
    rows = [r for r in rows if r.get("cover") is not None]
    seers = {r["id"] for r in rows if any(h > HIGH_M for _, h in r["layers"])}
    top = lambda r: r.get("top_m") or 0
    low = [r for r in rows if any(SHARE[c] >= 0.75 and h <= HIGH_M for c, h in r["layers"])]
    clear = [r for r in rows if all(SHARE[c] == 0 for c, _ in r["layers"])]
    high = [r for r in rows if r["id"] in seers and max(h for _, h in r["layers"]) > HIGH_M and max(SHARE[c] for c, h in r["layers"] if h > HIGH_M) >= 0.75]
    really = [r for r in clear if r["id"] in seers]
    base = lambda r: min(h for c, h in r["layers"] if SHARE[c] >= 0.75)
    pct = lambda ok, all_: {"n": len(all_), "right": round(sum(map(ok, all_)) / len(all_), 2) if all_ else None}
    return {"reports": len(rows), "no_look": blind, "airports": len({r["id"] for r in rows}), "airports_that_report_high_cloud": len(seers),
            "low_overcast_seen": pct(lambda r: r["cover"] >= 0.5, low),
            "clear_no_low_cloud_drawn": pct(lambda r: r["cover"] < 0.5 or top(r) > HIGH_M, clear),
            "clear_by_an_observer_and_clear_here": pct(lambda r: r["cover"] < 0.5, really),
            "high_overcast_seen": pct(lambda r: r["cover"] >= 0.5, high),
            "top_above_the_airports_base": pct(lambda r: top(r) >= base(r) - 300, [r for r in low if r["cover"] >= 0.5])}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--every", type=int, default=6)
    ap.add_argument("--out")
    a = ap.parse_args()
    t0, t1 = (dt.datetime.strptime(v, "%Y-%m-%dT%H").replace(tzinfo=UTC) for v in (a.start, a.end))
    K.Remote.BLOCK = 1 << 21          # nearly the whole file is wanted here: fewer, bigger reads
    cfg, rep = config.load("minute")["sky"], reports(t0, t1)
    hours = [t0 + dt.timedelta(hours=h) for h in range(0, int((t1 - t0).total_seconds() // 3600) + 1, a.every)]
    with ThreadPoolExecutor(3) as pool:
        got = [r for rows in pool.map(lambda t: one_hour(t, rep, cfg), hours) for r in rows]
    for g in got:
        g["day"] = 14 <= int(g["at"][11:13]) <= 21
    out = {"start": a.start, "end": a.end, "hours": len(hours), "all": score(got), "day": score([g for g in got if g["day"]]), "night": score([g for g in got if not g["day"]])}
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(out, indent=1) + "\n")
    Path("/tmp/skycheck_rows.json").write_text(json.dumps(got, default=str))
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
