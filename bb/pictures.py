"""Three pictures, all drawn by the page from what this module writes:

- **Chance over time**: `history` on a watch card and on a plan (`bb.wants` series). Each point is the number the card
  showed after that check, kept only when it changed. A stretch in which the chance wasn't tracked breaks the line.
- **How far the models disagree**: `days[].models` on the hours card. Each ensemble's day as ten real members at even
  ranks (Google's WeatherNext too, which is shown and counted in nothing: config `beside`), beside the single runs, so ten dots a model show what each one thinks could happen.
- **Hour by hour**: `steps` on the hours card, at the ensembles' own three-hour output times (nothing in between is
  filled in), with the middle and the range of the raw models (eight futures in ten; not a promise about the weather); `hourly` is HRRR's own hours for two days.

    python -m bb.pictures place "Aspen, CO"
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from bb import cards, config, modelcheck

UTC = timezone.utc
SNOW = ("snow", "snow_major")
# a watch case's hazard -> the day quantity its picture shows
QUANTITY = {"snow": "snow_m", "snow_major": "snow_m", "wind": "gust_ms", "rain": "precip_m", "cold": "low_k"}
DAY_KEYS = ("high_k", "low_k", "precip_m", "snow_m", "gust_ms")


def settings() -> dict:
    return config.load("pictures")


def _t(s: str) -> datetime:
    return cards.parse_utc(s, "time")


# ----- hour by hour, and what each model says -----------------------------------------------------------------------

def _q(xs: list[float], q: float) -> float:
    """The value at that rank among the pooled members: always one member's own number."""
    s = sorted(xs)
    return s[min(len(s) - 1, int(q * len(s)))]


def _range(xs: list[float]) -> list[float]:
    return [_q(xs, 0.1), _q(xs, 0.5), _q(xs, 0.9)]


def pooled_steps(ens: dict[str, dict]) -> list[list]:
    """[[valid_utc, [t10, t50, t90] K, [g10, g50, g90] m/s, cloud %, share wet, share snowing], ...] where every
    ensemble in `ens` has an output time. Each brings the same number of members, so each counts one equal share.
    An ensemble whose snow couldn't be read is left out of the snowing share; an hour with no such share at all is left out."""
    by = {m: {s[0]: s for s in p["steps"]} for m, p in ens.items()}
    common = set.intersection(*(set(b) for b in by.values())) if by else set()
    out = []
    for t in sorted(common):
        rows = [b[t] for b in by.values()]
        snowing = [r[6] for r in rows if r[6] is not None]
        if not snowing:
            continue
        gusts = [g for r in rows for g in r[3] or []]
        clouds = [r[4] for r in rows if r[4] is not None]
        out.append([t, _range([x for r in rows for x in r[2]]), _range(gusts) if gusts else None,
                    round(sum(clouds) / len(clouds)) if clouds else None,
                    round(sum(r[5] for r in rows) / len(rows), 3), round(sum(snowing) / len(snowing), 3)])
    return out


def _days(recs: dict[str, dict], today: str) -> list[dict]:
    """[{date, partial, models: {id: {quantity: [ten members] | one value}}}]: whole days, and today as far as it goes."""
    out: dict[str, dict] = {}
    for m, p in recs.items():
        for d in p.get("days") or []:
            if d["date"] < today or (d.get("partial") and d["date"] != today):
                continue
            got = d.get("fan") or {k: d[k] for k in DAY_KEYS if isinstance(d.get(k), (int, float))}
            if got:
                row = out.setdefault(d["date"], {"date": d["date"], "models": {}})
                row["models"][m] = got
                row["partial"] = row.get("partial", False) or bool(d.get("partial"))
    return [out[k] for k in sorted(out)]


def payload(place: dict, recs: dict[str, dict], now: datetime) -> dict | None:
    """The hours card's payload. `recs`: {model: {"run_utc", "place": that place's part of the record}}."""
    c = settings()
    fresh = {m: r for m, r in recs.items() if now - _t(r["run_utc"]) <= timedelta(hours=float(c["max_run_age_h"]))}
    ens = {e["id"]: fresh[e["id"]]["place"] for e in c["ensembles"] if (fresh.get(e["id"]) or {}).get("place", {}).get("steps")}
    if len(ens) < int(c["min_ensembles"]):
        return None
    steps = pooled_steps(ens)
    if not steps:
        return None
    tz = place.get("tz") or "America/New_York"
    side = {b["id"]: b for b in c["beside"] if (fresh.get(b["id"]) or {}).get("place", {}).get("steps")}
    names = {x["id"]: x["label"] for x in c["ensembles"] + c["beside"] + c["singles"]}
    single = {s["id"]: fresh[s["id"]]["place"] for s in c["singles"] if s["id"] in fresh}
    hr = next((r for r in [recs.get("hrrr_long")] if r and r["place"].get("hourly")
               and now - _t(r["run_utc"]) <= timedelta(hours=float(c["hourly_max_age_h"]))), None)
    return {"kind": "hours", "place": place["id"], "name": place.get("name") or "", "lat": place["lat"], "lon": place["lon"], "tz": tz,
            "steps": steps, "hourly": {"run_utc": hr["run_utc"], "rows": hr["place"]["hourly"]} if hr else None,
            "days": _days(ens | {m: fresh[m]["place"] for m in side} | single, now.astimezone(ZoneInfo(tz)).date().isoformat()),
            "models": [{"id": m, "label": names[m], "run_utc": fresh[m]["run_utc"], "ensemble": m in ens or m in side}
                       | ({"beside": True, "every_h": side[m]["every_h"], "lacks": side[m]["lacks"]} if m in side else {})
                       for m in names if m in ens or m in side or m in single]}


