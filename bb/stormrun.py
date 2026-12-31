"""    python -m bb.stormrun bake --run RUN [--now T]      prints {"docs", "batch", "deletes", ...}: what bb.watchdog writes, in that order"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import cards, column, config, natens, net, stormfields, stormmap, stormtable, stormtrack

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


def stays(now: datetime, root: Path, where=None) -> list[tuple[datetime, dict]]:
    """"""
    out: list[tuple[datetime, dict]] = []
    for h in range(0, int(stormtrack.cfg()["live"]["early_h"]) + 1, 3):
        t = now + timedelta(hours=h)
        p = (where or place)(t, root)
        if p and not (out and _same(p, out[-1][1])):
            out.append((t, p))
    return out


def _same(a: dict, b: dict) -> bool:
    return stormtrack.km(a["lat"], a["lon"], b["lat"], b["lon"]) <= settings()["same_place_km"]


def covered(q: dict, p: dict) -> bool:
    """Can storms near `q` be told from fields read around `p`?"""
    c = stormtrack.cfg()
    n, s, w, e = stormtrack.box(p["lat"], p["lon"], c)
    r = c["camps"]["reach_km"] / stormtrack.KM
    x = r / max(0.2, math.cos(math.radians(q["lat"])))
    return s + r <= q["lat"] <= n - r and w + x <= q["lon"] <= e - x


def along(got: dict, now: datetime, there: list[tuple[datetime, dict]]) -> list[dict]:
    """"""
    c, seen, out = stormtrack.cfg(), {}, []

    def near_(q):
        k = (q["lat"], q["lon"])
        if k not in seen:
            seen[k] = stormtable.ahead(got | {"lat": k[0], "lon": k[1]}, now)
        return seen[k]
    for _, p in there:
        for s in near_(p):
            q = next((q for t, q in reversed(there) if t <= s["pass"]), there[0][1])
            off = lambda x: abs((x["pass"] - s["pass"]).total_seconds()) / 3600                       # noqa: B023, E731
            mine = min(near_(q), key=off, default=None)
            if mine and off(mine) <= c["camps"]["same_h"] and not any(x["at"] is q and x["pass"] == mine["pass"] for x in out):
                out.append(mine | {"at": q})
    kept: list[dict] = []
    for s in sorted(out, key=lambda s: s["pass"]):
        if not any(abs((x["pass"] - s["pass"]).total_seconds()) < 3600 * c["live"]["apart_h"] for x in kept):
            kept.append(s)
    return kept[: int(c["live"]["most"])]


# ----- what earlier runs did --------------------------------------------------------------------------------------
def records(root: Path, first: str = "") -> list[dict]:
    """Every run's record, oldest first; only those from the run named `first` on, when given."""
    out = []
    for f in sorted(f for f in (root / RECORDS).glob("*.json.gz") if f.name >= first):
        try:
            out.append(json.loads(gzip.decompress(f.read_bytes())))
        except (OSError, ValueError, EOFError):
            continue
    return out


def last_for(p: dict, recs: list[dict], km: float) -> dict | None:
    return next((r for r in reversed(recs) if r.get("place") and stormtrack.km(r["place"]["lat"], r["place"]["lon"], p["lat"], p["lon"]) <= km), None)


def spot(p: dict, recs: list[dict]) -> tuple[dict, str]:
    """(the place, its map's id): a point a little way off one that has a map keeps that point and its map."""
    for r in reversed(recs):
        for q, key in [(r.get("place"), r.get("key")), *((t.get("at"), t.get("map")) for t in tables(r))]:
            if q and key and _same(q, p):
                return {**p, "lat": q["lat"], "lon": q["lon"]}, key
    return p, stormmap.doc_id(p["lat"], p["lon"])


def leftover(recs: list[dict]) -> list[str]:
    """Parts that may still be in the app, from every place and run (a failed write may have left some)."""
    written, gone = [], set()
    for r in recs:
        written += r.get("parts") or []
        gone |= set(r.get("deleted") or [])
    return [p for p in dict.fromkeys(written) if p not in gone]


# ----- the tracks, each centre's run read once ----------------------------------------------------------------------
def near(tracks: dict, places: list[dict], km: float) -> dict:
    """Only the storms that ever come within reach of one of these places"""
    return {m: [t for t in ts if any(stormtrack.km(p["lat"], p["lon"], q[1], q[2]) <= km for q in t for p in places)] for m, ts in tracks.items()}


def covers(k: dict, first_h: float, last_h: float, spare_h: float) -> bool:
    return k["hours"][0] <= first_h + spare_h and k["hours"][1] >= min(last_h, k["reach"]) - spare_h


