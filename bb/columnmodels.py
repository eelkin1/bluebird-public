"""V1 The Column, segment 3: the model flip and the forecasters' pins.

Model flip (JC-V1-1). Each model's own sounding (IEM BUFKIT, as `bb sounding` reads it) at the nearest station within
`max_station_km` (config/column.yaml), diagnosed by `bb.sounding.diagnose` exactly as the desk's seats see it. A model
appears only at hours it has its own sounding for (GFS every 3 hours, the others hourly); never interpolated.

Forecaster pins. A seat's evidence that cites a `bb sounding` number (ref `<data id>.models.<m>.soundings.<i>.<field>`)
is pinned at the height that number is about (warm nose, refreeze layer, freezing level, cloud layer, inversion,
snow-growth lift, ground). The pin carries the seat, its words with numbers filled by bb.render, the model, station,
run and valid time. Heights stay above ground at that station; the page places them on the spot's column.

    PYTHONPATH=. uv run --frozen python -m bb.columnmodels add SCENE_DIR [--case CASE --run RUN]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import sys
from pathlib import Path

from bb import column, grib, sounding

ROOT = Path(__file__).resolve().parents[1]


def km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def nearest_station(lat: float, lon: float, cfg: dict) -> dict | None:
    best = min(cfg["stations"], key=lambda s: km(lat, lon, s["lat"], s["lon"]))
    d = km(lat, lon, best["lat"], best["lon"])
    return None if d > float(cfg["max_station_km"]) else {**best, "km": round(d, 1)}


def _profile_rows(snd: dict, top_m: float) -> list[dict]:
    lv = [l for l in snd["levels"] if l.get("z_m") is not None and l.get("t_k") is not None]
    if not lv:
        return []
    z0 = lv[0]["z_m"]
    return [{"z_agl_m": round(l["z_m"] - z0, 1), "t_k": round(l["t_k"], 2),
             "td_k": None if l.get("td_k") is None else round(l["td_k"], 2)}
            for l in lv if l["z_m"] - z0 <= top_m]


WXT = (("WXTZ", "freezing rain"), ("WXTP", "sleet"), ("WXTS", "snow"), ("WXTR", "rain"))   # worst first, as HRRR's


def own_call(sfc: dict | None) -> dict:
    """"""
    if not sfc:
        return {"falls": None, "p01m_mm": None}
    p01 = sfc.get("P01M")
    kinds = [name for key, name in WXT if (sfc.get(key) or 0) >= 0.5]
    falling = bool(kinds) or (p01 is not None and p01 > 0)
    if not falling:
        known = p01 is not None or any(sfc.get(k) is not None for k, _ in WXT)
        return {"falls": "none" if known else None, "p01m_mm": p01}
    return {"falls": " and ".join(kinds) if kinds else "precipitation", "p01m_mm": p01}


def say(m: str, frame: dict | None) -> str:
    """One line for the flip: the model's own call when it has one, its column's diagnosis only as 'if it fell'."""
    name = "HRRR" if m == "hrrr" else m.upper()
    if not frame or not frame.get("diagnosis"):
        return f"{name}: no run covers this hour."
    d = frame["diagnosis"]
    if d.get("gap"):
        return f"{name}: its column is incomplete this hour."
    td = d.get("top_down") or ""
    falls = frame.get("falls")
    rule = "nothing could fall (no saturated cloud)" if td.startswith("none") else f"it would be {td}"
    if falls == "none":
        return f"{name}: nothing falling; if something fell, {rule}."
    if falls is None:
        return f"{name}: its file gives no precipitation this hour; its column says {td}."
    if falls == "precipitation":
        amt = frame.get("p01m_mm")
        return (f"{name}: something falling ({amt:g} mm of water in the hour), type not given in its file; "
                f"its column says {td}.") if amt is not None else f"{name}: something falling; its column says {td}."
    if td.startswith("none") or sounding._family(td) == sounding._family(falls):
        return f"{name}: {falls}."
    return f"{name}: {falls} (its own call; its column alone suggests {td})."


def model_frames(soundings: list[dict], valid_utc: list[str], top_m: float, surface: list[dict] | None = None) -> dict:
    """{valid time: {profile, diagnosis, falls, p01m_mm}} for the scene's hours that this model has a sounding for,
    exactly. `falls` is the model's own call at the ground from its surface table (None if the file has none)."""
    want = set(valid_utc)
    rows = {r["valid_utc"]: r for r in (surface or []) if r.get("valid_utc") is not None}
    out = {}
    for s in soundings:
        key = s["valid_utc"].astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
        if key in want:
            out[key] = {"profile": _profile_rows(s, top_m), "diagnosis": sounding.diagnose(s),
                        **own_call(rows.get(s["valid_utc"]))}
    return out