def _card(p: dict, now: datetime, slot: str, version: str | None = None, hide_h: float | None = None) -> dict:
    if hide_h:
        p = dict(p, hide_after_utc=cards.utc_text(now + timedelta(hours=hide_h)))
    return cards.validate_card({
        "card_id": f"now/{p['place']}/hours", "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(hours=26)), "desk_version": version or cards.desk_version(),
        "writer": slot, "model_runs": [{"model": m["id"], "cycle_utc": m["run_utc"]} for m in p["models"]], "payload": p})


def build(places: list[dict], now: datetime, slot: str, root: Path | None = None, version: str | None = None) -> list[dict]:
    """One hours card for each place the ensembles have been pulled for."""
    root = root or config.ROOT
    c = settings()
    lines = {m["id"]: modelcheck.records(root, m["id"]) for m in c["ensembles"] + c["beside"] + c["singles"]}
    own_hours = modelcheck.records(root, "hrrr_hours")
    out = []
    for p in places:
        if p.get("lat") is None:
            continue
        recs = {}
        for r in reversed(own_hours):            # NOAA's own HRRR hours first; Open-Meteo's copy only without them
            pl = next((x for x in r.get("places") or [] if x.get("id") == p["id"] and x.get("hourly")), None)
            if pl and now - _t(r["run_utc"]) <= timedelta(hours=float(c["hourly_max_age_h"])):
                recs["hrrr_long"] = {"run_utc": r["run_utc"], "place": pl}
                break
        for m, rs in lines.items():
            for r in reversed(rs):
                pl = next((x for x in r.get("places") or [] if x.get("id") == p["id"] and x.get("days")), None)
                if pl and m not in recs:
                    recs[m] = {"run_utc": r["run_utc"], "place": pl}
                if pl and m == "hrrr" and pl.get("hourly"):
                    recs.setdefault("hrrr_long", {"run_utc": r["run_utc"], "place": pl})
                    break
                if m in recs and m != "hrrr":
                    break
        got = payload(p, recs, now)
        if got:
            out.append(_card(got, now, slot, version))
    return out


def write_files(built: list[dict], root: Path | None = None) -> list[dict]:
    """[{doc_id, file_path}]: each hours card in its own file. A run writes it to the app from the file (the
    tool's `file_path`), so a few hundred numbers are never read or retyped by an agent."""
    root = root or config.ROOT
    out = []
    for c in built:
        did = cards.doc_id(c["card_id"])
        p = root / "out" / "charts" / f"{did.replace('~', '_')}.json"
        cards.write_json(p, cards.validate_card(c))
        out.append({"doc_id": did, "file_path": str(p)})
    cards.write_json(root / "out" / "charts.json", out)       # what `python -m bb.appdb calls` reads
    return out


def runs_of(card: dict) -> str:
    """The model runs a chart is drawn from: it is written again only when one of them changes."""
    h = card["payload"]["hourly"]
    return " ".join(f"{m['model']}@{m['cycle_utc']}" for m in card["model_runs"] if m["model"] != "hrrr") + (f" hours@{h['run_utc']}" if h else "")



def spot_id(lat: float, lon: float) -> str:
    """"at-3919n10682w": one id for one spot, to a hundredth of a degree."""
    a, b = int(abs(lat) * 100 + 0.5), int(abs(lon) * 100 + 0.5)
    return f"at-{a}{'n' if lat >= 0 else 's'}{b}{'e' if lon >= 0 else 'w'}"


