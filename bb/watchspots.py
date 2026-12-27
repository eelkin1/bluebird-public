"""Every change is one line in plans/places.jsonl {id, at_utc, run, op: watch|stop|undo, ...}; the replay drops undone
changes, as bb.settings does. Adding a place also finds the stations its forecasts are checked at: the nearest airport for
wind, rain and cold, and the nearest station that has lately been reporting snowfall.

    python -m bb.watchspots list
    python -m bb.watchspots watch --run RUN --name "Aspen, CO" --lat 39.1911 --lon -106.8175
    python -m bb.watchspots watch --run RUN --name "Aspen, CO" --lat 39.1911 --lon -106.8175 --also wind,cold
    python -m bb.watchspots stop  --run RUN --id place-aspen"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from bb import config, grib

FT = 0.3048
CHANGE_RE = re.compile(r"w-[0-9a-f]{12}")


def cfg() -> dict:
    return config.load("spots")


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _log(root: Path | None) -> Path:
    return (root or config.ROOT) / cfg()["log_file"]


def changes(root: Path | None = None) -> list[dict]:
    out, f = [], _log(root)
    for line in f.read_text().splitlines() if f.is_file() else []:
        try:
            x = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(x, dict) and x.get("id") and x.get("op") in ("watch", "stop", "undo"):
            out.append(x)
    return sorted(out, key=lambda c: c.get("at_utc", ""))       # stable: two in one second keep the file's order


def _write(run: str, op: str, body: dict, now: datetime, root: Path | None) -> dict:
    n = len(changes(root))
    rec = {"id": "w-" + hashlib.sha256(json.dumps([run, op, body, n], sort_keys=True).encode()).hexdigest()[:12],
           "at_utc": _utc(now), "run": run, "op": op, **body}
    f = _log(root)
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a") as h:
        h.write(json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n")
    return rec


def active(root: Path | None = None) -> list[dict]:
    """The places being watched, oldest first: {id, name, lat, lon, snow_station, since, change_id}."""
    ch = changes(root)
    undone = {c.get("undoes") for c in ch if c["op"] == "undo"}
    # Two quick taps on Stop make two stops, and Undo names one of them: it takes back every stop of that stretch, where a
    # stretch ends at the place's next watch or undo.
    place_of, stretch, n = {}, {}, Counter()
    for c in ch:
        pid = c["place"]["id"] if c["op"] == "watch" else c.get("place_id") or place_of.get(c.get("undoes"))
        place_of[c["id"]] = pid
        if c["op"] == "stop":
            stretch[c["id"]] = (pid, n[pid])
        else:
            n[pid] += 1
    back = {stretch[i] for i in undone if i in stretch}
    undone |= {i for i, s in stretch.items() if s in back}
    out: dict[str, dict] = {}
    for c in ch:
        if c["id"] in undone:
            continue
        if c["op"] == "watch":
            out[c["place"]["id"]] = {**c["place"], "since": c["at_utc"], "change_id": c["id"]}
        elif c["op"] == "stop":
            out.pop(c["place_id"], None)
    return list(out.values())


def stopped(since: datetime, root: Path | None = None) -> list[dict]:
    """Places no longer watched whose last change came after `since`: [{id, name}]."""
    ch = changes(root)
    place_of = {c["id"]: c["place"]["id"] if c["op"] == "watch" else c.get("place_id") for c in ch if c["op"] != "undo"}
    last = {place_of.get(c["id"]) or place_of.get(c.get("undoes")): c["at_utc"] for c in ch}
    live = {s["id"] for s in active(root)}
    names = {c["place"]["id"]: c["place"]["name"] for c in ch if c["op"] == "watch"}
    return [{"id": k, "name": n} for k, n in names.items() if k not in live and last.get(k, "") >= _utc(since)]


def _station_name(raw: str) -> str:
    """'ASPEN 1.2 SW' -> 'Aspen 1.2 SW'."""
    return " ".join(w if re.fullmatch(r"[NSEW]{1,3}", w) else w.capitalize() for w in raw.split())


def snow_station(lat: float, lon: float, now: datetime, get=grib.http_get, skip: tuple[str, ...] = ()) -> dict | None:
    """The nearest ACIS station within bb.outcomes' max_km that has lately been reporting snowfall:
    {id, name, lat, lon, km, day_ends_h, elev_m when known}. None when there is none; raises when ACIS doesn't answer.
    `skip`: station ids already tried."""
    from bb import anyplace
    c, km_max = cfg()["snow_station"], float(config.load("outcomes")["max_km"])
    dlat, dlon = km_max / 111.0, km_max / 75.0              # a box a little wider than the circle (75 km a degree at 48°N)
    end = (now - timedelta(days=1)).date()
    q = {"bbox": f"{lon - dlon:.3f},{lat - dlat:.3f},{lon + dlon:.3f},{lat + dlat:.3f}",
         "sdate": (end - timedelta(days=int(c["days"]) - 1)).isoformat(), "edate": end.isoformat(),
         "elems": [{"name": "snow", "add": "t"}], "meta": ["name", "ll", "sids", "elev"]}
    doc = json.loads(get(c["acis_url"] + "?" + urlencode({"params": json.dumps(q, separators=(",", ":"))}), None).decode())
    best = None
    for s in doc.get("data") or []:
        m = s.get("meta") or {}
        got = [d[0] for d in s.get("data") or [] if d and d[0] and str(d[0][0]).strip() != "M"]
        if len(got) < int(c["min_reports"]) or len(m.get("ll") or []) != 2 or not m.get("sids"):
            continue
        sid = next((x.split()[0] for x in m["sids"] if x.endswith(" 6")), m["sids"][0].split()[0])     # 6: the GHCN id
        km = anyplace.km(lat, lon, m["ll"][1], m["ll"][0])
        if sid in skip or km > km_max or (best and km >= best["km"]):
            continue
        hours = Counter(int(d[1]) for d in got if len(d) > 1 and isinstance(d[1], (int, float)) and 0 < d[1] <= 24)
        best = {"id": sid, "name": _station_name(str(m.get("name") or sid)), "lat": m["ll"][1], "lon": m["ll"][0], "km": round(km, 1),
                "day_ends_h": hours.most_common(1)[0][0] if hours else int(c["default_hour"]),
                **({"elev_m": round(float(m["elev"]) * FT, 1)} if m.get("elev") is not None else {})}      # ACIS gives feet
    return best


def _slug(name: str) -> str:
    return "place-" + ("-".join(re.findall(r"[a-z0-9]+", name.lower().split(",")[0])) or "spot")[:30]


def _miles(km: float) -> str:
    return f"{max(1, round(km / 1.609344))} mile{'s' if round(km / 1.609344) > 1 else ''}"


def _feet(m: float) -> str:
    return f"{round(m / FT, -1):,.0f} ft"


def _join(xs: list[str]) -> str:
    return xs[0] if len(xs) < 2 else ", ".join(xs[:-1]) + " and " + xs[-1]


def hazards(also) -> list[str]:
    """"""
    names = cfg()["push"]["extra"]
    got = {str(x).strip().lower() for x in also or [] if str(x).strip()} - {"none"} - set(cfg()["push"]["always"])
    if bad := sorted(got - set(names)):
        raise ValueError(f"can't watch for {_join(bad)}; choose from: " + ", ".join(names))
    return [k for k in names if k in got]


def buzz_words(place: dict) -> str:
    """'It buzzes you for snow, ice, wind and official warnings; the app shows the rest.'"""
    p = cfg()["push"]
    return f"It buzzes you for {_join(['snow', 'ice', *(p['extra'][k] for k in place.get('also') or [])] + ['official warnings'])}; the app shows the rest."


def buzzes(card: dict, rec: dict) -> bool:
    """"""
    from bb import planpush
    if planpush.elsewhere(card, rec):
        return False
    p = next((p for p in rec.get("places", []) if p["id"] == card["place"]), {})
    return p.get("role") != "place" or card["group"] in cfg()["push"]["always"] or card["group"] in (p.get("also") or [])


def watch(run: str, name: str, lat: float, lon: float, now: datetime, root: Path | None = None, *, get=grib.http_get,
          town=None, airport=None, also: list[str] | None = None) -> dict:
    """Start watching a place, at once; `also` names hazards it should buzz for besides snow, ice and warnings, and on a
    place already watched it changes that list. -> {change_id, id, words}. ValueError says what to fix, or that it already is."""
    from bb import anyplace, chatcast, outcomes, plans
    from bb import watch as screen
    name = " ".join(str(name or "").split())[:48]
    if not name:
        raise ValueError("which place? name the town")
    lat, lon = round(float(lat), 4), round(float(lon), 4)
    if not plans.in_us(lat, lon, plans.cfg()) or not screen._in_box(lat, lon):
        raise ValueError(f"{name} is outside the area Bluebird can watch (the lower 48 states)")
    name = chatcast.checked({"place": name, "lat": lat, "lon": lon}, town)["place"]
    near = float(config.load("near")["same_town_km"])
    extra = hazards(also)
    for s in active(root):
        if s["name"].lower() == name.lower() or anyplace.km(lat, lon, s["lat"], s["lon"]) <= near:
            if also is not None and extra != (s.get("also") or []):
                p = {k: v for k, v in s.items() if k not in ("since", "change_id", "also")} | ({"also": extra} if extra else {})
                rec = _write(run, "watch", {"place": p}, now, root)
                return {"change_id": rec["id"], "id": s["id"], "words": f"Still watching {s['name']}. {buzz_words(p)}"}
            raise ValueError(f"already watching {s['name']}")
    pid, taken = _slug(name), {c["place"]["id"] for c in changes(root) if c["op"] == "watch"}
    n = 2
    base = pid
    while pid in taken and pid not in {c["place"]["id"] for c in changes(root) if c["op"] == "watch" and c["place"]["name"] == name}:
        pid, n = f"{base}-{n}", n + 1
    place: dict = {"id": pid, "name": name, "lat": lat, "lon": lon, **({"also": extra} if extra else {})}
    line = screen.line_place(lat, lon)
    bits = []
    if not line:
        try:
            place["snow_station"] = snow_station(lat, lon, now, get)
        except Exception:  # noqa: BLE001 - ACIS is down: the place is watched all the same; bb.outcomes asks again
            place["snow_station"] = "unknown"
        st = place["snow_station"]
        if isinstance(st, dict):
            bits.append(f"Snow is checked against {st['name']}, {_miles(st['km'])} away" + (f" at {_feet(st['elev_m'])}." if st.get("elev_m") is not None else "."))
        elif st is None:
            bits.append("No snow station within 15 miles has been reporting, so its snow odds can't be checked.")
        ap = (airport or outcomes.near_airport)(lat, lon)
        if ap and ap.get("place_m") is not None:
            place["elev_m"] = ap["place_m"]
            bits.insert(0, f"Its forecasts are for about {_feet(ap['place_m'])}.")
        if ap:
            where, gap = f"the nearest airport ({ap['asos']}, {_miles(ap['km'])} away" + (f" at {_feet(ap['elev_m'])})" if ap.get("elev_m") is not None else ")"), ap.get("gap_m")
            place["airport"] = {k: ap.get(k) for k in ("asos", "km", "elev_m")}
            bits.append(f"Rain is checked at {where}. Wind and cold aren't: that airport is {_feet(abs(gap))} {'lower' if gap > 0 else 'higher'}, too far to tell."
                        if outcomes.too_high(gap) else f"Wind, rain and cold are checked at {where}.")
        else:
            bits.append("No airport within 15 miles, so its wind, rain and cold odds can't be checked.")
    rec = _write(run, "watch", {"place": place}, now, root)
    return {"change_id": rec["id"], "id": pid, "words": " ".join([f"Watching {name}.", buzz_words(place), *bits])}


def stop(run: str, place_id: str, now: datetime, root: Path | None = None) -> dict:
    hit = next((s for s in active(root) if s["id"] == place_id), None)
    if hit is None:
        raise ValueError(f"not watching {place_id!r}; watching: " + (", ".join(s["id"] for s in active(root)) or "none"))
    rec = _write(run, "stop", {"place_id": place_id}, now, root)
    return {"change_id": rec["id"], "id": place_id, "words": f"Stopped watching {hit['name']}."}


def tap(run: str, op: str, place_id: str, at: datetime, root: Path | None = None) -> dict:
    """The app's Stop watching button and its Undo (op stop | watch)."""
    last = next((c["place"] for c in reversed(changes(root)) if c["op"] == "watch" and c["place"]["id"] == place_id), None)
    if last is None:
        raise ValueError(f"no watched place {place_id!r}")
    rec = _write(run, op, {"place": last} if op == "watch" else {"place_id": place_id}, at, root)
    return {"change_id": rec["id"], "id": place_id, "words": f"Watching {last['name']} again." if op == "watch" else f"Stopped watching {last['name']}."}


