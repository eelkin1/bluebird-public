"""    python -m bb.whereabouts [--at UTC]"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config


def _cfg(cfg: dict | None) -> dict:
    return cfg if cfg is not None else config.load("whereabouts")


def _rows(cfg: dict) -> list[dict]:
    return sorted(cfg.get("home_bases", []), key=lambda r: str(r["from"]))


def _start(r: dict, prev_tz: str) -> datetime:
    """When a row takes over, in UTC."""
    f = str(r["from"])
    if "T" in f:
        return datetime.strptime(f, "%Y-%m-%dT%H:%M").replace(tzinfo=ZoneInfo(r.get("tz", prev_tz))).astimezone(timezone.utc)
    return datetime.strptime(f, "%Y-%m-%d").replace(tzinfo=ZoneInfo(prev_tz)).astimezone(timezone.utc)


def switches(cfg: dict | None = None) -> list[tuple[dict, datetime]]:
    """Each timeline row with the UTC moment it takes over."""
    out, tz = [], "America/New_York"
    for r in _rows(_cfg(cfg)):
        out.append((r, _start(r, tz)))
        tz = r.get("tz", tz)
    return out


def home_base(at: datetime, cfg: dict | None = None) -> dict:
    """The timeline row in force at `at`."""
    here: dict = {}
    for r, t in switches(cfg):
        if t <= at:
            here = r
        else:
            break
    return here


def town(row: dict) -> dict | None:
    """The home base's own town"""
    m = row.get("minute")
    if not m:
        return None
    slug = re.sub(r"[^a-z0-9]+", "-", str(m["place"]).lower()).strip("-")
    return {"id": slug[:40], "name": str(m["place"]), "lat": float(m["lat"]), "lon": float(m["lon"])}


def _trip(at: datetime, cfg: dict, root=None, past: bool = False) -> dict | None:
    from bb import plans
    try:
        reg = plans.read_registry(root)
    except Exception:     # a broken registry never breaks a briefing: the timeline stands
        return None
    t = at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for p in sorted(reg.values(), key=lambda x: str(x.get("start")), reverse=True):
        if (p.get("type") in cfg.get("trip_types", []) and p.get("status") in (("active", "ended") if past else ("active",)) and p.get("moves_base") is True
                and str(p.get("start")) <= t <= str(p.get("end")) and isinstance(p.get("place"), dict)):
            code = p["place"].get("code")
            zone = p.get("tz") if p.get("tz_fits", True) and p.get("tz") else home_base(at, cfg).get("tz", "America/New_York")
            return {"place": str(p["place"].get("name") or p.get("name") or "a trip"), "tz": zone,
                    "stations": [code] if code else [], "plan_id": p["id"], "source": "trip"}
    return None



