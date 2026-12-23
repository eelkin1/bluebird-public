"""    python -m bb.setwhere set --run R --name 'Denver, CO' --lat 39.7392 --lon -104.9903 [--until YYYY-MM-DD] [--tz ZONE]
    python -m bb.setwhere auto --run R"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config
from bb import whereabouts as W

CHANGE_RE = re.compile(r"h-[0-9a-f]{12}")


def _slug(name: str) -> str:
    """'Portland, ME' -> portland-me: the state stays in, or two towns with one name would share an id."""
    return ("-".join(re.findall(r"[a-z0-9]+", str(name).lower())) or "place")[:40].strip("-")


def _same(a: dict, b: dict) -> bool:
    """One town under two spellings ("Boston" and "Boston, MA"), not two towns with one name."""
    from bb import anyplace
    t = [x["name"].split(",")[0].split(" (")[0].lower() for x in (a, b)]
    return t[0] == t[1] and anyplace.km(a["lat"], a["lon"], b["lat"], b["lon"]) <= float(W._cfg(None)["manual"]["same_town_km"])


def choices(when: datetime, cfg: dict | None = None, root=None) -> list[dict]:
    """"""
    from bb import plans, watchspots
    c = W._cfg(cfg)
    m, rows = c["manual"], W._rows(c)
    cur = W.home_base(when, c)
    out: dict[str, dict] = {}

    def add(pid: str, name: str, tz_: str, lat, lon, **more) -> None:
        if lat is None:
            return
        q = {"id": pid, "name": name, "tz": tz_, "lat": round(float(lat), 4), "lon": round(float(lon), 4), **more}
        if not any(_same(x, q) for x in out.values()):
            out.setdefault(pid, q)

    for r in rows[rows.index(cur):] if cur in rows else rows:
        pt = W._point({"source": "home", "stations": r.get("stations", [])}, r, root)
        if pt:
            add("base-" + _slug(r["place"]), r["place"], r["tz"], *pt, stations=list(r.get("stations", [])), base=str(r["from"]))
    try:
        ups = plans.upcoming(when, root)
    except Exception:  # noqa: BLE001 - a broken registry offers no plan places
        ups = []
    for p in ups:
        q = p.get("place") or {}
        if p.get("type") in c.get("trip_types", []) and W._utc(p["start"]) <= when + timedelta(days=int(m["plan_days"])):
            add(p["id"], str(q.get("name")), p.get("tz") or cur.get("tz"), q.get("lat"), q.get("lon"), stations=[q["code"]] if q.get("code") else [])
    for s in watchspots.active(root):
        add(s["id"], s["name"], None, s["lat"], s["lon"])
    for x in reversed(W.changes(c, root)):
        q = x.get("place") if x["op"] == "set" else None
        if isinstance(q, dict) and not str(q.get("base") or ""):
            add(q["id"], q["name"], q["tz"], q["lat"], q["lon"], stations=q.get("stations") or [])
    got = list(out.values())
    top = got[: int(m["offer"])]
    now_ = W.manual(when, c, root)            # the place in force is always on the list, so it shows as picked and Undo can name it
    if now_ and not any(x["name"] == now_["name"] for x in top):
        top[-1:] = [{k: now_[k] for k in ("id", "name", "tz", "lat", "lon", "stations", "base") if now_.get(k) is not None}]
    return top


def _write(run: str, op: str, body: dict, at_: datetime, c: dict, root) -> dict:
    f = Path(root or config.ROOT) / c["manual"]["log_file"]
    key = json.dumps([run, op, body, W._z(at_), len(W.changes(c, root))], sort_keys=True)
    rec = {"id": "h-" + hashlib.sha256(key.encode()).hexdigest()[:12], "at_utc": W._z(at_), "run": run, "op": op, **body}
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a") as h:
        h.write(json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n")
    return rec


def _day_words(t: datetime, zone: str) -> str:
    loc = (t - timedelta(seconds=1)).astimezone(ZoneInfo(zone))
    return f"{loc:%a} {loc.day} {loc:%b}"


def _said(m: dict, asked: datetime, checked: bool = True) -> str:
    """`asked`"""
    until = W._utc(m["until"])
    last = f"after {_day_words(until, m['tz'])}, or sooner if a booked trip or flight moves you."
    if m["named"] and until < asked:
        at_ = until.astimezone(ZoneInfo(m["tz"]))
        last = f"on {at_:%a} {at_.day} {at_:%b}, before the last day you gave: your booked move that day ends it."
    return (f"You're in {m['name']}. " + ("" if checked else "The Weather Service didn't answer, so the spot isn't checked: look at the "
            "weather Bluebird shows and set it again if it's the wrong town. ") + "Your weather, \"today\" and quiet hours follow it now; alerts follow with the next hourly check. "
            f"Bluebird goes back to your calendar {last}")


def set_place(run: str, now: datetime, *, pid: str | None = None, name: str | None = None, lat=None, lon=None,
              tz_name: str | None = None, until: str | None = None, cfg: dict | None = None, root=None, town=None, zone_of=None) -> dict:
    """"""
    from bb import chatcast, plans, watch
    c = W._cfg(cfg)
    checked = True
    if pid:
        hit = next((x for x in choices(now, c, root) if x["id"] == pid), None)
        if hit is None or (name and name != hit["name"]):
            raise ValueError("that place is no longer on the list; type its name instead")
        place = dict(hit)
    else:
        name = " ".join(str(name or "").split())[:48]
        if not name:
            raise ValueError("which place? name the town")
        try:
            lat, lon = round(float(lat), 4), round(float(lon), 4)
        except (TypeError, ValueError):
            raise ValueError("a place needs its lat and lon") from None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("that isn't a place on Earth")
        if plans.in_us(lat, lon, plans.cfg()):
            seen = (town or chatcast.town)(lat, lon)          # asked once: the check and the state read the same answer
            checked = bool(seen)
            name = chatcast.checked({"place": name, "lat": lat, "lon": lon}, lambda *_: seen)["place"]
            if seen and "(near " not in name and not re.search(r",\s*[A-Z]{2}$", name):
                name = f"{name}, {seen[1]}"
        place = {"id": "here-" + _slug(name), "name": name, "tz": tz_name, "lat": lat, "lon": lon}
    if not place.get("tz"):
        place["tz"] = (zone_of or _zone_at)(place["lat"], place["lon"])
    try:
        zone = ZoneInfo(place["tz"])
    except Exception:  # noqa: BLE001 - zoneinfo raises several kinds
        raise ValueError(f"unknown time zone {place['tz']!r}; give --tz, e.g. Europe/London") from None
    off = now.astimezone(zone).utcoffset().total_seconds() / 3600
    if abs((off - place["lon"] / 15 + 12) % 24 - 12) > 4:        # China's one zone and summer time are inside 4 h
        raise ValueError(f"{place['tz']} isn't the time zone in {place['name']}; give --tz")
    if not place.get("stations"):
        near = watch.line_place(place["lat"], place["lon"])
        place["stations"] = [near] if near else []
    m = c["manual"]
    end = now + timedelta(days=int(m["days"]))
    if until:
        try:
            last = date.fromisoformat(until)
        except ValueError:
            raise ValueError("--until is a date, YYYY-MM-DD") from None
        end = datetime(last.year, last.month, last.day, tzinfo=zone) + timedelta(days=1)
        if not now < end <= now + timedelta(days=int(m["max_days"])):
            raise ValueError(f"the last day must be within the next {m['max_days']} days")
    rec = _write(run, "set", {"place": place, "until": W._z(end), **({"named": True} if until else {})}, now, c, root)
    got = W.manual(now, c, root)
    if not got or got["change_id"] != rec["id"]:        # a later tap is already saved: it stands
        return {"change_id": rec["id"], "words": f"Saved {place['name']}, but a later choice of yours stands.", "place": place}
    return {"change_id": rec["id"], "words": _said(got, end, checked), "place": got}


def _zone_at(lat: float, lon: float) -> str:
    from bb import anyplace
    z = anyplace.points_doc(lat, lon).get("timeZone")
    if not z:
        raise ValueError("couldn't look up its time zone; give --tz")
    return z


def follow_calendar(run: str, now: datetime, cfg: dict | None = None, root=None) -> dict:
    """Back to automatic"""
    c = W._cfg(cfg)
    rec = _write(run, "auto", {}, now, c, root)
    return {"change_id": rec["id"], "words": f"Following your calendar again: you're in {W.at(now, c, root)['place']}."}


def undo(run: str, change_id: str, now: datetime, cfg: dict | None = None, root=None) -> dict:
    c = W._cfg(cfg)
    ch = W.changes(c, root)
    if not any(x["id"] == change_id and x["op"] != "undo" for x in ch):
        raise ValueError(f"no such change {change_id!r}")
    if any(x.get("undoes") == change_id for x in ch):
        return {"change_id": None, "undoes": change_id, "already": True}      # a second tap: nothing left to do
    rec = _write(run, "undo", {"undoes": change_id}, now, c, root)
    return {"change_id": rec["id"], "undoes": change_id}


def screen_id(here: dict, when: datetime, root=None) -> str | None:
    """"""
    from bb import watch
    if here.get("town"):
        return here["town"]["id"]
    home = W.at(when, None, root, trips=False).get("town")
    if home and here.get("lat") is not None and watch._near(here, home):
        return home["id"]
    if here.get("source") == "manual" and (row := watch.plan_there(here, when, root)):
        return watch.at_station(row["lat"], row["lon"]) or row["id"]
    if here.get("source") == "manual":
        return here.get("id")
    st = next((s for s in here.get("stations") or [] if s in watch.cfg()["replay"]["places"]), None)
    return st


def payload(when: datetime, cfg: dict | None = None, root=None) -> dict:
    """`bb.whereabouts.here` with what Settings needs: the watch's name for the place, and the places to pick from."""
    c = W._cfg(cfg)
    out = W.here(when, c, root)
    out["screen"] = screen_id(W.at(when, c, root), when, root)
    out["choices"] = [{**{k: x.get(k) for k in ("id", "name", "tz", "lat", "lon")}, "screen": screen_id({**x, "source": "manual"}, when, root)}
                      for x in choices(when, c, root)] if c.get("manual") else []
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.setwhere", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("set")
    s.add_argument("--run", required=True)
    s.add_argument("--name", required=True)
    s.add_argument("--lat", type=float, required=True)
    s.add_argument("--lon", type=float, required=True)
    s.add_argument("--tz")
    s.add_argument("--until")
    sub.add_parser("auto").add_argument("--run", required=True)
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    try:
        out = follow_calendar(a.run, now) if a.cmd == "auto" else \
            set_place(a.run, now, name=a.name, lat=a.lat, lon=a.lon, tz_name=a.tz, until=a.until)
    except ValueError as e:
        print(json.dumps({"ok": False, "why": str(e)}))
        return 1
    print(json.dumps({"ok": True, **out}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