def undo(run: str, change_id: str, now: datetime, root: Path | None = None) -> dict:
    """Undo a watch or a stop."""
    ch = changes(root)
    hit = next((c for c in ch if c["id"] == change_id and c["op"] in ("watch", "stop")), None)
    if hit is None:
        raise ValueError(f"no place change {change_id!r}")
    if change_id in {c.get("undoes") for c in ch if c["op"] == "undo"}:
        return {"change_id": None, "undoes": change_id, "already": True}      # a second tap: nothing left to do
    rec = _write(run, "undo", {"undoes": change_id}, now, root)
    return {"change_id": rec["id"], "undoes": change_id}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.watchspots", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    w = sub.add_parser("watch")
    w.add_argument("--run", required=True)
    w.add_argument("--name", required=True)
    w.add_argument("--lat", type=float, required=True)
    w.add_argument("--lon", type=float, required=True)
    w.add_argument("--also", help="hazards to buzz for besides snow, ice and warnings, e.g. wind,cold; or none")
    s = sub.add_parser("stop")
    s.add_argument("--run", required=True)
    s.add_argument("--id", required=True)
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    try:
        out = {"places": active()} if a.cmd == "list" else watch(
            a.run, a.name, a.lat, a.lon, now, also=None if a.also is None else a.also.split(",")) if a.cmd == "watch" \
            else stop(a.run, a.id, now)
    except ValueError as e:
        print(json.dumps({"ok": False, "why": str(e)}))
        return 1
    print(json.dumps({"ok": True, **out}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