def find(text: str, get=None) -> dict:
    """"""
    town, *parts = [x.strip() for x in text.split(",") if x.strip()] or [""]
    get = get or modelcheck._get
    try:
        rows = json.loads(get(settings()["find_url"].format(name=quote(town))).decode()).get("results") or []
    except (OSError, ValueError, AttributeError) as exc:
        raise ValueError("the place list didn't answer; try again in a minute") from exc
    states = config.load("pictures")["states"]
    short_for = settings()["short_for"]
    rows = [r for r in rows if isinstance(r.get("latitude"), (int, float)) and isinstance(r.get("longitude"), (int, float)) and r.get("timezone")]
    for part in parts:
        said = {part.lower(), short_for.get(part.upper(), part).lower()}
        is_in = [{str(r.get(k, "")).lower() for k in ("admin1", "country", "country_code")} for r in rows]
        state = states.get(part.upper(), "").lower()      # "CA" is California first, Canada only when nothing there fits
        rows = [r for r, x in zip(rows, is_in) if state in x] if state and any(state in x for x in is_in) else \
            [r for r, x in zip(rows, is_in) if said & x]
    if not rows:
        raise ValueError(f"no town called {text.strip()} on the place list; "
                         + ("try the full name of its state or country" if parts else "check the spelling, or add its state or country"))
    r = rows[0]
    where = r.get("admin1") if r.get("country_code") == "US" else r.get("country")
    short = {v: k for k, v in states.items()}.get(where, where)
    return {"name": f"{r['name']}, {short}" if short else r["name"], "lat": round(r["latitude"], 4), "lon": round(r["longitude"], 4), "tz": r["timezone"]}


