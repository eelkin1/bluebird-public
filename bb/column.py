"""V1 The Column: bake the sky above one spot, ground to about 40,000 ft, from HRRR (next-phase plan "First showpiece").

What it promises (Track A2's accuracy rules, `reports/studies/bluebird-direction.md`, tested in test_column.py):
1. Every shape names its field and run: `scene["provenance"]` maps each drawn thing to model, run and field(s).
2. Native grid and native time step: the block is HRRR's own 3 km cells (bb.look3d), the spot's profile is the
   values of its own grid cell on HRRR's own levels (no interpolation in space or time), one frame per forecast hour.
3. Vertical exaggeration is stated (`scene["vertical_exaggeration"]`, from config/column.yaml).
5. Precipitation type at the ground is HRRR's own categorical answer (CRAIN/CSNOW/CICEP/CFRZR). The profile's
   explanation (warm nose, cold layer, top-down type, Bourgouin) is `bb.sounding.diagnose` on that same profile,
   the numbers the forecasters already cite; when it disagrees with the model's own type, the scene says so.
Rule 4 (ceilometers, echo tops, balloons) is bb.columncheck (segment 4); rule 6 is the forecaster red team.

The volume around the spot (clouds, snow, rain, radar, wind, 0 °C sheet, snow on the ground) is bb.look3d's scene
format; each frame adds `column`: the spot's profile and its diagnosis.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np
import yaml

from bb import columnwhy, look3d, sounding

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "column.yaml"
T0 = 273.15
FORMAT = "bluebird-column-1"
GROUND_TYPES = (("cfrzr", "freezing rain"), ("cicep", "sleet"), ("csnow", "snow"), ("crain", "rain"))


def load_config(path: Path = CONFIG) -> dict:
    return yaml.safe_load(path.read_text())


def merged_config() -> dict:
    """config/look3d.yaml with the Column's box, hours and extra surface fields."""
    base = look3d.load_config()
    col = load_config()
    cfg = copy.deepcopy(base)
    cfg["box"] = {**base["box"], **col["box"]}
    cfg["hours"] = int(col["hours"])
    cfg["sfc"] = {**base["sfc"], "fields": {**base["sfc"]["fields"], **col["spot_sfc"]}}
    cfg["column"] = col
    return cfg


# ---- pure parts (tested offline) ------------------------------------------------------------------------------

def dewpoint(t_k: float, rh_pct: float) -> float:
    """Dew point (K) from temperature and relative humidity over water (HRRR's RH), Magnus (Alduchov-Eskridge)."""
    rh = min(max(rh_pct, 0.5), 100.0) / 100.0
    tc = t_k - T0
    g = math.log(rh) + 17.625 * tc / (243.04 + tc)
    return T0 + 243.04 * g / (17.625 - g)


def ground_type(flags: dict) -> str:
    """HRRR's own categorical type at the ground (rule 5): the first flag set, worst first; 'none' when none is."""
    hits = [name for key, name in GROUND_TYPES if flags.get(key, 0) >= 0.5]
    return " and ".join(hits) if hits else "none"


def spot_profile(sub: dict, levels: list[int], cy: int, cx: int, terrain_m: float, cfg: dict) -> list[dict]:
    """The spot's own grid cell, bottom up: the 2 m level at the ground, then every pressure level above the ground.
    Values are the cell's own (no interpolation); a level under the ground is dropped, as in the volume."""
    out = [{"z_m": round(terrain_m + 2.0, 1), "pres_pa": float(sub[("x", "psfc_pa")][cy, cx]),
            "t_k": float(sub[("x", "t2m_k")][cy, cx]), "td_k": float(sub[("x", "td2m_k")][cy, cx]),
            "level": "2 m", "cloud": 0.0, "snow": 0.0, "rain": 0.0}]
    names = cfg["channels"]
    for lev in levels:
        z = float(sub[(lev, "HGT")][cy, cx])
        if z <= terrain_m + 2.0:
            continue
        t = float(sub[(lev, cfg["temp_var"])][cy, cx])
        rh = float(sub[(lev, cfg["rh_var"])][cy, cx])
        row = {"z_m": round(z, 1), "pres_pa": lev * 100.0, "t_k": t, "td_k": dewpoint(t, rh), "level": f"{lev} hPa",
               "rh_pct": round(rh, 1)}
        for n, vs in names.items():
            row[n] = float(sum(sub[(lev, v)][cy, cx] for v in vs))
        if (lev, "COVER") in sub:
            row["cover"] = round(float(sub[(lev, "COVER")][cy, cx]), 2)
        out.append(row)
    return out


