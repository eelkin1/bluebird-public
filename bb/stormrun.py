"""    python -m bb.stormrun bake --run RUN [--now T]      prints {"docs", "batch", "deletes", ...}: what bb.watchdog writes, in that order

- A centre's run is read once: its storm tracks near the place are kept in the run's record, so most hours read nothing at all.
- Documents (collection `scenes`): the place's map, once ever (bb/stormmap.py), and the table with each way's drawn fields, cut into parts
  `<key>~<stamp>~<n>`. Then the card `now/storm/<key>` with the index; then the parts of the table before it are deleted.
- No storm in reach: a card that says so replaces one that showed a storm, and nothing else is written.
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import cards, column, config, stormcamps, stormfields, stormmap, stormtable, stormtrack

UTC = timezone.utc
RECORDS = Path("ops/runs/storm")


def settings() -> dict:
    return stormtrack.cfg()["run"]


def place(now: datetime, root: Path) -> dict | None:
    """"""
    from bb import whereabouts
    h = whereabouts.here(now, root=root)
    if h["source"] == "flight" or h.get("lat") is None:
        return None
    return {"name": h["place"], "lat": h["lat"], "lon": h["lon"], "tz": h["tz"]}


# ----- what earlier runs did --------------------------------------------------------------------------------------
def records(root: Path) -> list[dict]:
    out = []
    for f in sorted((root / RECORDS).glob("*.json.gz")):
        try:
            out.append(json.loads(gzip.decompress(f.read_bytes())))
        except (OSError, ValueError, EOFError):
            continue
    return out


def last_for(p: dict, recs: list[dict], km: float) -> dict | None:
    return next((r for r in reversed(recs) if r.get("place") and stormtrack.km(r["place"]["lat"], r["place"]["lon"], p["lat"], p["lon"]) <= km), None)


def leftover(recs: list[dict]) -> list[str]:
    """Parts that may still be in the app, from every place and run (a failed write may have left some)."""
    written, gone = [], set()
    for r in recs:
        written += r.get("parts") or []
        gone |= set(r.get("deleted") or [])
    return [p for p in dict.fromkeys(written) if p not in gone]


# ----- the tracks, each centre's run read once ----------------------------------------------------------------------
def near(tracks: dict, lat: float, lon: float, km: float) -> dict:
    """Only the storms that ever come within reach: no other can matter to this place."""
    return {m: [t for t in ts if any(stormtrack.km(lat, lon, q[1], q[2]) <= km for q in t)] for m, ts in tracks.items()}


def reuse(puller, old: dict | None, spare_h: float, seen: dict, pull_s: float = 1e9):
    """`stormtrack.pull`, but a centre's run kept in the last record is taken from there when it covers the hours asked for.
    Everything read or reused is noted in `seen`, for this run's own record. No new centre is begun after `pull_s` seconds: it
    waits for the next hour, and the table shows the ones in hand."""
    began = time.monotonic()

    def pull(lat, lon, now, first_h=0, last_h=999, get=None, fams=(), inits=None, log=lambda *_: None):
        out = {"lat": lat, "lon": lon, "families": {}, "gaps": []}
        for fam in fams:
            k = ((old or {}).get("families") or {}).get(fam)
            if k and inits and fam in inits and k["init_utc"] == cards.utc_text(inits[fam]) and k["hours"][0] <= first_h + spare_h and k["hours"][1] >= min(last_h, k["reach"]) - spare_h:
                out["families"][fam] = k | {"members": {m: [[tuple(q) for q in t] for t in ts] for m, ts in k["members"].items()}}
                seen[fam] = out["families"][fam]
                continue
            if time.monotonic() - began > pull_s:
                out["gaps"].append(f"{fam}: left for the next hour")
                continue
            got = puller(lat, lon, now, first_h=first_h, last_h=last_h, get=get, fams=(fam,), inits=inits, log=log)
            out["gaps"] += got["gaps"]
            for f, v in got["families"].items():
                seen[f] = out["families"][f] = v | {"hours": [first_h, last_h], "reach": int(stormtrack.cfg()["steps"]["reach_h"])}
        return out
    return pull


# ----- one run ---------------------------------------------------------------------------------------------------------
def bake(run: str, now: datetime, root: Path | None = None, out: Path | None = None, get=None, puller=None, inits=None, where=None,
         fields=None, maps=None, weather=None, sea=None, log=lambda *_: None) -> dict:
    root = root or config.ROOT
    out = out or root / "out" / "column" / run / "storm"
    res: dict = {"docs": [], "batch": None, "deletes": None, "delete_ids": [], "result": "nothing due", "record": None}
    s, p = settings(), (where or place)(now, root)
    if p is None:
        return res | {"result": "in the air"}
    recs = records(root)
    old = last_for(p, recs, s["same_place_km"])
    key = stormmap.doc_id(p["lat"], p["lon"])
    if old:                                       # the same place under a point a little way off keeps its map and its card
        p, key = {**p, "lat": old["place"]["lat"], "lon": old["place"]["lon"]}, old["key"]
    inits = inits if inits is not None else stormtable.newest_runs(get)
    if old:                                       # a centre that didn't say is taken to have nothing new
        inits = {f: cards.parse_utc(t, "asked") for f, t in old["asked"].items()} | inits
    if not inits:
        return res | {"result": "failed: no centre's newest run is known"}
    text = {f: cards.utc_text(t) for f, t in inits.items()}
    if old and not old.get("again") and old["asked"] == text and not (old["table"] and _over(old["table"], now)):
        return res
    log("reading", text)
    seen: dict = {}
    pulled = stormtable.pull(p["lat"], p["lon"], now, get, reuse(puller or stormtrack.pull, old, s["spare_h"], seen, s["pull_s"]), log, inits)
    table = None if pulled is None else stormtable.finish(pulled, now, p["tz"], get, weather, sea, (old or {}).get("table"))
    fams = {f: {**v, "members": near(v["members"], p["lat"], p["lon"], s["keep_km"])} for f, v in seen.items()}
    rec = {"run": run, "at_utc": cards.utc_text(now), "place": p, "key": key, "asked": text, "families": fams, "table": _brief(table), "parts": [], "deleted": [], "maps": []}
    out.mkdir(parents=True, exist_ok=True)
    if table is None:
        if not (old and old.get("table")):         # nothing is showing, so there is nothing to take down
            return res | {"result": "no storm in reach", "record": rec}
        card = none_card(key, p, now, run)
        res["result"] = "the storm has gone"
    else:
        have = {m for r in recs for m in r.get("maps") or []}
        if key not in have:
            (out / f"{key}.json").write_text(json.dumps((maps or stormmap.bake)(p["lat"], p["lon"]), separators=(",", ":")))
            res["docs"].append({"doc_id": key, "file": str(out / f"{key}.json")})
            rec["maps"] = [key]
        doc = table | {"place": p["name"], "map": key, "fields": (fields or stormfields.bake)(table)}
        gaps = doc["gaps"] + doc["fields"].pop("gaps", [])
        doc["gaps"] = rec["gaps"] = gaps
        # a centre that didn't arrive is asked for once more next hour
        rec["again"] = len(pulled["families"]) < len(inits) and not (old and old["asked"] == text and old.get("again"))
        texts, index = column.parts(json.dumps(doc, separators=(",", ":")), int(column.load_config()["part_bytes"]))
        for i, (t, q) in enumerate(zip(texts, index["parts"])):
            q["id"] = f"{key}~{now:%Y%m%d%H%M}~{i}"
            (out / f"part_{i}.json").write_text(json.dumps({"key": key, "n": i, "text": t}))
            res["docs"].append({"doc_id": q["id"], "file": str(out / f"part_{i}.json")})
        rec["parts"] = [q["id"] for q in index["parts"]]
        card = storm_card(key, p, table, index, now, run)
        res["result"] = f"{len(table['ways'])} ways, storm {table['storm']['pass_utc'][:13]}Z"
    (out / "cards.json").write_text(json.dumps({"writer": run, "writes": [{"op": "set", "collection": "cards", "doc_id": cards.doc_id(card["card_id"]), "data": card}]}, indent=1))
    res["batch"] = str(out / "cards.json")
    res["delete_ids"] = [q for q in leftover(recs) if q not in rec["parts"]]
    if res["delete_ids"]:
        (out / "deletes.json").write_text(json.dumps({"writer": run, "writes": [{"op": "delete", "collection": "scenes", "doc_id": d} for d in res["delete_ids"]]}, indent=1))
        res["deletes"] = str(out / "deletes.json")
    return res | {"record": rec}


def _over(t: dict, now: datetime) -> bool:
    return now >= cards.parse_utc(t["hide_after_utc"], "hide_after_utc")


def _brief(table: dict | None) -> dict | None:
    """What the record keeps of a table: enough to score its odds later."""
    if table is None:
        return None
    return {"storm": table["storm"], "start_utc": table["start_utc"], "window_utc": table["window_utc"], "hide_after_utc": hide(table), "ways": table["ways"], "groups": table["groups"], "far": table["far"], "matters": table["matters"], "model_runs": table["model_runs"],
            "members": [[r["way"], r["centre"], r["member"]] for r in table["runs"]]}


def hide(table: dict) -> str:
    """The page stops showing a storm when every way it could go is over."""
    return table["window_utc"][1]


def storm_card(key: str, p: dict, table: dict, index: dict, now: datetime, run: str) -> dict:
    keep = ("pct", "runs", "name", "short", "means", "away", "pass_utc")
    return cards.validate_card({
        "card_id": f"now/storm/{key[6:]}", "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(hours=float(settings()["stale_h"]))), "desk_version": cards.desk_version(), "writer": run,
        "model_runs": table["model_runs"],
        "payload": {"key": key[6:], "place": p["name"], "lat": p["lat"], "lon": p["lon"], "tz": p["tz"], "storm": table["storm"], "map": key,
                    "matters": table["matters"], "ways": [{k: w[k] for k in keep if k in w} for w in table["ways"]], "hide_after_utc": hide(table),
                    "index": {"bytes": index["bytes"], "sha256": index["sha256"], "parts": index["parts"]}}})


def none_card(key: str, p: dict, now: datetime, run: str) -> dict:
    return cards.validate_card({
        "card_id": f"now/storm/{key[6:]}", "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(hours=float(settings()["stale_h"]))), "desk_version": cards.desk_version(), "writer": run, "model_runs": [],
        "payload": {"key": key[6:], "place": p["name"], "lat": p["lat"], "lon": p["lon"], "tz": p["tz"], "none": True}})


def record(res: dict, wrote: dict, root: Path | None = None) -> Path | None:
    """ops/runs/storm/<run>.json.gz: what was read, said and written; the next run reads it."""
    r = res.get("record")
    if not r:
        return None
    ok = wrote.get("parts", "written") == "written" and wrote.get("cards", "written") == "written"
    r = r | {"wrote": wrote, "deleted": res.get("delete_ids", []) if wrote.get("deletes") == "written" else []}
    if not ok:                             # the page still has the table before this one: make it again next hour, from the tracks kept here
        r |= {"again": True, "maps": r["maps"] if wrote.get("parts") == "written" else []}
    p = (root or config.ROOT) / RECORDS / f"{r['run']}.json.gz"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(gzip.compress(json.dumps(r, separators=(",", ":")).encode(), 9, mtime=0))
    return p


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.stormrun")
    ap.add_argument("cmd", choices=["bake"])
    ap.add_argument("--run", required=True)
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    now = cards.parse_utc(a.now, "--now") if a.now else datetime.now(UTC)
    print(json.dumps(bake(a.run, now, log=lambda *x: print(*x, file=sys.stderr, flush=True)), separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
