"""The hourly screen looks after a plan near a home station with that station's odds, so the app held no forecast for the town
itself and an instant answer offered the airport's. Card `now/at-<lat><lon>/local` is the forecast at the town's own point:
the National Weather Service's words for its 2.5 km square and its alerts; outside the US (or when the Weather Service
doesn't answer) the three ensembles at the point, day by day.

Reference only: nothing here opens a case, pushes, or feeds a chance.

    python -m bb.localcast "Aspen, CO"
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from bb import cards, config, engine, nwsapi, pictures, render, units
from bb.anyplace import km

PLAIN = None          # tests set a fake: fn(place, now) -> str; None = `plainwx.words`
FETCH = None          # tests set a fake: fn(place, now) -> payload; None = `fetch`


def settings() -> dict:
    return config.load("localcast")


def near(key: str) -> float:
    return float(config.load("near")[key])


def _t(s) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def _chance(x: dict) -> str | None:
    """The chance as the Weather Service words it ("Chance of precipitation is 40%"), else its own whole percent."""
    m = re.search(r"Chance of precipitation is (\d+)%", x.get("detailed") or "")
    if m:
        return m[1] + "%"
    return None if x.get("pop") is None else f"{round(100 * x['pop'])}%"


def _nws(p: dict, now: datetime, session=None) -> dict:
    fc = nwsapi.forecast(nwsapi.points(p["lat"], p["lon"], session)["forecast_url"], session)
    rows = engine.periods(fc["periods"], p["lat"], p["lon"], now)
    periods = [{"name": x["name"], "start_utc": cards.utc_text(_t(x["start"])), "end_utc": cards.utc_text(_t(x["end"])),
                "high_k" if x["daytime"] else "low_k": x["temperature_k"], "chance": _chance(x), "short": x["short"],
                "words": x["detailed"]} for x in rows if _t(x["end"]) > now]
    if not periods:
        raise nwsapi.NwsError("forecast: every period is over")
    try:
        alerts = [{"event": a["event"], "headline": a["headline"]} for a in nwsapi.alerts(p["lat"], p["lon"], session)]
    except Exception:  # noqa: BLE001 - the forecast still stands; null says the alerts weren't read
        alerts = None
    whose = "Bluebird's own code and the National Weather Service" if any(x.get("engine") for x in rows) else "National Weather Service"
    return {"source": whose, "forecast_utc": cards.utc_text(_t(fc["updated"] or fc["generated"])),
            "periods": periods, "alerts": alerts}


def _f(k: float) -> int:
    return round(units.from_si(k, "temperature", "degF"))


def from_hours(h: dict) -> dict:
    """The same shape from the ensembles' days (a bb.pictures hours payload): each value is a member's own number."""
    c = settings()
    ens = {m["id"] for m in h["models"] if m["ensemble"] and not m.get("beside")}
    out = []
    for d in h["days"]:
        fans = [v for m, v in d["models"].items() if m in ens]
        pool = {k: [x for f in fans for x in f.get(k) or []] for k in pictures.DAY_KEYS}
        if not pool["high_k"] or not pool["low_k"]:
            continue
        hi, lo = pictures._range(pool["high_k"]), pictures._range(pool["low_k"])

        def share(key: str, line: float) -> str | None:
            return f"{render.display_pct(sum(x >= line for x in pool[key]) / len(pool[key]))}%" if pool[key] else None
        wet, snow = share("precip_m", c["wet_m"]), share("snow_m", c["snow_m"])
        words = f"High about {_f(hi[1])}°F ({_f(hi[0])} to {_f(hi[2])}), low about {_f(lo[1])}°F ({_f(lo[0])} to {_f(lo[2])})."
        words += f" Rain or snow in {wet} of the models' futures." if wet else ""
        words += f" Snow of a tenth of an inch or more in {snow}." if snow else ""
        if pool["gust_ms"]:
            words += f" Strongest gust about {round(units.from_si(pictures._range(pool['gust_ms'])[1], 'speed', 'mph'))} mph."
        day = date.fromisoformat(d["date"])
        out.append({"name": ("Rest of " if d.get("partial") else "") + f"{day:%a} {day.day} {day:%b}", "date": d["date"],
                    "high_k": hi[1], "low_k": lo[1], "chance": wet, "short": None, "words": words})
    if not out:
        raise ValueError("the models had nothing for that place")
    return {"source": "computer models", "forecast_utc": max(m["run_utc"] for m in h["models"]), "periods": out, "alerts": None}


def fetch(p: dict, now: datetime, session=None, get=None, models: bool = True) -> dict:
    """The card's payload for a place {name, lat, lon, tz?}. Raises ValueError when nothing answered."""
    from bb import anyplace, watch
    base = {"kind": "local", "place": pictures.spot_id(p["lat"], p["lon"]), "name": p["name"], "lat": p["lat"], "lon": p["lon"]}
    if p.get("station"):
        base["station"] = True             # an airport: the page never shows it as a town's forecast
    if watch._in_box(p["lat"], p["lon"]):
        try:
            return base | _nws(p, now, session)
        except Exception as e:  # noqa: BLE001 - near a border, or the service is down: the models know every point
            print(f"the weather service had no forecast for a place: {type(e).__name__}", file=sys.stderr)      # not which: this also runs for other people's towns
    if not models:
        raise ValueError(f"the Weather Service has no forecast for {p['name']} right now")
    c = pictures.asked(p["name"], p["lat"], p["lon"], p.get("tz") or anyplace.DEFAULT_TZ, now, "local", get)
    return base | from_hours(c["payload"])


