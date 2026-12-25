"""    python -m bb.stormtrend bake --run RUN [--now T]      prints {"batch", "result", "read"}: what bb.watchdog writes"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import cards, config, stormcamps, stormmodels, stormrun, stormtable, stormtrack

UTC = timezone.utc
MAIN = Path("ops/runs/storm/main")
MODELS = ("ecmwf", "gfs", "geps")


def cfg() -> dict:
    return stormmodels.cfg()["trend"]


def label(m: str) -> str:
    return stormmodels.cfg()["models"][m]["label"]


# ----- the runs, each read once --------------------------------------------------------------------------------------------
def area_for(p: dict) -> list[float]:
    n, s, w, e = a = cfg()["area"]
    d = cfg()["edge_deg"]
    return list(a) if s + d <= p["lat"] <= n - d and w + d <= p["lon"] <= e - d else list(stormtrack.box(p["lat"], p["lon"], stormtrack.cfg()))


def holds(area: list[float], p: dict) -> bool:
    d = min(cfg()["edge_deg"], 15)
    return area[1] + d <= p["lat"] <= area[0] - d and area[2] + d <= p["lon"] <= area[3] - d


def cycles(now: datetime) -> list[datetime]:
    """The runs compared, newest first."""
    e = int(cfg()["every_h"])
    t = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    t -= timedelta(hours=t.hour % e)
    return [t - timedelta(hours=e * k) for k in range(int(cfg()["back_h"]) // e + 1)]


def file(root: Path, t: datetime, m: str) -> Path:
    return root / MAIN / f"{t:%Y%m%d%H}-{m}.json"


def load(root: Path, t: datetime, m: str) -> dict | None:
    try:
        return json.loads(file(root, t, m).read_text())
    except (OSError, ValueError):
        return None


def read(now: datetime, root: Path, p: dict, get=None, runner=None, log=lambda *_: None) -> list[str]:
    """Reads every run that is out and not kept yet, newest first; [what was read]."""
    began, got = time.monotonic(), []
    for t in cycles(now):
        for m in MODELS:
            age = (now - t).total_seconds() / 3600
            if age < float(stormmodels.cfg()["models"][m]["after_h"]) or age > cfg()["keep_h"][m] or time.monotonic() - began > cfg()["read_s"]:
                continue
            old = load(root, t, m)
            if old and holds(old["area"], p):
                continue
            a = area_for(p)
            try:
                r = (runner or stormmodels.track_run)(m, t, tuple(a), get=get)
            except OSError as x:
                log(m, t, x)
                continue
            if len(r["missing"]) > cfg()["missing"]:
                log(m, t, "missing", len(r["missing"]))
                continue
            f = file(root, t, m)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps({"model": m, "run_utc": cards.utc_text(t), "area": a, "missing": r["missing"],
                                     "tracks": [[[h, round(la, 2), round(lo, 2), round(pa)] for h, la, lo, pa in k] for k in r["tracks"]]}, separators=(",", ":")) + "\n")
            got.append(f"{m} {t:%Y%m%d%H}")
            log("read", got[-1])
    return got


# ----- one storm, run by run -----------------------------------------------------------------------------------------------
def passes(d: dict, p: dict, storm: dict) -> dict:
    """Where one run takes the storm past the place: {run_utc, side, km, toward, pass_utc, hpa}, or {run_utc, none} when it has none in reach."""
    c, t = stormtrack.cfg()["camps"], cards.parse_utc(d["run_utc"], "run")
    h0 = (cards.parse_utc(storm["pass_utc"], "pass") - t).total_seconds() / 3600
    seen = [x for x in (stormcamps.passing(k, p["lat"], p["lon"]) for k in d["tracks"]) if x and x["km"] <= c["reach_km"]]
    x = stormcamps.match(seen, h0, storm.get("side_km"), c)
    if x is None:
        return {"run_utc": d["run_utc"], "none": True}
    return {"run_utc": d["run_utc"], "side": round(x["side"]), "km": round(x["km"]), "toward": stormtable.toward(x["x"], x["y"]),
            "pass_utc": cards.utc_text(t + timedelta(hours=x["h"])), "hpa": round(x["pa"] / 100)}


def model_line(m: str, p: dict, storm: dict, now: datetime, root: Path) -> dict:
    """{model, label, runs: oldest first}; runs that end before the storm is past say nothing, so they are left out."""
    out, after = [], timedelta(hours=stormtrack.cfg()["live"]["past_h"])
    for t in reversed(cycles(now)):
        d = load(root, t, m)
        if d and t + timedelta(hours=stormmodels.cfg()["models"][m]["reach_h"]) >= cards.parse_utc(storm["pass_utc"], "pass") + after:
            out.append(passes(d, p, storm))
    return {"model": m, "label": label(m), "runs": out}


def moved(line: dict) -> dict | None:
    """The newest run against the one `since_h` earlier (or the oldest there is, a day or more back)"""
    r = line["runs"]
    if not r or r[-1].get("none"):
        return None
    at = lambda x: cards.parse_utc(x["run_utc"], "run")                                      # noqa: E731
    want = at(r[-1]) - timedelta(hours=cfg()["since_h"])
    old = [x for x in r[:-1] if not x.get("none") and want <= at(x) <= at(r[-1]) - timedelta(hours=24)]
    if not old:
        return None
    a, b = old[0], r[-1]
    return {"since_utc": a["run_utc"], "km": b["km"] - a["km"], "shift": abs(b["side"] - a["side"]), "across": a["side"] * b["side"] < 0}


def spread(lines: list[dict]) -> dict | None:
    """"""
    s = [q["runs"][-1]["side"] for q in lines if q["runs"] and not q["runs"][-1].get("none")]
    return {"km": max(s) - min(s), "n": len(s)} if len(s) > 1 else None


def storm_entry(t: dict, p: dict, now: datetime, root: Path) -> dict:
    lines = [model_line(m, p, t["storm"], now, root) for m in MODELS]
    lines = [q | {"moved": moved(q)} for q in lines if q["runs"]]
    return {"pass_utc": t["storm"]["pass_utc"], "place": p["name"], "tz": p["tz"], "models": lines, "spread": spread(lines)}


def entries(rec: dict, now: datetime, root: Path) -> list[dict]:
    """Each storm the page shows, as the models' main runs have had it."""
    got = [storm_entry(t, stormrun.place_of(t, rec), now, root) for t in stormrun.tables(rec) if not stormrun._over(t, now)]
    return [s for s in got if any(len(q["runs"]) > 1 for q in s["models"])]