def column_frame(profile: list[dict], flags: dict, prate: float, valid: dt.datetime, fh: int, top_m: float) -> dict:
    """The spot's column for one hour: the profile as drawn, the model's ground type and bb.sounding's diagnosis."""
    snd = {"valid_utc": valid, "fhour": fh, "levels": profile}
    d = sounding.diagnose(snd)
    gt = ground_type(flags)
    rows = [{"z_m": l["z_m"], "level": l["level"], "t_k": round(l["t_k"], 2), "td_k": round(l["td_k"], 2),
             "cloud": l["cloud"], "snow": l["snow"], "rain": l["rain"],
             **({"cover": l["cover"]} if "cover" in l else {})} for l in profile if l["z_m"] <= top_m]
    explained = d.get("top_down")
    agree = None
    if gt != "none" and explained:
        fam = lambda s: "snow" if "snow" in s else "ice" if ("sleet" in s or "freezing" in s or "pellet" in s) else "rain" if "rain" in s else s
        agree = fam(gt) == fam(explained)
    out = {"profile": rows, "ground_type": gt, "prate_mm_h": round(prate * 3600.0, 2),
           "diagnosis": d, "type_agrees": agree}
    out["why"] = columnwhy.explain(out)      # the plain line: what will fall and why, every number from code
    return out


def provenance(cycle: dt.datetime, cfg: dict) -> dict:
    """Rule 1: what each drawn thing is made of. The page shows this in the scene's "Where this comes from"."""
    run = f"HRRR {cycle:%Y-%m-%d %H}Z"
    c = cfg["channels"]
    prs = "pressure levels, native 3 km grid"
    return {
        "clouds": {"run": run, "fields": c["cloud"] + ["RH"], "levels": prs},
        "thin_cloud": {"run": run, "fields": [cfg["cover"]["var"]], "levels": "native levels, native 3 km grid",
                       "note": "each native level drawn at the nearest pressure level"},
        "snow": {"run": run, "fields": c["snow"], "levels": prs},
        "rain": {"run": run, "fields": c["rain"], "levels": prs},
        "radar": {"run": run, "fields": [v["var"] for v in cfg["radar"].values()], "levels": prs,
                  "note": "computed by code from the model's rain, snow and graupel; matched to REFC"},
        "wind": {"run": run, "fields": cfg["wind"]["vars"], "levels": prs},
        "temperature": {"run": run, "fields": [cfg["temp_var"]], "levels": prs},
        "freezing_sheet": {"run": run, "fields": ["HGT at 0C isotherm"], "levels": "surface file"},
        "snow_on_ground": {"run": run, "fields": ["SNOD", "ASNOW"], "levels": "surface file"},
        "lightning": {"run": run, "fields": ["LTNG"], "levels": "surface file"},
        "terrain": {"run": run, "fields": ["HGT surface"], "levels": "native 3 km grid"},
        "ground_type": {"run": run, "fields": ["CRAIN", "CSNOW", "CICEP", "CFRZR"], "levels": "surface file"},
        "column": {"run": run, "fields": ["TMP", "RH", "HGT", "TMP 2 m", "DPT 2 m", "PRES surface"],
                   "levels": "the spot's own grid cell", "note": "diagnosis by bb.sounding (wet-bulb, Bourgouin)"},
    }


def finish(scene: dict, cycle: dt.datetime, cfg: dict, place: dict) -> dict:
    col = cfg["column"]
    # the voxel records keep look3d's layout (7 bytes, or 8 with the RH byte): the page reads it from volume_format
    scene["volume_format"] = scene.get("volume_format") or scene.get("format") or "bluebird-scene-1"
    scene["format"] = FORMAT
    scene["provenance"] = provenance(cycle, cfg)
    scene["vertical_exaggeration"] = int(col["vertical_exaggeration"])
    scene["exaggeration_text"] = f"Heights stretched {int(col['vertical_exaggeration'])} times"
    scene["top_m"] = float(col["top_m"])
    scene["spot"] = place
    scene["models"] = ["hrrr"]
    return scene