def _plain(p: dict, now: datetime, until: float | None = None) -> dict:
    """{plain: sun, clouds, humidity, fog, tides, what really happened and so on, in words} for the chat; nothing when it can't be had."""
    from bb import plainwx
    if until is not None and time.monotonic() > until:
        return {}
    try:
        return {"plain": (PLAIN or plainwx.words)(p, now)[:6000]}
    except Exception as e:  # noqa: BLE001 - the forecast itself still goes out
        print(f"more about {p['name']}: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
        return {}


def card(p: dict, now: datetime, writer: str, version: str | None = None, hide_h: float | None = None, plain_until: float | None = None, **kw) -> dict:
    got = (FETCH or fetch)(p, now, **kw)
    got = dict(got, **_plain(p | {"name": got["name"]}, now, plain_until)) if FETCH is None or PLAIN else got
    if hide_h:
        got = dict(got, hide_after_utc=cards.utc_text(now + timedelta(hours=hide_h)))
    return cards.validate_card({
        "card_id": f"now/{got['place']}/local", "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(hours=6)), "desk_version": version or cards.desk_version(),
        "writer": writer, "model_runs": [], "payload": got})


def text(c: dict) -> str:
    """The card in plain lines, for the desk to read; every number in it is the source's or code's."""
    p = c["payload"]
    lines = [f"{p['name']}'s own forecast ({p['source']}, {p['forecast_utc']}):"]
    lines += [f"- {x['name']}: {x['words']}" + (f" (chance of rain or snow {x['chance']})" if x.get("chance") else "") for x in p["periods"]]
    if p["alerts"] is None:
        lines.append("Official alerts weren't read.")
    else:
        lines += [f"- In effect: {a['headline']}" for a in p["alerts"]] or ["No official alerts in effect."]
    return "\n".join(lines)


# ----- the places kept ready every hour -------------------------------------------------------------------------------

def _airport(p: dict) -> str | None:
    """The config/places.yaml key of the airport station a point is (not merely near: a town can be close to one)."""
    return next((k for k, q in config.load("places")["places"].items() if q.get("asos") and km(p["lat"], p["lon"], q["lat"], q["lon"]) <= near("airport_point_km")), None)


def _own(p: dict) -> dict:
    """"""
    k = _airport(p)
    if k is None:
        return {f: p[f] for f in ("name", "lat", "lon")}
    t = settings()["towns"].get(k)
    if t and p["name"].split(",")[0].split("(")[0].strip().lower() == t["name"].split(",")[0].split("(")[0].strip().lower():
        return {f: t[f] for f in ("name", "lat", "lon")}
    return {f: p[f] for f in ("name", "lat", "lon")} | {"station": True}


def places(now: datetime, root: Path | None = None) -> list[dict]:
    """"""
    from bb import plans, watch, watchspots, whereabouts
    c, got = settings(), []
    try:
        here = whereabouts.here(now, root=root)
        got.append({"name": here["place"], "lat": here.get("lat"), "lon": here.get("lon")})
    except Exception as e:  # noqa: BLE001 - one unreadable list never hides the others
        print(f"local forecasts, where he is: {type(e).__name__}", file=sys.stderr)
    try:
        end = now + timedelta(days=float(c["horizon_days"]))
        got += [w for w in plans.watch_places(now, root) if _t(w["start"]) <= end]
    except Exception as e:  # noqa: BLE001
        print(f"local forecasts, plans: {type(e).__name__}", file=sys.stderr)
    got += watchspots.active(root) + [config.place(k) for k in c["always"]] + list(c["towns"].values())
    out: list[dict] = []
    for p in got:
        if p.get("lat") is None or not watch._in_box(p["lat"], p["lon"]):
            continue
        p = _own(p)
        if all(km(p["lat"], p["lon"], q["lat"], q["lon"]) > near("same_spot_km") for q in out):
            out.append(p)
    return out[:int(c["max_places"])]


def build(now: datetime, writer: str, root: Path | None = None, version: str | None = None, only: list[dict] | None = None) -> list[dict]:
    """A card for each of `places` (only those at one of `only`, when given). One that doesn't answer waits an hour."""
    from concurrent.futures import ThreadPoolExecutor

    until = time.monotonic() + float(settings()["plain_s"])

    def one(p: dict) -> dict | None:
        try:
            return card(p, now, writer, version, plain_until=until, models=False)
        except Exception as e:  # noqa: BLE001
            print(f"local forecast for {p['name']}: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
            return None
    want = [p for p in places(now, root) if only is None or any(km(p["lat"], p["lon"], q["lat"], q["lon"]) <= near("same_spot_km") for q in only)]
    with ThreadPoolExecutor(4) as pool:
        return [c for c in pool.map(one, want) if c]



def spot(name: str, lat=None, lon=None, find=None, where=None) -> dict:
    """"""
    from bb import chatcast
    name = " ".join(str(name or "").split())[:60]
    if not name:
        raise ValueError("name the place")
    look = find or pictures.find
    try:
        p = {"name": name, "lat": round(float(lat), 4), "lon": round(float(lon), 4)}
        if not (-90 <= p["lat"] <= 90 and -180 <= p["lon"] <= 180):
            raise ValueError
        p["name"] = chatcast.checked({"place": name, "lat": p["lat"], "lon": p["lon"]}, where)["place"]
        from bb import watch
        if watch._in_box(p["lat"], p["lon"]):
            return p
    except (TypeError, ValueError):
        p = None
    try:
        return look(name)                      # abroad the time zone matters: a day is the town's own day
    except ValueError:
        if p:
            return p
        raise


def saved(rid: str, root: Path | None = None) -> list[dict]:
    """The forecasts this request fetched, to go to the app with its answer."""
    d = (root or config.ROOT) / "out" / "req" / rid / "local"
    return [json.loads(f.read_text()) for f in sorted(d.glob("*.json"))] if d.is_dir() else []


def ask(run: str, rid: str, name: str, lat=None, lon=None, now: datetime | None = None, root: Path | None = None) -> dict:
    """Fetch the town's forecast for a request: {ok, name, text} with the card kept for the reply, or {ok: False, error}."""
    now = now or datetime.now(timezone.utc)
    try:
        p = spot(name, lat, lon)
        c = card(p | _own(p), now, run, hide_h=float(settings()["hide_h"]))
    except Exception as e:  # noqa: BLE001 - said in the answer, never a run that dies
        return {"ok": False, "error": f"no forecast for {name}: {str(e)[:200] or type(e).__name__}"}
    cards.write_json((root or config.ROOT) / "out" / "req" / rid / "local" / f"{c['payload']['place']}.json", c)
    return {"ok": True, "name": c["payload"]["name"], "text": text(c)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.localcast", description=__doc__.splitlines()[0])
    ap.add_argument("name")
    x = ap.parse_args(argv)
    print(text(card(spot(x.name), datetime.now(timezone.utc).replace(microsecond=0), "cli")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
