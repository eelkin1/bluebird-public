"""Draws the study once: mornings, airports and what each page is used for. The result, plan.json, is in the repository.
    uv run --frozen python study/plan.py     (needs the network: a morning whose files are missing or were posted late never enters)"""
import concurrent.futures as cf
import random
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from lib import CFG, HERE, UTC, ec_posted, posted, write
from places import PLACES

REGIONS = sorted({p[5] for p in PLACES})


def issue(d: date) -> datetime:
    h, m = CFG["issue_et"]
    return datetime(d.year, d.month, d.day, h, m, tzinfo=ZoneInfo("America/New_York")).astimezone(UTC)


def usable(d: date) -> bool:
    """The last file of each source was posted by the cut-off, and the Blend's later runs exist."""
    n, y = issue(d), d - timedelta(days=1)
    nbm = f"https://noaa-nbm-grib2-pds.s3.amazonaws.com/blend.{d:%Y%m%d}/%s/text/blend_%stx.t%sz"
    urls = [f"https://noaa-gefs-pds.s3.amazonaws.com/gefs.{d:%Y%m%d}/00/atmos/pgrb2sp25/gep30.t00z.pgrb2s.0p25.f126",
            f"https://noaa-gefs-pds.s3.amazonaws.com/gefs.{y:%Y%m%d}/12/atmos/pgrb2sp25/gep30.t12z.pgrb2s.0p25.f066",
            f"https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{d:%Y%m%d}/06/atmos/gfs.t06z.pgrb2.0p25.f066",
            f"https://noaa-hrrr-bdp-pds.s3.amazonaws.com/hrrr.{d:%Y%m%d}/conus/hrrr.t06z.wrfsfcf48.grib2.idx",
            *(nbm % ("07", p, "07") for p in ("nbs", "nbe", "nbp"))]
    try:
        for c in ("13", "19"):
            for p in ("nbs", "nbe", "nbp"):
                posted(nbm % (c, p, c))
        return ec_posted(d, 126) <= n and all(posted(u) <= n for u in urls)
    except Exception:  # noqa: BLE001 - a missing file
        return False


def days(a: str, b: str) -> list[date]:
    x, y = date.fromisoformat(a), date.fromisoformat(b)
    return [x + timedelta(days=k) for k in range((y - x).days + 1)]


def keep(mornings, rows):
    """What this study uses of the first draw: its real mornings but the dropped one, two pages of five airports each; and one page for every development morning."""
    gone = {f"{issue(date.fromisoformat(d)):%Y%m%dT%H%M}" for d in CFG["dropped"]}
    mornings = [m for m in mornings if m["kind"] != "winter" and m["stamp"] not in gone]
    rows = [{**r, "stages": [1]} for r in rows if r["id"][-1] in "AB" and r["stamp"] not in gone]
    rng = random.Random(CFG["seed"] + 1)
    for m in mornings:
        if m["kind"] == "practice":
            m["places"] = [rng.choice([p[0] for p in PLACES if p[5] == g]) for g in rng.sample(REGIONS, 5)]
            rows.append({"id": m["stamp"][:8] + "P", "stamp": m["stamp"], "half": 0, "stages": [0]})
        else:
            m["places"] = m["places"][:10]
    return mornings, rows


def main():
    rng = random.Random(CFG["seed"])
    real, cold = days(CFG["real"]["first"], CFG["real"]["last"]), days(CFG["winter"]["first"], CFG["winter"]["last"])
    with cf.ThreadPoolExecutor(16) as ex:
        ok = dict(zip(real + cold, ex.map(usable, real + cold)))
    left_out = [d.isoformat() for d in real + cold if not ok[d]]
    s = CFG["used_before"]
    used = {date.fromisoformat(s["from"]) + timedelta(days=s["every_days"] * k) for k in range(s["count"])}
    cold = sorted(rng.sample([d for d in cold if ok[d]], CFG["winter"]["pages"]))
    rows, mornings = [], []
    for d in [d for d in real if ok[d]] + cold:
        kind = "winter" if d in cold else "practice" if d in used else "real"
        stamp = f"{issue(d):%Y%m%dT%H%M}"
        # the airports are drawn by lot alone: nothing about the weather decides which are asked about
        draw = [rng.choice([p[0] for p in PLACES if p[5] == r]) for r in rng.sample(REGIONS, 10)] if kind != "practice" else []
        draw = draw[:5] if kind == "winter" else draw + rng.sample([p[0] for p in PLACES if p[0] not in draw], 10) if draw else []
        mornings.append({"stamp": stamp, "kind": kind, "places": draw, "seed": rng.randrange(10**9)})
        if kind == "real":
            rows += [{"id": f"{d:%Y%m%d}A", "stamp": stamp, "half": 0, "stages": [1, 2, 4]}, {"id": f"{d:%Y%m%d}B", "stamp": stamp, "half": 1, "stages": [1]},
                     {"id": f"{d:%Y%m%d}C", "stamp": stamp, "half": 2, "stages": [5]}, {"id": f"{d:%Y%m%d}D", "stamp": stamp, "half": 3, "stages": [5]}]
        elif kind == "winter":
            rows.append({"id": f"{d:%Y%m%d}W", "stamp": stamp, "half": 0, "stages": [3]})
    rng.shuffle(rows)                       # so a stage stopped part way is still a fair sample of the year
    mornings, rows = keep(mornings, rows)
    write(HERE / "plan.json", {"seed": CFG["seed"], "left_out": left_out, "mornings": mornings, "pages": rows})
    c = lambda f, X=rows: sum(map(bool, map(f, X)))  # noqa: E731
    print({k: c(lambda m, k=k: m["kind"] == k, mornings) for k in ("real", "practice", "winter")}, "mornings;", len(rows), "pages; left out", len(left_out), left_out)


if __name__ == "__main__":
    main()