def parts(text: str, part_bytes: int) -> tuple[list[str], dict]:
    """Cut a scene's JSON text into parts of at most part_bytes (bytes of UTF-8; scenes are ASCII) and an index the
    page checks before it draws: every part present, each sha256 matching, the whole sha256 matching."""
    raw = text.encode("utf-8")
    chunks = [raw[i:i + part_bytes] for i in range(0, len(raw), part_bytes)] or [b""]
    index = {"format": FORMAT, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
             "parts": [{"n": i, "bytes": len(c), "sha256": hashlib.sha256(c).hexdigest()} for i, c in enumerate(chunks)]}
    return [c.decode("ascii") for c in chunks], index


def join(part_texts: list[str], index: dict) -> str:
    """The page's check, in Python for tests: returns the scene text or raises ValueError."""
    if len(part_texts) != len(index["parts"]):
        raise ValueError("a part is missing")
    for t, p in zip(part_texts, index["parts"]):
        if hashlib.sha256(t.encode()).hexdigest() != p["sha256"]:
            raise ValueError(f"part {p['n']} does not match")
    whole = "".join(part_texts)
    if hashlib.sha256(whole.encode()).hexdigest() != index["sha256"]:
        raise ValueError("the scene does not match its index")
    return whole


def scene_key(name: str) -> str:
    """Database id stem for a place (lowercase letters, digits and hyphens)."""
    s = "".join(ch if ch.isalnum() else "-" for ch in name.lower())
    return "-".join(x for x in s.split("-") if x)[:48] or "place"


# ---- the bake (network) ---------------------------------------------------------------------------------------

def bake(name: str, lat: float, lon: float, now: dt.datetime, first: int = 0, hours: int = 0,
         getter=None, log=print) -> dict:
    return bake_both(name, lat, lon, now, first, hours, getter, log, wider=False)["local"]