def reuse(puller, old: dict | None, seen: dict, late: list, s: dict, began: float, keep=lambda: None):
    """`stormtrack.pull`, but a centre's run kept in the last record is taken from there when it covers the hours asked for.
    Everything read or reused is noted in `seen`, for this run's own record, and `keep` is called after each read.
    A centre that couldn't be read whole in the time left waits for the next hour (`late`). Until its new run is read, the one
    before it stays in the table."""
    every = int(stormtrack.cfg()["steps"]["every_h"])
    reach = int(stormtrack.cfg()["steps"]["reach_h"])

    def pull(lat, lon, now, first_h=0, last_h=999, get=None, fams=(), inits=None, log=lambda *_: None):
        out = {"lat": lat, "lon": lon, "families": {}, "gaps": []}
        for fam in fams:
            k = ((old or {}).get("families") or {}).get(fam)
            run = (inits or {}).get(fam)
            as_read = lambda: k | {"members": {m: [[tuple(q) for q in t] for t in ts] for m, ts in k["members"].items()}}    # noqa: B023, E731
            if k and run and k["init_utc"] == cards.utc_text(run) and covers(k, first_h, last_h, s["spare_h"]):
                seen[fam] = out["families"][fam] = as_read()
                continue
            need = (min(last_h, reach) - first_h) / every * stormtrack.cfg()["sources"][fam]["step_s"]
            if time.monotonic() - began + need > s["read_s"]:
                out["gaps"].append(f"{fam}: left for the next hour")
                late.append(fam)
            else:
                got = puller(lat, lon, now, first_h=first_h, last_h=last_h, get=get, fams=(fam,), inits=inits, log=log)
                if time.monotonic() - began > s["files_s"]:      # its last requests were refused for lack of time: tracks with holes in them
                    out["gaps"].append(f"{fam}: left for the next hour")
                    late.append(fam)
                    got = {"gaps": [], "families": {}}
                out["gaps"] += got["gaps"]
                for f, v in got["families"].items():
                    seen[f] = out["families"][f] = v | {"hours": [first_h, last_h], "reach": reach}
                keep()
            if fam not in out["families"] and k and run:
                gone_by = (run - cards.parse_utc(k["init_utc"], "init")).total_seconds() / 3600
                if covers(k, first_h + gone_by, last_h + gone_by, s["spare_h"]):
                    seen[fam] = out["families"][fam] = as_read()
        return out
    return pull