def asked(name: str, lat: float, lon: float, tz: str, now: datetime, slot: str, get=None, version: str | None = None) -> dict:
    """The hours card for any point, pulled now. Raises ValueError when there isn't enough for a picture."""
    from bb import watch
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("that isn't a place on the map")
    try:
        ZoneInfo(tz)
    except (KeyError, ValueError, OSError) as exc:
        raise ValueError("that time zone isn't one Bluebird knows") from exc
    get = get or modelcheck._get
    cfg, c = modelcheck.settings(), settings()
    p = {"id": spot_id(lat, lon), "name": name, "lat": lat, "lon": lon, "tz": tz}
    recs, limited = {}, False
    for m in [e["id"] for e in c["ensembles"] + c["beside"]] + (["hrrr"] if watch._in_box(lat, lon) else []):
        spec = cfg["models"][m]
        try:
            got = modelcheck.pull_open_meteo(spec, [p], now, get, cfg, ens=spec["via"] == "open_meteo_ens")
        except Exception as e:  # noqa: BLE001 - one model missing still leaves a picture
            print(f"{m}: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
            limited = limited or "429" in str(e)
            continue
        if "gap" in got or "gap" in got["places"][0]:
            continue
        recs[m] = {"run_utc": cards.utc_text(got["run"]), "place": got["places"][0]}
    if "hrrr" in recs:
        recs["hrrr_long"] = recs["hrrr"]
    if not (recs.get("hrrr_long") or {"place": {}})["place"].get("hourly") and watch._in_box(lat, lon) and payload(p, recs, now):
        try:                                   # Open-Meteo gave no hours: NOAA's own files, about 25 s
            got = modelcheck.pull_noaa_hours(cfg["models"]["hrrr_hours"], [p], now, get)
            if "gap" not in got:
                recs["hrrr_long"] = {"run_utc": cards.utc_text(got["run"]), "place": got["places"][0]}
        except Exception as e:  # noqa: BLE001 - the chart stands without its hourly line
            print(f"hrrr_hours: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
    out = payload(p, recs, now)
    if out is None and limited:            # Open-Meteo's free daily count starts again at 00Z
        reset = datetime.combine((now + timedelta(days=1)).date(), datetime.min.time(), UTC).astimezone(ZoneInfo("America/New_York"))
        raise ValueError(f"the free forecast service has reached its limit for the day; ask again after {reset:%-I} pm ET")
    if out is None:
        raise ValueError("the forecast service didn't answer for enough models; try again in a while")
    return _card(out, now, slot, version, hide_h=float(c["asked_hide_h"]))


# ----- chance over time -----------------------------------------------------------------------------------------------

def squeeze(points: list[tuple[str, float | None]], nd: int = 3) -> list[list]:
    """[[at_utc, p], ...] kept only where the chance changed; [at, null] where it stopped being tracked for `gap_h`."""
    gap = timedelta(hours=float(settings()["gap_h"]))
    out: list[list] = []
    seen = None                                  # the last time there was a number
    for at, p in points:
        if p is None:
            continue
        if seen and _t(at) - _t(seen) > gap:
            out.append([seen, None])
        p = round(p, nd)
        if not out or out[-1][1] != p:
            out.append([at, p])
        seen = at
    return out


def case_chance(c: dict, rec: dict) -> float | None:
    """The chance this case's card would show from that record, for the same days and hazard."""
    from bb import planpush
    if c.get("storm"):          # the whole storm's rain: only the records that worked it out for the same days
        same = next((x["storm"] for x in rec.get("cards") or [] if x.get("storm") and x["place"] == c["place"]
                     and all(x["storm"][k] == c["storm"][k] for k in ("start_utc", "end_utc"))), None)
        if not same:
            return None
        used, k = c["storm"].get("used") or [], str(same["odds"][0]["m"])        # today's models throughout, so a change of models isn't drawn as a change of forecast
        return round(sum(same["votes"][f][k] for f in used) / len(used), 4) if used and all(f in same["votes"] for f in used) else same["odds"][0]["p"]
    if c["group"] in SNOW:
        return planpush.snow_number(dict(c, rest_of_day=False, p_max=None), rec)
    ps = [w["p"] for w in rec.get("wires") or [] if w.get("place") == c["place"] and w.get("group") == c["group"]
          and c["first"] <= str(w.get("date")) <= c["last"] and w.get("p") is not None]
    return max(ps) if ps else None


def event_line(group: str, place: str) -> float | None:
    """The amount (SI) the case's chance is about: an inch of snow, a 45 mph gust. None when it has no single amount."""
    hz = config.load("tripwires")["hazards"].get(group) or {}
    if group in SNOW:
        return hz["event_m"].get(place, hz["event_m"].get("krdu"))
    return next((hz[k] for k in ("event_gust_ms", "event_min_k", "event_24h_m") if k in hz), None)


def _peak(c: dict, rec: dict) -> str:
    """The day the case's number is about: the day with its highest chance."""
    if own := _snow_row(c, rec):
        return own["date"]
    rows = [(w["p"], w["date"]) for w in rec.get("wires") or [] if w.get("place") == c["place"] and w.get("group") == c["group"]
            and c["first"] <= str(w.get("date")) <= c["last"] and w.get("p") is not None]
    return max(rows, key=lambda x: (x[0], [-ord(ch) for ch in x[1]]))[1] if rows else c["first"]


def _snow_row(c: dict, rec: dict) -> dict | None:
    """The day-by-day row a snow card's number comes from (planpush.snow_number), or None when it isn't from one."""
    from bb import planpush
    if planpush.snow_number(c, rec) is None:
        return None
    k = "snow_lo" if c["group"] == "snow" else "snow_hi"
    rows = [r for r in rec.get("trip_days") or [] if r.get("place") == c["place"] and c["first"] <= str(r.get("date")) <= c["last"]
            and r.get(k) is not None]
    return max(rows, key=lambda r: (r[k], [-ord(ch) for ch in r["date"]])) if rows else None


def whose(c: dict, rec: dict) -> str | None:
    """Whose number the card shows: "nbm", "gefs", "ensembles", "ensembles+nbm", or None when that isn't recorded."""
    if own := _snow_row(c, rec):
        return own["basis"] if str(own.get("basis") or "").startswith("ensembles") else None
    return c.get("source")


def case(c: dict, rec: dict, recs: list[dict]) -> dict:
    """A watch card's `picture`: {place, group, date, days, quantity, line, whose, history}."""
    past = [r for r in recs if r.get("at_utc") and r["at_utc"] < rec["at_utc"] and not r.get("keepalive")] + [rec]
    if c.get("storm"):          # the number is the whole storm's, the models' rows are its wettest day: nothing compares the two
        return {"place": c["place"], "group": "rain_storm", "date": _peak(c, rec), "days": 1, "whose": None, "quantity": QUANTITY.get(c["group"]),
                "line": event_line(c["group"], c["place"]), "history": squeeze([(r["at_utc"], case_chance(c, r)) for r in past])}
    return {"place": c["place"], "group": c["group"], "date": _peak(c, rec), "days": (date.fromisoformat(c["last"]) - date.fromisoformat(c["first"])).days + 1,
            "whose": whose(c, rec), "quantity": QUANTITY.get(c["group"]),
            "line": event_line(c["group"], c["place"]),
            "history": squeeze([(r["at_utc"], case_chance(c, r)) for r in past])}


def attach(built: list[dict], rec: dict, now: datetime, root: Path | None = None) -> None:
    """Add each open case's picture to its watch card."""
    from bb import wants
    by = {f"now/{c['id']}/watch": c for c in rec.get("cards") or []}
    mine = [b for b in built if b["card_id"] in by]
    recs = wants.records(root or config.ROOT, now) if mine else []
    for b in mine:
        b["payload"]["picture"] = case(by[b["card_id"]], rec, recs)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.pictures", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("place", help="the hours card for any town, printed").add_argument("name")
    x = ap.parse_args(argv)
    p = find(x.name)
    print(json.dumps(asked(p["name"], p["lat"], p["lon"], p["tz"], datetime.now(UTC).replace(microsecond=0), "cli")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