def bake_both(name: str, lat: float, lon: float, now: dt.datetime, first: int = 0, hours: int = 0,
              getter=None, log=print, wider: bool = True, tz: str | None = None) -> dict:
    """{"local": the spot's scene, "wider": the wider area around it (config `wider`, every Nth cell, picked not
    averaged) or None}. One pass over the GRIB files serves both."""
    cfg = merged_config()
    if hours:
        cfg["hours"] = hours
    cfg["first_hour"] = first
    top = float(cfg["column"]["top_m"])
    w = cfg["column"].get("wider") if wider else None
    cfg["region"] = ({"name": name, "lat": lat, "lon": lon, "half_cells": int(w["half_cells"]), "stride": int(w["stride"])}
                     if w else None)

    def on_frame(key, fh, sub, levels, frame, terrain):
        if key != "local":
            return
        ny, nx = terrain.shape
        cy, cx = ny // 2, nx // 2
        prof = spot_profile(sub, levels, cy, cx, float(terrain[cy, cx]), cfg)
        flags = {k: float(sub[("x", k)][cy, cx]) for k, _ in GROUND_TYPES}
        valid = dt.datetime.strptime(frame["valid_utc"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.timezone.utc)
        frame["column"] = column_frame(prof, flags, float(sub[("x", "prate")][cy, cx]), valid, fh, top)

    kw = {"getter": getter} if getter else {}
    scenes = look3d.bake(name, lat, lon, cfg, now, log=log, on_frame=on_frame, region=bool(w), **kw)
    scene = scenes["local"]
    cycle = dt.datetime.strptime(scene["cycle_utc"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.timezone.utc)
    tz = tz or cfg["column"].get("tz_default") or "America/New_York"
    place = {"name": name, "lat": lat, "lon": lon, "tz": tz}
    out = {"local": finish(scene, cycle, cfg, place), "wider": None}
    out["local"]["period"] = columnwhy.period(out["local"]["frames"], tz)
    if w and scenes.get("region"):
        out["wider"] = finish(scenes["region"], cycle, cfg, place)
    return out


def stamp(scene: dict) -> str:
    """The bake's own tag in its part ids (the HRRR cycle, YYYYMMDDHH): each bake writes new documents, so a write
    never needs an earlier version, and a reader never mixes parts of two bakes."""
    return scene["cycle_utc"][:13].replace("-", "").replace("T", "")


def write_parts(scene: dict, out: Path, part_bytes: int, key: str | None = None) -> dict:
    """scene.json, part_<n>.json ({key, n, text}) and index.json. Part n is database document `<key>~<stamp>~<n>` in
    collection `scenes`; the index (ids, sizes, sha256s) travels on the card, so no index document is overwritten."""
    out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(scene, separators=(",", ":"))
    (out / "scene.json").write_text(text)
    texts, index = parts(text, part_bytes)
    key = key or scene_key(scene["spot"]["name"])
    st = stamp(scene)
    for p in index["parts"]:
        p["id"] = f"{key}~{st}~{p['n']}"
    index.update({"key": key, "place": scene["spot"], "cycle_utc": scene["cycle_utc"],
                  "frames": [f["valid_utc"] for f in scene["frames"]]})
    for i, t in enumerate(texts):
        (out / f"part_{i}.json").write_text(json.dumps({"key": key, "n": i, "text": t}))
    (out / "index.json").write_text(json.dumps(index, indent=1))
    return index


def _ix(index: dict) -> dict:
    return {"bytes": index["bytes"], "sha256": index["sha256"],
            "parts": [{"id": p["id"], "n": p["n"], "bytes": p["bytes"], "sha256": p["sha256"]} for p in index["parts"]]}


def card(index: dict, scene: dict, now: dt.datetime, writer: str, case: str = "", wider: dict | None = None,
         window: list[str] | None = None) -> dict:
    """The card that says a Column scene is on the page (`now/column/<key>`): the page links to it from the briefing,
    plan or place it is about, and reads the scene's parts from `index` (and the wider area's from `wider`).
    Stale when the scene's last hour has passed."""
    from bb import cards
    last = dt.datetime.strptime(scene["frames"][-1]["valid_utc"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.timezone.utc)
    return cards.validate_card({
        "card_id": f"now/column/{index['key']}", "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(max(last, now + dt.timedelta(hours=1))), "desk_version": "v1-column",
        "writer": writer, "model_runs": [{"model": "hrrr", "cycle_utc": scene["cycle_utc"].replace("Z", ":00Z")}],
        "payload": {"key": index["key"], "place": scene["spot"], "cycle_utc": scene["cycle_utc"],
                    "frames": [f["valid_utc"] for f in scene["frames"]], "index": _ix(index),
                    "wider": _ix(wider) if wider else None, "case": case,
                    "checks_summary": scene.get("checks_summary") or {}, "period": scene.get("period", ""), "wider_note": scene.get("wider_note", ""),
                    "window": window or None,
                    "hide_after_utc": cards.utc_text(last + dt.timedelta(hours=6))}})


def db_docs(out: Path) -> list[dict]:
    """What a run writes before the card, one ArtifactData call per document (file_path; JC-V1-2): every part, each a
    new document. The card goes last, so the page never sees an index whose parts aren't there yet."""
    idx = json.loads((out / "index.json").read_text())
    return [{"collection": "scenes", "doc_id": p["id"], "file": str(out / f"part_{p['n']}.json")} for p in idx["parts"]]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.column")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bake")
    b.add_argument("--name", required=True)
    b.add_argument("--lat", type=float, required=True)
    b.add_argument("--lon", type=float, required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--first", type=int, default=0)
    b.add_argument("--hours", type=int, default=0)
    p = sub.add_parser("parts")
    p.add_argument("scene", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    pb = int(load_config()["part_bytes"])
    if a.cmd == "bake":
        scene = bake(a.name, a.lat, a.lon, dt.datetime.now(dt.timezone.utc), a.first, a.hours,
                     log=lambda s: print(s, file=sys.stderr))
    else:
        scene = json.loads(a.scene.read_text())
    idx = write_parts(scene, a.out, pb)
    print(f"{idx['key']}: {idx['bytes']:,} bytes in {len(idx['parts'])} parts, {len(idx['frames'])} frames")
    return 0


if __name__ == "__main__":
    sys.exit(main())