# ----- one run ---------------------------------------------------------------------------------------------------------
def bake(run: str, now: datetime, root: Path | None = None, out: Path | None = None, get=None, puller=None, inits=None, where=None,
         fields=None, maps=None, weather=None, sea=None, models=None, log=lambda *_: None) -> dict:
    began = time.monotonic()
    root = root or config.ROOT
    out = out or folder(root, run)
    res: dict = {"docs": [], "batch": None, "deletes": None, "delete_ids": [], "result": "nothing due", "record": None}
    s, p = settings(), (where or place)(now, root)
    if p is None:
        return res | {"result": "in the air"}
    recs = records(root)
    old = last_for(p, recs, s["same_place_km"])
    p, key = spot(p, recs)
    there = stays(now, root, where)
    unseen = sorted({q["name"] for _, q in there if not covered(q, p)})
    maps_of = {}
    for i, (t, q) in enumerate(there):
        q, k = (p, key) if _same(q, p) else spot(q, recs)
        q = next((x for _, x in there[:i] if _same(x, q)), q)
        maps_of[(q["lat"], q["lon"])] = k
        there[i] = (t, q)
    places = list({(q["lat"], q["lon"]): q for q in [p, *(q for _, q in there)] if covered(q, p)}.values())
    had = old and (old.get("spots") or [old["place"]])
    if old and any(stormtrack.km(q["lat"], q["lon"], x["lat"], x["lon"]) > s["keep_km"] - stormtrack.cfg()["camps"]["reach_km"] for q in places for x in [min(
            had, key=lambda x: stormtrack.km(q["lat"], q["lon"], x["lat"], x["lon"]))]):                                    # noqa: B023
        old = old | {"families": {}}
    moved = bool(old) and any(not any(_same(q, x) for x in had) for q in places)
    inits = inits if inits is not None else stormtable.newest_runs(get)
    if old:                                       # a centre that didn't say is taken to have nothing new
        inits = {f: cards.parse_utc(t, "asked") for f, t in old["asked"].items()} | inits
    if not inits:
        return res | {"result": "failed: no centre's newest run is known"}
    text = {f: cards.utc_text(t) for f, t in inits.items()}
    old_rules = bool(old and (old.get("made", 1) != s["made"] or (old.get("table") and "entries" not in old)))
    if old and not old.get("again") and not old_rules and not moved and old["asked"] == text and not any(_over(t, now) for t in tables(old)):
        return res
    log("reading", text)
    seen: dict = {}
    late: list = []
    fams = lambda: {f: {**v, "members": near(v["members"], places, s["keep_km"])} for f, v in seen.items()}      # noqa: E731
    rec = {"run": run, "made": s["made"], "at_utc": cards.utc_text(now), "place": p, "key": key, "spots": places, "asked": text, "families": {}, "table": None, "more": [], "entries": [], "parts": [], "deleted": [], "maps": []}
    out.mkdir(parents=True, exist_ok=True)
    keep = lambda: (out / READ).write_text(json.dumps(rec | {"families": fams()}, separators=(",", ":")))                   # noqa: E731
    find = lambda got, t: along(got, t, there)                                                                              # noqa: E731
    spent = lambda: time.monotonic() - began                                                                                     # noqa: E731

    def in_time(u, rng=None):                     # one slow file must not cost the run what it has already made
        if spent() > s["files_s"]:
            raise TimeoutError("no time left")
        return (get or natens._fetch)(u, rng)
    files = stormfields.remember(in_time)
    pulled = stormtable.pull(p["lat"], p["lon"], now, files, reuse(puller or stormtrack.pull, old, seen, late, s, began, keep), log, inits, find)
    storms = [x for x in find(pulled, now) if covered(x["at"], p)] if pulled else []
    rec["families"] = fams()
    if not storms:
        if not (old and tables(old)):              # nothing is showing, so there is nothing to take down
            return res | {"result": "no storm in reach", "record": rec}
        card = none_card(key, p, now, run)
        res["result"] = "the storm has gone"
    else:
        have = {m for r in recs for m in r.get("maps") or []}

        def put(doc: dict, name: str, tag: str) -> dict:
            """Cut a document into parts for `scenes`; gives back the index that names them."""
            texts, index = column.parts(json.dumps(doc, separators=(",", ":")), int(column.load_config()["part_bytes"]))
            for i, (t, q) in enumerate(zip(texts, index["parts"])):
                q["id"] = f"{key}~{now:%Y%m%d%H%M}~{tag}{i}"
                (out / f"{name}_{i}.json").write_text(json.dumps({"key": key, "n": i, "text": t}))
                res["docs"].append({"doc_id": q["id"], "file": str(out / f"{name}_{i}.json")})
            return {"bytes": index["bytes"], "sha256": index["sha256"], "parts": index["parts"]}
        made: list = []
        left = lambda fam=None: spent() + stormtrack.cfg()["sources"].get(fam, {}).get("draw_s", 0) < s["models_s"]              # noqa: E731

        read = models or (stormfields.models if fields is None else lambda *_: None)                                             # noqa: E731

        def own_weather(j: int, table: dict, left, have: dict | None = None) -> dict | None:
            """Each centre's own pictures of a storm, for the page's switch: `have` with what was still missing."""
            try:
                more = read(table, files, left, *([have] if have else []))
                return more and more | {"gaps": [*(have or {}).get("gaps", []), *more.get("gaps", [])]}
            except (net.Throttled, OSError, KeyError, ValueError) as x:
                gaps.append(f"storm {j + 1}, each centre's own weather: {type(x).__name__}: {x}"[:160])
                late.append(f"storm {j + 1}, each centre's own weather")
                return (have or {"by": {}}) | {"short": True, "missing": (have or {}).get("missing", 1)}
        quick = lambda fam=None: left(fam) and stormtrack.cfg()["sources"].get(fam, {}).get("draw_s", 0) <= s["quick_s"]           # noqa: E731
        own: dict = {}
        gaps, stale = list(pulled["gaps"]) + [f"{n}: too far off to look for storms there yet" for n in unseen], []
        shown: dict[int, tuple[dict, dict]] = {}          # storm: (what the record keeps, what the card says)

        def hold(j: int, was: tuple[dict, dict]) -> None:
            shown[j] = was
            late.append(f"storm {j + 1}")
        for j, storm in enumerate(storms):
            was, at = _was(storm, old), storm["at"]
            mk = maps_of[(at["lat"], at["lon"])]
            try:
                if (j or was) and spent() > s["draw_s"]:
                    raise TimeoutError("no time left")
                table = stormtable.finish(pulled | {"lat": at["lat"], "lon": at["lon"]}, now, at["tz"], get, weather, sea, was and was[0], storm) | {"at": at, "map": mk}
                doc = {k: v for k, v in table.items() if k != "at"} | {"place": at["name"], "fields": fields(table) if fields else stormfields.bake(table, files)}
            except (net.Throttled, OSError, KeyError, ValueError) as x:       # a storm that can't be made now keeps the table it had, until next hour
                if not (j or was):
                    raise
                gaps.append(f"storm {j + 1}: {type(x).__name__}: {x}"[:160])
                hold(j, was) if was else late.append(f"storm {j + 1}")
                continue
            made.append((j, table, doc, was))
            own[j] = own_weather(j, table, quick)
        # last, the rest of what each centre says by itself
        for j, table, doc, was in made:
            more = own_weather(j, table, left, own[j]) if own[j] is None or own[j].get("missing") or own[j].get("short") else own[j]
            said = [*doc["gaps"], *doc["fields"].pop("gaps", []), *(more.pop("gaps", []) if more else [])]
            lacks = doc["fields"].pop("missing", 0) + (more.pop("missing", int(more.get("short", False))) if more else 0)
            if lacks:
                gaps.append(f"storm {j + 1}: {lacks} picture{'s' * (lacks > 1)} not drawn")
                late.append(f"storm {j + 1}'s pictures")
                if was and _whole(was[0], lacks) and not _over(was[0], now) and (now - cards.parse_utc(was[0]["made_utc"], "made")).total_seconds() < 3600 * s["hold_h"]:
                    hold(j, was)
                    continue
                if not was and len(storms) > 1 and any(k in shown for k in range(len(storms))) and (storm_h := (cards.parse_utc(table["storm"]["pass_utc"], "pass") - now).total_seconds() / 3600) > s["new_wait_h"]:
                    gaps.append(f"storm {j + 1}: first shown when it is whole, {storm_h:.0f} h before it passes")
                    continue
            stale += table.get("stale") or []
            doc["gaps"] = said
            gaps += [g for g in said if g not in gaps]
            mk, at = table["map"], table["at"]
            if mk not in have | set(rec["maps"]):
                (out / f"{mk}.json").write_text(json.dumps((maps or stormmap.bake)(at["lat"], at["lon"]), separators=(",", ":")))
                res["docs"].append({"doc_id": mk, "file": str(out / f"{mk}.json")})
                rec["maps"].append(mk)
            e = entry(table, put(doc, f"part_{j}", f"s{j + 1}-" if j else ""), None if at is p or _same(at, p) else at)
            if more:
                more.pop("short", None)
                if any(x for row in more["by"].values() for x in row):
                    e["model_index"] = put(more, f"model_{j}", f"m{j + 1}-")
            shown[j] = (_brief(table) | {"made_utc": cards.utc_text(now), "missing": lacks}, e)
        briefs = [shown[j][0] for j in sorted(shown)]
        rec["entries"] = [shown[j][1] for j in sorted(shown)]
        for e in rec["entries"]:
            rec["parts"] += [q for q in _ids(e) if q not in rec["parts"]]
        rec["table"], rec["more"], rec["gaps"] = briefs[0], briefs[1:], gaps
        # a centre that didn't arrive is asked for once more next hour; one that only ran out of time, every hour until it has;
        # and so is a storm some of whose weather was still an older run's
        short = any((pulled["families"].get(f) or {}).get("init_utc") != t for f, t in text.items())
        short = short or any(": no map (" in g and "its run ends" not in g for g in gaps)          # nor is a way left without its picture until the next run
        rec["again"] = bool(late or stale) or (short and not (old and old["asked"] == text and old.get("again")))
        card = storm_card(key, p, rec["entries"], now, run)
        res["result"] = "; ".join(f"{len(t['ways'])} way{'s' * (len(t['ways']) > 1)}, storm {t['storm']['pass_utc'][:13]}Z" for t in briefs)
    (out / "cards.json").write_text(json.dumps({"writer": run, "writes": [{"op": "set", "collection": "cards", "doc_id": cards.doc_id(card["card_id"]), "data": card}]}, indent=1))
    res["batch"] = str(out / "cards.json")
    res["delete_ids"] = [q for q in leftover(recs) if q not in rec["parts"]]
    if res["delete_ids"]:
        (out / "deletes.json").write_text(json.dumps({"writer": run, "writes": [{"op": "delete", "collection": "scenes", "doc_id": d} for d in res["delete_ids"]]}, indent=1))
        res["deletes"] = str(out / "deletes.json")
    return res | {"record": rec}