def _z(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def changes(cfg: dict | None = None, root=None) -> list[dict]:
    """"""
    m = _cfg(cfg).get("manual") or {}
    f = Path(root or config.ROOT) / m["log_file"] if m.get("log_file") else None
    out = []
    for line in f.read_text().splitlines() if f and f.is_file() else []:
        try:
            x = json.loads(line)
            if x["op"] in ("set", "auto", "undo") and x["id"] and _utc(x["at_utc"]):
                out.append(x)
        except (ValueError, KeyError, TypeError):
            continue
    return sorted(out, key=lambda x: x["at_utc"])


def _booked(cfg: dict, root=None, trip_ends: bool = True) -> list[datetime]:
    """"""
    from bb import plans
    out = [t for _, t in switches(cfg)]
    try:
        reg = plans.read_registry(root)
    except Exception:  # noqa: BLE001 - a broken registry: the timeline's switches still count
        reg = {}
    for p in reg.values():
        ks = ["end"] if p.get("type") == "flight" else (["start", "end"] if trip_ends else ["start"]) \
            if p.get("type") in cfg.get("trip_types", []) and p.get("moves_base") is True else []
        for k in ks if p.get("status") == "active" else []:
            try:
                t = _utc(p[k])
                if k == "start" or p.get("type") == "flight" or (_trip(t, cfg, root) or {}).get("plan_id") == p["id"]:
                    out.append(t)
            except (KeyError, ValueError):
                continue
    return sorted(out)


def manual(when: datetime, cfg: dict | None = None, root=None) -> dict | None:
    """"""
    c = _cfg(cfg)
    ch = [x for x in changes(c, root) if _utc(x["at_utc"]) <= when]
    undone = {x.get("undoes") for x in ch if x["op"] == "undo"}
    last = next((x for x in reversed(ch) if x["op"] != "undo" and x["id"] not in undone), None)
    if not last or last["op"] != "set" or not isinstance(last.get("place"), dict):
        return None
    since = _utc(last["at_utc"])
    until = min([_utc(last["until"])] + [t for t in _booked(c, root, trip_ends=not last.get("named")) if t > since])
    return {**last["place"], "since": last["at_utc"], "until": _z(until), "named": bool(last.get("named")), "change_id": last["id"]} if when < until else None


def at(when: datetime, cfg: dict | None = None, root=None, trips: bool = True, past: bool = False) -> dict:
    """{place, tz, stations, source"""
    c = _cfg(cfg)
    if trips:
        try:
            m = manual(when, c, root)
        except Exception:  # noqa: BLE001
            m = None
        if m:
            return {"place": m["name"], "tz": m["tz"], "stations": list(m.get("stations") or []), "source": "manual",
                    "lat": m["lat"], "lon": m["lon"], "base": m.get("base"), "id": m["id"], "since": m["since"],
                    "town": next((town(r) for r in _rows(c) if m.get("base") and r["place"] == m["name"]), None),
                    "until": m["until"], "named": m["named"]}
        t = _trip(when, c, root, past)
        if t:
            return t
    h = home_base(when, c)
    return {"place": h.get("place", "unknown"), "tz": h.get("tz", "America/New_York"),
            "stations": list(h.get("stations", [])), "source": "home", "town": town(h)}


def tz(when: datetime, cfg: dict | None = None, root=None) -> str:
    return at(when, cfg=cfg, root=root)["tz"]


def stays(when: datetime, days: float | None = None, cfg: dict | None = None, root=None) -> list[dict]:
    """"""
    c = _cfg(cfg)
    end = when + timedelta(days=days) if days is not None else None
    m = manual(when, c, root) if c.get("manual") else None
    moves = {t for t in _booked(c, root) if t > when and (end is None or t <= end)} | ({_utc(m["until"])} if m else set())
    out: list[dict] = []
    for t in [when, *sorted(moves)]:
        look = t if t == when else t + timedelta(seconds=1)      # a trip still holds at its own last second
        x = at(look, cfg=c, root=root)
        pt = _point(x, home_base(look, c), root)
        s = {"from_utc": _z(t), "until_utc": None, "place": x["place"], "tz": x["tz"], "source": x["source"], "plan_id": x.get("plan_id"),
             "lat": round(pt[0], 4) if pt else None, "lon": round(pt[1], 4) if pt else None}
        if out and all(out[-1][k] == s[k] for k in ("place", "source", "plan_id", "lat", "lon")):
            continue
        if out:
            out[-1]["until_utc"] = s["from_utc"]
        out.append(s)
    return out


def town_on(day: str, got: list[dict]) -> dict:
    """The stay (from `stays`) that speaks for a local date"""
    a, b = config.load("whereabouts")["day_hours"]
    d, best, most = datetime.fromisoformat(day), got[0], timedelta(0)
    for s in got:
        z = ZoneInfo(s["tz"])
        lo, hi = d.replace(hour=a, tzinfo=z), d.replace(hour=b, tzinfo=z)
        end = _utc(s["until_utc"]) if s["until_utc"] else hi
        spent = min(hi, end) - max(lo, _utc(s["from_utc"]))
        if spent > most or (most == timedelta(0) and _utc(s["from_utc"]) < hi):
            best, most = s, max(spent, timedelta(0))
    return best


def away(spot: dict, when: datetime, days: int, near_km: float, cfg: dict | None = None, root=None) -> dict[str, str]:
    """{local date"""
    from bb import anyplace
    first = when.astimezone(ZoneInfo(tz(when, cfg, root))).date()
    midnight = datetime(first.year, first.month, first.day, tzinfo=ZoneInfo(tz(when, cfg, root)))
    got = stays(midnight, days + 1, cfg, root)

    def there(s: dict) -> bool:
        return s["lat"] is None or anyplace.km(s["lat"], s["lon"], spot["lat"], spot["lon"]) <= near_km
    out: dict[str, str] = {}
    for n in range(days + 1):
        d = first + timedelta(days=n)
        on = []
        for s in got:
            z = ZoneInfo(s["tz"])
            a, b = (datetime(x.year, x.month, x.day, tzinfo=z) for x in (d, d + timedelta(days=1)))
            if _utc(s["from_utc"]) < b and (s["until_utc"] is None or _utc(s["until_utc"]) > a):
                on.append(s)
        if on and not any(there(s) for s in on):
            out[d.isoformat()] = on[-1]["place"]
    return out


def describe(when: datetime, cfg: dict | None = None, root=None) -> str:
    """"""
    c = _cfg(cfg)
    rows = _rows(c)

    def day(t: datetime, zone: str) -> str:
        d = t.astimezone(ZoneInfo(zone))
        return f"{d:%a} {d.day} {d:%b}"
    got = stays(when, None, c, root)
    cur = home_base(when, c)
    bits, k = [], 0
    for k, s in enumerate(got):
        trip = s["source"] == "trip"
        if k and not trip and got[k - 1]["source"] != "trip":
            break                                    # a home-base move, said below
        bits.append((f"{'on ' if not k else ''}a trip to {s['place']}" if trip else f"in {s['place']}")
                    + (f" until {day(_utc(s['until_utc']) - timedelta(seconds=1), s['tz'])}" if trip and s["until_utc"] else ""))
        if not trip and not (k + 1 < len(got) and got[k + 1]["source"] == "trip"):
            break
        if not trip and k + 1 < len(got):            # home, with a trip to come: say when it starts
            bits[-1] += f" until {day(_utc(s['until_utc']), s['tz'])}"
    later = [r for r in (rows[rows.index(cur) + 1:] if cur in rows else [r for r, t in switches(c) if t > when])][:2]
    nxt = ", ".join(f"{r['place']} from {datetime.fromisoformat(str(r['from'])).day} {datetime.fromisoformat(str(r['from'])):%b}" for r in later)
    return ", then ".join(bits[:6]) + (f" ({nxt})" if nxt else "")


def _point(here: dict, row: dict, root=None) -> tuple[float, float] | None:
    """"""
    if here["source"] == "manual":
        if here.get("town"):
            return here["town"]["lat"], here["town"]["lon"]
        return float(here["lat"]), float(here["lon"])
    if here["source"] == "trip":
        from bb import plans
        try:
            p = plans.read_registry(root).get(here.get("plan_id")) or {}
        except Exception:
            p = {}
        pl = p.get("place") or {}
        if pl.get("lat") is not None:
            return float(pl["lat"]), float(pl["lon"])
    t = town(row)
    if t:
        return t["lat"], t["lon"]
    places = config.load("places")["places"]
    for st in here.get("stations") or []:
        if st in places:
            return float(places[st]["lat"]), float(places[st]["lon"])
    if row.get("lat") is not None:
        return float(row["lat"]), float(row["lon"])
    return None


def _flying(when: datetime, root=None) -> dict | None:
    from bb import plans
    try:
        reg = plans.read_registry(root)
    except Exception:
        return None
    t = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for p in reg.values():
        if p.get("type") == "flight" and p.get("status") == "active" and str(p.get("start")) <= t <= str(p.get("end")):
            dest = p.get("to") or p.get("place") or {}
            return {"plan_id": p["id"], "flight": p.get("flight_number"), "to": dest.get("name"),
                    "left_utc": p.get("start"), "lands_utc": p.get("end"), "lat": dest.get("lat"), "lon": dest.get("lon")}
    return None


def _automatic(when: datetime, cfg: dict, root=None) -> dict:
    """"""
    return at(when, {**cfg, "manual": {}}, root)


def _next_move(when: datetime, cfg: dict, root=None) -> dict | None:
    """The next change of place"""
    from bb import plans
    t = when.astimezone(timezone.utc)
    cands = [{"what": "move", "place": r["place"], "at_utc": s.strftime("%Y-%m-%dT%H:%M:%SZ")}
             for r, s in switches(cfg) if s > t]
    try:
        reg = plans.read_registry(root)
    except Exception:
        reg = {}
    ts = t.strftime("%Y-%m-%dT%H:%M:%SZ")
    for p in reg.values():
        if p.get("status") != "active" or str(p.get("start")) <= ts:
            continue
        if p.get("type") == "flight":
            dest = (p.get("to") or p.get("place") or {}).get("name")
            cands.append({"what": "flight", "place": dest, "at_utc": p["start"], "flight": p.get("flight_number")})
        elif p.get("type") in cfg.get("trip_types", []) and p.get("moves_base") is True:
            cands.append({"what": "trip", "place": (p.get("place") or {}).get("name"), "at_utc": p["start"]})
    cands.sort(key=lambda c: c["at_utc"])
    return cands[0] if cands else None


def here(when: datetime, cfg: dict | None = None, root=None) -> dict:
    """"""
    from zoneinfo import ZoneInfo
    from bb import sun
    c = _cfg(cfg)
    base = at(when, c, root)
    row = home_base(when, c)
    out = {"place": base["place"], "tz": base["tz"], "source": base["source"], "plan_id": base.get("plan_id"),
           "line": describe(when, c, root), "flight": None}
    if base["source"] == "manual":
        out["until"] = base["until"]
    if c.get("manual"):
        auto = _automatic(when, c, root)
        out["changed_utc"] = max((x["at_utc"] for x in changes(c, root) if _utc(x["at_utc"]) <= when), default=None)
        out["auto"] = {k: auto[k] for k in ("place", "tz", "source")}
        out["still"] = base["source"] == "manual" and not base["named"] and auto["place"] != base["place"] \
            and when - _utc(base["since"]) >= timedelta(hours=float(c["manual"]["ask_after_h"]))
    pt = _point(base, row, root)
    fl = _flying(when, root)
    if fl and not (base["source"] == "manual" and base["since"] > str(fl["left_utc"])):
        out.update(source="flight", flight=fl, place=f"in the air to {fl['to']}", plan_id=fl["plan_id"])
        if fl.get("lat") is not None:
            pt = (float(fl["lat"]), float(fl["lon"]))
    zone = ZoneInfo(out["tz"])
    out["local_time"] = when.astimezone(zone).strftime("%Y-%m-%dT%H:%M")
    out["lat"], out["lon"] = (round(pt[0], 3), round(pt[1], 3)) if pt else (None, None)
    out["sun"] = sun.summary(pt[0], pt[1], when, zone) if pt else None
    out["next"] = _next_move(when, c, root)
    out["stays"] = stays(when, float(config.load("whereabouts")["stays_days"]), c, root)      # the town of each coming day, for the app
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.whereabouts", description=__doc__.splitlines()[0])
    ap.add_argument("--at")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    when = (datetime.strptime(a.at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if a.at
            else datetime.now(timezone.utc))
    print(json.dumps(here(when), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