def latest(now: datetime, root: Path) -> dict | None:
    p = stormrun.place(now, root)
    rec = p and stormrun.last_for(p, stormrun.records(root, f"w{now - timedelta(days=4):%Y%m%dT%H%M%SZ}"), stormrun.settings()["same_place_km"])
    return rec if rec and stormrun.tables(rec) else None


# ----- the card ----------------------------------------------------------------------------------------------------------------
def card(rec: dict, storms: list[dict], now: datetime, run: str) -> dict:
    p = rec["place"]
    return cards.validate_card({
        "card_id": f"now/stormtrend/{rec['key'][6:]}", "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(hours=36)), "desk_version": cards.desk_version(), "writer": run, "model_runs": [],
        "payload": {"key": rec["key"][6:], "place": p["name"], "tz": p["tz"], "made_utc": cards.utc_text(now), "storms": storms, "record": record_line(config.ROOT)}})


def record_line(root: Path) -> dict | None:
    """How close each model has come, from the grades (bb.stormgrade): {day, storms, models: [{model, label, km}]}."""
    try:
        from bb import stormgrade
        return stormgrade.short(root)
    except (ImportError, OSError, ValueError, KeyError):
        return None


LAST = MAIN / "card.json"


def bake(run: str, now: datetime, root: Path | None = None, get=None, runner=None, log=lambda *_: None) -> dict:
    root = root or config.ROOT
    p = stormrun.place(now, root)
    if p is None:
        return {"result": "in the air", "batch": None, "read": []}
    got = read(now, root, p, get, runner, log)
    rec = latest(now, root)
    if rec is None:
        return {"result": "no storm on the page", "batch": None, "read": got}
    storms = entries(rec, now, root)
    c = card(rec, storms, now, run)
    same = {k: v for k, v in c["payload"].items() if k != "made_utc"}
    try:
        last = json.loads((root / LAST).read_text())
    except (OSError, ValueError):
        last = None
    if last == same or not storms:
        return {"result": "nothing new" if storms else "no runs to compare yet", "batch": None, "read": got}
    f = stormrun.folder(root, run) / "trend.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"writer": run, "writes": [{"op": "set", "collection": "cards", "doc_id": cards.doc_id(c["card_id"]), "data": c}]}, indent=1))
    return {"result": f"{len(storms)} storm{'s' * (len(storms) > 1)}", "batch": str(f.relative_to(root)), "read": got}


def written(run: str, root: Path | None = None) -> None:
    """The card is in the app: the next run writes it again only when something in it changed."""
    root = root or config.ROOT
    d = json.loads((stormrun.folder(root, run) / "trend.json").read_text())["writes"][0]["data"]["payload"]
    (root / LAST).parent.mkdir(parents=True, exist_ok=True)
    (root / LAST).write_text(json.dumps({k: v for k, v in d.items() if k != "made_utc"}, separators=(",", ":")) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.stormtrend")
    ap.add_argument("cmd", choices=["bake"])
    ap.add_argument("--run", required=True)
    ap.add_argument("--now")
    ap.add_argument("--grade", action="store_true", help="also grade the storms that are over (bb.stormgrade)")
    a = ap.parse_args(argv)
    now = cards.parse_utc(a.now, "--now") if a.now else datetime.now(UTC)
    out = bake(a.run, now, log=lambda *x: print(*x, file=sys.stderr, flush=True))
    if a.grade:
        try:
            from bb import stormgrade
            out["graded"] = [f.name for f in stormgrade.step(now, config.ROOT)]
        except Exception as x:  # noqa: BLE001 - a fault in the grades never costs the storm page its card
            out["result"] += f"; grades failed: {type(x).__name__}: {str(x)[:100]}"
    print(json.dumps(out, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