def flip(lat: float, lon: float, valid_utc: list[str], now: dt.datetime, cfg: dict, getter=grib.http_get,
         cycle: dt.datetime | None = None) -> dict:
    """Each flip model at the nearest station."""
    st = nearest_station(lat, lon, cfg)
    if st is None:
        return {"station": None, "note": f"no model sounding station within {cfg['max_station_km']} km", "models": {}}
    out = {"station": st, "models": {}, "gaps": []}
    top = float(cfg["top_m"])
    for m in cfg["flip_models"]:
        first = dt.datetime.strptime(min(valid_utc), "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.timezone.utc) if valid_utc else now
        frames, cyc, err = {}, None, None
        bases = (cycle,) if cycle is not None else (now, min(now, first))
        for base in bases:          # the scene's own cycle, or (no cycle given) newest run first, then the one before
            try:
                cyc, d = sounding.fetch(m, base, getter, st["id"])
            except (LookupError, ValueError, OSError) as e:
                err = e
                continue
            frames = model_frames(d["soundings"], valid_utc, top, d.get("surface"))
            if frames:
                break
        if cyc is None:
            out["gaps"].append(f"{m}: {err}"[:160])
            continue
        if not frames:
            out["gaps"].append(f"{m} {cyc:%d %H}Z: no sounding at the scene's hours")
            continue
        off = None if cycle is None else round((cyc - cycle).total_seconds() / 3600)
        for k, fr in frames.items():
            fr["say"] = say(m, fr)
        out["models"][m] = {"run": f"{m.upper()} {cyc:%Y-%m-%d %H}Z", "cycle_utc": cyc.strftime("%Y-%m-%dT%H:%MZ"),
                            "source": f"IEM BUFKIT {sounding.file_for(m, st['id'])}", "frames": frames,
                            "hours_off": off,
                            "run_note": "" if not off else
                            f"a run {abs(off)} hour{'s' if abs(off) != 1 else ''} {'newer' if off > 0 else 'older'} than the picture's"}
    return out


# ---- forecaster pins -----------------------------------------------------------------------------------------

def pin_span(snd: dict, path: list[str]) -> tuple[float, float, str] | None:
    """(bottom, top, what) in metres above ground for a cited diagnosis field; None when it names no height."""
    if not path:
        return None
    head, rest = path[0], path[1:]
    if head in ("sfc_t_k", "sfc_tw_k"):
        return (0.0, 0.0, "the ground")
    if head == "cold_layer":
        return (0.0, float(snd["cold_layer"]["depth_m"]), "the cold layer at the ground")
    if head == "warm_nose" and snd.get("warm_nose"):
        w = snd["warm_nose"]
        if rest and rest[0] == "refreeze_layer":
            r = w["refreeze_layer"]
            return (float(r["base_m"]), float(r["top_m"]), "the refreeze layer")
        return (float(w["base_m"]), float(w["top_m"]), "the warm layer aloft")
    if head == "inversion" and snd.get("inversion"):
        return (float(snd["inversion"]["base_m"]), float(snd["inversion"]["top_m"]), "the inversion")
    if head == "freezing_levels_m" and rest and rest[0].isdigit():
        z = float(snd["freezing_levels_m"][int(rest[0])])
        return (z, z, "a freezing level")
    if head in ("saturated_layers", "layers") and rest and rest[0].isdigit():
        x = snd[head][int(rest[0])]
        return (float(x["base_m"]), float(x["top_m"]), "a cloud layer" if head == "saturated_layers" else f"a {x['kind']} layer")
    if head == "cloud_top_m" and snd.get("cloud_top_m") is not None:
        return (float(snd["cloud_top_m"]), float(snd["cloud_top_m"]), "the cloud top")
    if head == "growth" and snd.get("growth"):
        z = float(snd["growth"]["max_lift_m"])
        return (z, z, "the strongest lift")
    return None


def _walk(obj, parts):
    for p in parts:
        obj = obj[int(p)] if isinstance(obj, list) else obj[p]
    return obj


def pins_from_case(case_dir: Path, run_dir: Path, case_id: str, run_id: str, render_text=None) -> list[dict]:
    """Every sounding-citing evidence line in the run's memos (newest round per seat), pinned at its height."""
    rounds = sorted((run_dir / "memos").glob("r*"))
    seen: dict[str, Path] = {}
    for r in rounds:
        for f in r.glob("*.json"):
            if f.name.endswith(".check.json"):
                continue
            seen[f.stem] = f                                    # later rounds replace earlier ones
    pins = []
    for seat, f in sorted(seen.items()):
        memo = json.loads(f.read_text())
        for ev in memo.get("evidence", []):
            refs = [ev.get("ref") or ""] + PLACEHOLDER_REF.findall(ev.get("text", ""))
            for ref in refs:                                    # the first sounding number with a height wins
                pin = _pin(case_dir, seat, f, ev, ref, render_text)
                if pin:
                    pins.append(pin)
                    break
    return pins


PLACEHOLDER_REF = re.compile(r"\{\{ref:([0-9a-f]{12}\.models\.[a-z0-9]+\.soundings\.[A-Za-z0-9_.]+)\|")


def _pin(case_dir: Path, seat: str, f: Path, ev: dict, ref: str, render_text) -> dict | None:
    parts = ref.split(".")
    if len(parts) < 5 or parts[1] != "models" or parts[3] != "soundings":
        return None
    data_file = case_dir / "data" / f"{parts[0]}.json"
    if not data_file.exists():
        return None
    blob = json.loads(data_file.read_text())
    if blob.get("command") != "bb sounding":
        return None
    try:
        model = blob["data"]["models"][parts[2]]
        snd = model["soundings"][int(parts[4])]
        _walk(snd, parts[5:])
        span = pin_span(snd, parts[5:])
    except (KeyError, IndexError, ValueError, TypeError):
        return None
    if span is None:
        return None
    text = ev.get("text", "")
    if render_text is not None:
        text = render_text(text)
    return {"seat": seat, "round": f.parent.name, "eid": ev.get("eid"), "model": parts[2],
            "station": blob["data"].get("station"), "run": f"{parts[2].upper()} {model['cycle_utc'][:10]} {model['cycle_utc'][11:13]}Z",
            "valid_utc": snd["valid_utc"][:16] + "Z", "z_agl_m": [round(span[0], 1), round(span[1], 1)],
            "what": span[2], "text": text, "ref": ref}


def near_spot(pins: list[dict], lat: float, lon: float, cfg: dict) -> list[dict]:
    """Only pins about a station near the spot (another place's sounding never lands on this column)."""
    where = {st["id"]: st for st in cfg["stations"]}
    return [p for p in pins if p.get("station") in where
            and km(lat, lon, where[p["station"]]["lat"], where[p["station"]]["lon"]) <= float(cfg["max_station_km"])]


def add(scene_dir: Path, now: dt.datetime, case_id: str = "", run_id: str = "", getter=grib.http_get,
        root: Path = ROOT) -> dict:
    scene = json.loads((scene_dir / "scene.json").read_text())
    cfg = column.load_config()
    valid = [f["valid_utc"] for f in scene["frames"]]
    cyc = dt.datetime.strptime(scene["cycle_utc"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.timezone.utc)
    scene["flip"] = flip(scene["spot"]["lat"], scene["spot"]["lon"], valid, now, cfg, getter, cycle=cyc)
    pins = []
    if case_id and run_id:
        from bb import render
        rt = lambda t: render.render(t, case_id, run_id, root / "cases")[0]
        pins = pins_from_case(root / "cases" / case_id, root / "cases" / case_id / "runs" / run_id, case_id, run_id, rt)
        pins = near_spot(pins, scene["spot"]["lat"], scene["spot"]["lon"], cfg)
        scene["pins_from"] = {"case": case_id, "run": run_id}
    scene["pins"] = pins
    for m, md in scene["flip"].get("models", {}).items():
        scene["provenance"][f"flip_{m}"] = {"run": md["run"], "fields": ["PRES", "TMPC", "TMWC", "DWPC", "HGHT", "OMEG"],
                                            "levels": f"{md['source']} ({scene['flip']['station']['name']}, "
                                                      f"{scene['flip']['station']['km']} km away)"}
    idx = column.write_parts(scene, scene_dir, int(cfg["part_bytes"]))
    return {"index": idx, "models": sorted(scene["flip"].get("models", {})), "pins": len(pins),
            "gaps": scene["flip"].get("gaps", [])}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.columnmodels")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a_ = sub.add_parser("add")
    a_.add_argument("scene_dir", type=Path)
    a_.add_argument("--case", default="")
    a_.add_argument("--run", default="")
    a = ap.parse_args(argv)
    res = add(a.scene_dir, dt.datetime.now(dt.timezone.utc), a.case, a.run)
    print(json.dumps({k: v for k, v in res.items() if k != "index"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