def _whole(brief: dict, lacks: int) -> bool:
    """"""
    return "made_utc" in brief and brief.get("missing", lacks) < lacks


def _ids(e: dict) -> list[str]:
    """Every part a storm's entry on the card names."""
    return [q["id"] for k in ("index", "model_index") for q in (e.get(k) or {}).get("parts", [])]


READ = "read.json"


def folder(root: Path, run: str) -> Path:
    return root / "out" / "column" / run / "storm"


def tables(rec: dict) -> list[dict]:
    """What a record kept of every storm it showed, the next one first."""
    return [t for t in [rec.get("table"), *(rec.get("more") or [])] if t]


def place_of(t: dict, rec: dict) -> dict:
    """The place a kept table was worked out for"""
    return t.get("at") or rec["place"]


def _was(storm: dict, old: dict | None) -> tuple[dict, dict] | None:
    """(what the last record kept of this storm, what the card said of it), or None when it wasn't shown."""
    if not old:
        return None
    off = lambda t: abs((cards.parse_utc(t["storm"]["pass_utc"], "pass") - storm["pass"]).total_seconds()) / 3600             # noqa: E731
    got = [q for q in zip(tables(old), old.get("entries") or [])
           if off(q[0]) <= stormtrack.cfg()["camps"]["same_h"] and _same(place_of(q[0], old), storm.get("at") or old["place"])]
    return min(got, key=lambda q: off(q[0])) if got else None


