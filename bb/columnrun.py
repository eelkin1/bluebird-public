"""V1 The Column, segment 7: the scheduled side. The hourly watchdog bakes the Column for the places that matter now
and hands the run the documents to write.

Which places (config/column.yaml `run`): each active plan with a place whose window overlaps the next `hours`, and
each briefing case asked in the last `case_days` days about a point whose window does; at most `max_places`, plans
first, nearest in time first. A place is baked again only when a newer HRRR cycle is out than the one on the page.

What a run writes (JC-V1-2, revised in segment 7): every part as a NEW document `<key>~<cycle>~<n>` in collection
`scenes` (one ArtifactData set per part, from its file), then the card `now/column/<key>` carrying the index (part
ids, sizes, sha256s) through the normal card batch, then a delete of the parts of the bake the card no longer names
(each part is written once, so its version is 1). The page reads the card, so it never mixes two bakes.

    python -m bb.columnrun plan [--now T]             the places and whether each is due (no network)
    python -m bb.columnrun bake --run RUN [--now T]   bake what's due; prints the docs, the card batch, the deletes
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from bb import cards, column, config, plans

UTC = dt.timezone.utc
ROOT = config.ROOT
RECORDS = Path("ops/runs/column")


def settings() -> dict:
    return column.load_config().get("run") or {}


def _t(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def _overlaps(start: dt.datetime, end: dt.datetime, now: dt.datetime, hours: int) -> bool:
    return start <= now + dt.timedelta(hours=hours) and end >= now


def targets(now: dt.datetime, root: Path = ROOT, s: dict | None = None) -> list[dict]:
    """[{key, name, lat, lon, case, source, start}] for the places that matter in the next `hours`."""
    s = s or settings()
    hours = int(s.get("hours", 18))
    out: dict[str, dict] = {}
    try:
        reg = plans.read_registry(root)
    except (OSError, ValueError, KeyError):
        reg = {}
    for pid, p in sorted(reg.items()):
        place = p.get("place") or {}
        if p.get("status") != "active" or place.get("lat") is None or not p.get("start") or not p.get("end"):
            continue
        st, en = _t(p["start"]), _t(p["end"])
        if _overlaps(st, en, now, hours):
            key = column.scene_key(place["name"])
            out.setdefault(key, {"key": key, "name": place["name"], "lat": float(place["lat"]),
                                 "lon": float(place["lon"]), "case": pid, "source": "plan", "start": max(st, now),
                                 "tz": place.get("tz"), "window": [cards.utc_text(st), cards.utc_text(en)]})
    since = now - dt.timedelta(days=float(s.get("case_days", 3)))
    for q in sorted((root / "cases").glob("*/question.json")) if (root / "cases").is_dir() else []:
        if q.parent.name.startswith("chat-"):       # a chat question has no briefing to open from the 3D sky
            continue
        try:
            qq = json.loads(q.read_text())
            if _t(qq["asked_utc"]) < since:
                continue
        except (OSError, ValueError, KeyError):
            continue
        for ev in qq.get("events") or []:
            pl, w = ev.get("place") or {}, ev.get("window") or {}
            if pl.get("kind") != "point" or pl.get("lat") is None or not w.get("start_utc"):
                continue
            st, en = _t(w["start_utc"]), _t(w["end_utc"])
            if not _overlaps(st, en, now, hours):
                continue
            key = column.scene_key(pl["name"])
            have = out.get(key)
            if have is None:
                out[key] = {"key": key, "name": pl["name"], "lat": float(pl["lat"]), "lon": float(pl["lon"]),
                            "case": qq["case"], "source": "briefing", "start": max(st, now),
                            "tz": pl.get("tz"), "window": [cards.utc_text(st), cards.utc_text(en)]}
            elif have["source"] == "briefing" and qq["case"] > have["case"]:
                have["case"] = qq["case"]          # the newest briefing about the place gives the pins
            elif have["source"] == "plan":
                have.setdefault("briefing", qq["case"])
                if qq["case"] > have["briefing"]:
                    have["briefing"] = qq["case"]
    ordered = sorted(out.values(), key=lambda t: (t["source"] != "plan", t["start"], t["key"]))
    return ordered[: int(s.get("max_places", 2))]


def last_cycle(key: str, root: Path = ROOT) -> str | None:
    """The HRRR cycle of the newest bake of this place written by a run (from the run records)."""
    best = None
    d = root / RECORDS
    for f in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            r = json.loads(f.read_text())
        except ValueError:
            continue
        for b in r.get("baked") or []:
            if b.get("key") == key and (best is None or b["cycle_utc"] > best):
                best = b["cycle_utc"]
    return best


def previous_parts(key: str, root: Path = ROOT) -> list[str]:
    """Part ids of every earlier bake of this place that may still be on the page (written, not yet deleted)."""
    written, gone = [], set()
    d = root / RECORDS
    for f in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            r = json.loads(f.read_text())
        except ValueError:
            continue
        for b in r.get("baked") or []:
            if b.get("key") == key:
                written += b.get("parts", [])
        written += (r.get("maybe_parts") or {}).get(key, [])
        gone |= set(r.get("deleted") or [])
    return [p for p in dict.fromkeys(written) if p not in gone]


def _case_run(case: str, root: Path) -> str:
    runs = root / "cases" / case / "runs"
    names = sorted(p.name for p in runs.iterdir() if p.is_dir()) if runs.is_dir() else []
    return names[-1] if names else ""


def newest_cycle(now: dt.datetime, getter=None) -> str | None:
    """The newest long HRRR cycle the bake would use, as 'YYYY-MM-DDTHH:MMZ' (bb.look3d's own choice)."""
    from bb import look3d
    kw = {"getter": getter} if getter else {}
    c = look3d.newest_cycle(column.merged_config(), now, **kw)
    return None if c is None else c.strftime("%Y-%m-%dT%H:%MZ")


def bake(run: str, now: dt.datetime, root: Path = ROOT, out_root: Path | None = None, getter=None, baker=None,
         cycle_finder=None, log=print) -> dict:
    """Bake every due place. Returns {"docs", "batch", "deletes", "baked", "skipped", "errors", "record"}; docs are
    written first (one set each, from file), then the batch, then the deletes."""
    s = settings()
    out_root = out_root or (root / "out" / "column" / run)
    find = cycle_finder or (lambda t: newest_cycle(t, getter))
    res = {"docs": [], "batch": None, "deletes": None, "baked": [], "skipped": [], "errors": [], "record": None}
    tg = targets(now, root, s)
    if not tg:
        res["skipped"].append("no plan or briefing place in the next hours")
        return res
    try:
        cyc = find(now)
    except Exception as e:  # noqa: BLE001 - a fetch failure is noted, never the run's
        res["errors"].append(f"HRRR cycle: {type(e).__name__}: {str(e)[:120]}")
        return res
    from bb import designer
    batch_cards, deletes = [], designer.old_parts(now, root)
    for t in tg:
        if len(res["baked"]) >= int(s.get("per_run", 1)):
            res["skipped"].append(f"{t['name']}: next hour (one bake per run keeps the watchdog short)")
            continue
        if cyc and last_cycle(t["key"], root) == cyc:
            res["skipped"].append(f"{t['name']}: HRRR {cyc} already on the page")
            try:
                rc = recheck(t["key"], now, root, getter)
            except Exception as e:  # noqa: BLE001 - a re-check failing never stops the run
                res["errors"].append(f"{t['name']} re-check: {type(e).__name__}: {str(e)[:120]}")
                rc = None
            if rc:
                rc["card"]["writer"] = run      # the card of an earlier run, sent again by this one
                batch_cards.append(rc["card"])
                res.setdefault("rechecked", []).append({k: v for k, v in rc.items() if k != "scene"})
            continue
        try:
            sc = (baker or _bake_one)(t, now, root, out_root / t["key"], getter, log)
        except Exception as e:  # noqa: BLE001 - one place failing never stops the others
            res["errors"].append(f"{t['name']}: {type(e).__name__}: {str(e)[:160]}")
            continue
        idx, wide = sc["index"], sc.get("wider_index")
        res["docs"] += column.db_docs(out_root / t["key"])
        if wide:
            res["docs"] += column.db_docs(out_root / (t["key"] + "-wide"))
        batch_cards.append(column.card(idx, sc["scene"], now, run, t["case"], wider=wide, window=t.get("window")))
        new_ids = [p["id"] for p in idx["parts"]] + ([p["id"] for p in wide["parts"]] if wide else [])
        old = [p for p in previous_parts(t["key"], root) if p not in new_ids]
        deletes += old
        res["baked"].append({"key": t["key"], "name": t["name"], "case": t["case"], "source": t["source"],
                             "cycle_utc": sc["scene"]["cycle_utc"], "parts": new_ids,
                             "bytes": idx["bytes"] + (wide["bytes"] if wide else 0),
                             "checks": (sc["scene"].get("checks_summary") or {}).get("line", ""),
                             "check_input": _check_input(sc["scene"]), "check_results": sc["scene"].get("checks") or [],
                             "card": batch_cards[-1]})
    if batch_cards:
        bp = out_root / "cards.json"
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_text(json.dumps({"writer": run, "writes": [
            {"op": "set", "collection": "cards", "doc_id": cards.doc_id(c["card_id"]), "data": c} for c in batch_cards]},
            indent=1))
        res["batch"] = str(bp)
    if deletes:                              # no versions: a part written twice is at 2, so the run reads them first
        dp = out_root / "deletes.json"
        dp.write_text(json.dumps({"writer": run, "writes": [
            {"op": "delete", "collection": "scenes", "doc_id": d} for d in deletes]}, indent=1))
        res["deletes"] = str(dp)
        res["delete_ids"] = deletes
    return res


def _check_input(scene: dict) -> dict:
    return {"cycle_utc": scene["cycle_utc"], "spot": scene["spot"], "flip": {"station": (scene.get("flip") or {}).get("station")},
            "frames": [{"valid_utc": f["valid_utc"]} for f in scene["frames"]]}


def latest_checked(key: str, root: Path = ROOT) -> dict | None:
    """The newest bake or re-check of this place in the run records: {cycle_utc, check_input, check_results, card}."""
    best = None
    d = root / RECORDS
    for f in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            r = json.loads(f.read_text())
        except ValueError:
            continue
        for b in (r.get("baked") or []) + (r.get("rechecked") or []):
            if b.get("key") == key and b.get("card") and b.get("check_input") and \
                    (best is None or (b["cycle_utc"], r.get("at_utc", "")) >= (best["cycle_utc"], best["_at"])):
                best = {**b, "_at": r.get("at_utc", "")}
    return best


def recheck(key: str, now: dt.datetime, root: Path = ROOT, getter=None) -> dict | None:
    """Hourly, without a rebake: run the cloud-base and balloon checks again for hours that have passed since the
    last check, or that had no data then (an IEM throttle earlier is retried here), and re-issue the card with the
    new summary. None when nothing changed. Echo-top results are kept as they were (MRMS is builder-only)."""
    from bb import columncheck
    last = latest_checked(key, root)
    if not last:
        return None
    sc = last["check_input"]
    old = last.get("check_results") or []
    done = {(c["check"], c["valid_utc"]) for c in old if c["status"] != "no data" and c["valid_utc"]}
    lag = dt.timedelta(hours=1)                    # a METAR and a balloon need about an hour to reach IEM
    past = [f for f in sc["frames"] if columncheck._t(f["valid_utc"]) <= now - lag]
    ceil = [f for f in past if ("ceilometer", f["valid_utc"]) not in done]
    ball = [f for f in past if columncheck._t(f["valid_utc"]).hour in (0, 12) and ("balloon", f["valid_utc"]) not in done]
    cfg = column.load_config()
    kw = {"getter": getter} if getter else {}
    # what the observer sees is wanted for the hour now, so it doesn't wait for the lag
    had = (last["card"]["payload"].get("checks_summary") or {}).get("seen_high") or []
    seen = columncheck.seen_high(sc, now, cfg, **kw)
    seen = had if seen is None else seen
    if not ceil and not ball and seen == had:
        return None
    new = (columncheck.ceilometer({**sc, "frames": ceil}, now - lag, cfg, **kw) if ceil else []) + \
          (columncheck.balloon({**sc, "frames": ball}, now - lag, cfg, **kw) if ball else [])
    fresh = {(c["check"], c["valid_utc"]): c for c in new if c["valid_utc"] and c["status"] != "no data"}
    if not fresh and seen == had:
        return None
    merged = [fresh.pop((c["check"], c["valid_utc"]), c) for c in old if c["valid_utc"]] + list(fresh.values())
    merged.sort(key=lambda c: (c["check"], c["valid_utc"]))
    summ = columncheck.summary(merged, columncheck.place_tz(sc)) | {"seen_high": seen}
    card = json.loads(json.dumps(last["card"]))
    card["issued_utc"] = cards.utc_text(now)
    # the same rule as column.card: checks run on past the scene's last hour, so the old time can be behind us
    card["stale_after_utc"] = max(card["stale_after_utc"], cards.utc_text(now + dt.timedelta(hours=1)))
    card["payload"]["checks_summary"] = summ
    return {"key": key, "cycle_utc": last["cycle_utc"], "check_input": sc, "check_results": merged, "card": card,
            "checks": summ["line"], "rechecked_hours": sorted({c["valid_utc"] for c in new})}


def _bake_one(t: dict, now: dt.datetime, root: Path, out: Path, getter, log) -> dict:
    from bb import columncheck, columnmodels
    both = column.bake_both(t["name"], t["lat"], t["lon"], now, getter=getter, log=log, tz=t.get("tz"))
    sc = both["local"]
    cfg = column.load_config()
    pb = int(cfg["part_bytes"])
    column.write_parts(sc, out, pb, key=t["key"])
    case = t.get("briefing") or (t["case"] if t["source"] == "briefing" else "")
    kw = {"getter": getter} if getter else {}
    columnmodels.add(out, now, case, _case_run(case, root) if case else "", root=root, **kw)
    sc = json.loads((out / "scene.json").read_text())
    columncheck.run(sc, now, **kw)
    idx = column.write_parts(sc, out, pb, key=t["key"])
    wide = None
    if both["wider"]:
        wide = column.write_parts(both["wider"], out.parent / (t["key"] + "-wide"), pb, key=t["key"] + "-wide")
        cap = int((cfg.get("wider") or {}).get("max_bytes") or 0)
        if cap and wide["bytes"] > cap:
            log(f"wider area {wide['bytes']} bytes > {cap}: left out")
            wide = None
            sc["wider_note"] = "The wider area is left out this time: in this much rain or snow it is too big to send."
    return {"scene": sc, "index": idx, "wider_index": wide}


def record(run: str, now: dt.datetime, res: dict, wrote: dict, root: Path = ROOT) -> Path:
    """ops/runs/column/<run>.json: what was baked, written and deleted (the next run reads it)."""
    rec = {"run": run, "at_utc": cards.utc_text(now),
           "baked": [b for b in res.get("baked", []) if wrote.get("parts") == "written"],
           "not_written": [b["key"] for b in res.get("baked", []) if wrote.get("parts") != "written"],
           # a failed write may still have left some of these on the page: the place's next bake clears them
           "maybe_parts": {b["key"]: b.get("parts", []) for b in res.get("baked", []) if wrote.get("parts") != "written"},
           "deleted": res.get("delete_ids", []) if wrote.get("deletes") == "written" else [],
           "land": res.get("land", []) if wrote.get("parts") == "written" else [],      # bb.land: the ground under a place, written once
           "rechecked": res.get("rechecked", []) if wrote.get("cards") == "written" else [],
           "skipped": res.get("skipped", []), "errors": res.get("errors", []), "wrote": wrote}
    p = root / RECORDS / f"{run}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, indent=1) + "\n")
    return p


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.columnrun")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--now")
    b = sub.add_parser("bake")
    b.add_argument("--run", required=True)
    b.add_argument("--now")
    a = ap.parse_args(argv)
    now = cards.parse_utc(a.now, "--now") if a.now else dt.datetime.now(UTC)
    if a.cmd == "plan":
        for t in targets(now):
            print(json.dumps({**t, "start": cards.utc_text(t["start"]), "on_page": last_cycle(t["key"])}))
        return 0
    res = bake(a.run, now, log=lambda *x: print(*x, file=sys.stderr))
    print(json.dumps(res, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