def salvage(run: str, now: datetime, root: Path | None = None) -> bool:
    """A run cut off while reading keeps the tracks it had read, so the next hour goes on from there. True when there were some."""
    root = root or config.ROOT
    f = folder(root, run) / READ
    if not f.exists():
        return False
    rec = json.loads(f.read_text())
    old = last_for(rec["place"], records(root), settings()["same_place_km"]) or {}
    of = lambda r: r.get("spots") or [r["place"]]                                                # noqa: E731
    same = bool(old) and all(any(_same(q, x) for x in of(old)) for q in of(rec))          # else what the old one kept leaves out storms by a new place
    rec |= {"made": old.get("made", 1)} if old else {}          # the page still has the tables made then
    rec |= {"families": ((old.get("families") or {}) if same else {}) | rec["families"], "again": True, "cut_off": True} | {k: old[k] for k in ("table", "more", "entries") if k in old}
    _write(rec, root)
    return True


def _over(t: dict, now: datetime) -> bool:
    return now >= cards.parse_utc(t["hide_after_utc"], "hide_after_utc")


def _brief(table: dict | None) -> dict | None:
    """What the record keeps of a table: enough to score its odds later."""
    if table is None:
        return None
    return {"at": table["at"], "map": table["map"], "storm": table["storm"], "early": bool(table.get("early")), "start_utc": table["start_utc"], "window_utc": table["window_utc"], "hide_after_utc": hide(table), "groups": table["groups"], "far": table["far"], "matters": table["matters"], "model_runs": table["model_runs"],
            "ways": [{**q, "by": {f: {"runs": x["runs"]} for f, x in q["by"].items()}} if "by" in q else q for q in table["ways"]],
            "members": [[r["way"], r["centre"], r["member"]] for r in table["runs"]]}


def hide(table: dict) -> str:
    """The page stops showing a storm when every way it could go is over."""
    return table["window_utc"][1]


def entry(table: dict, index: dict, at: dict | None = None) -> dict:
    """What the card says of one storm"""
    keep = ("pct", "runs", "name", "short", "means", "away", "pass_utc")
    return {"storm": table["storm"], "early": bool(table.get("early")), "matters": table["matters"], "ways": [{k: w[k] for k in keep if k in w} for w in table["ways"]],
            "hide_after_utc": hide(table), "models": table["model_runs"], "index": index} \
        | ({"at": {"place": at["name"], "lat": at["lat"], "lon": at["lon"], "tz": at["tz"], "map": table["map"]}} if at else {})


def storm_card(key: str, p: dict, entries: list[dict], now: datetime, run: str) -> dict:
    """The next storm at the top level, as when there was only one, and those after it under `more`."""
    first, *more = [{k: v for k, v in e.items() if k != "models"} for e in entries]
    return cards.validate_card({
        "card_id": f"now/storm/{key[6:]}", "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(hours=float(settings()["stale_h"]))), "desk_version": cards.desk_version(), "writer": run,
        "model_runs": entries[0]["models"],
        "payload": {"key": key[6:], "place": p["name"], "lat": p["lat"], "lon": p["lon"], "tz": p["tz"], "map": key, **first, "more": more}})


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
    return _write(r, root)


def _write(r: dict, root: Path | None) -> Path:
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
