"""The daily scoreboard (step 4 P1 segment 2): who was closest on highs, lows, rain and snow, day after day.

    python -m bb.dayscore truth --run RUN      (look up the days that are over; append them)
    python -m bb.dayscore show                 (the summary, as JSON)
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from bb import config, grib, ledger, modelcheck, obs, officialread, outcomes, units

ENSEMBLES = ("ecmwf", "gefs_om", "geps", "wn2")
VARS = ("high", "low", "rain", "snow")
BOOT = {"n": 2000, "seed": 61}


def cfg() -> dict:
    return config.load("dayscore")


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def zone(place: dict) -> ZoneInfo:
    known = config.load("places")["places"].get(place.get("code") or place["id"]) or {}
    return ZoneInfo(place.get("tz") or known.get("tz") or cfg()["tz"])


def _local(d: date, hour: int, tz: ZoneInfo) -> datetime:
    return datetime(d.year, d.month, d.day, hour, tzinfo=tz).astimezone(timezone.utc)


def hours_of(var: str, d: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """The daytime high's or overnight low's own hours for the day it belongs to."""
    a, b = cfg()[f"{var}_hours"]
    return _local(d - timedelta(days=1) if var == "low" else d, a, tz), _local(d, b, tz)


# ----- what happened -------------------------------------------------------------------------------
def _extreme(rows: list[dict], a: datetime, b: datetime, pick) -> float | None:
    """The window's extreme, or None when the airport was silent for too much of it."""
    inside = [r for r in rows if a <= r["t"] <= b and r["temp_k"] is not None]
    seen = {r["t"].replace(minute=0, second=0) for r in inside}
    if len(seen) < cfg()["min_hour_share"] * (b - a).total_seconds() / 3600:
        return None
    return round(pick(r["temp_k"] for r in inside), 3)


def _rain(rows: list[dict], a: datetime, b: datetime) -> float | None:
    """The routine hourly totals ending in (a, b]; a report a few minutes before the hour stands for that hour."""
    got = [r for r in outcomes.routine_reports(rows) if a < r["t"] + timedelta(minutes=15) <= b + timedelta(minutes=15)]
    if len(got) < cfg()["min_hour_share"] * (b - a).total_seconds() / 3600:
        return None
    return round(sum(r["precip_m"] for r in got), 6)


def truth_row(place: dict, d: date, rows: list[dict], official: dict, snow: dict) -> dict:
    """One place-day. `official`: {iso date: {high, low}} and `snow`: {date: m}, the station's climate-day records."""
    tz = zone(place)
    out = {}
    midnight = datetime(d.year, d.month, d.day, tzinfo=timezone.utc) + outcomes.LST      # the climate day
    cal = (midnight, midnight + timedelta(days=1))
    for var, pick in (("high", max), ("low", min)):
        own, whole = _extreme(rows, *hours_of(var, d, tz), pick), _extreme(rows, *cal, pick)
        day = (official.get(d.isoformat()) or {}).get(var)
        # hourly reports miss the true peak by a little; the official figure is that peak when both fall in the same hours
        out[f"{var}_k"] = day if day is not None and own is not None and own == whole else own
        out[f"{var}_cal_k"] = day if day is not None else whole
    a, b = officialread.day_window(d)
    out["rain_m"], out["rain_cal_m"] = _rain(rows, a, b), _rain(rows, *cal)
    out["snow_cal_m"] = snow.get(d)
    out["snow_m"] = snow_7to7(d, rows, snow)
    return out


def snow_7to7(d: date, rows: list[dict], snow: dict) -> float | None:
    """Snow from 7 am to 7 am, from two midnight-to-midnight records: a day's snow counts in, or out, only when the
    airport's wet hours all fall on one side of 7 am. Otherwise unknown."""
    a, b = officialread.day_window(d)
    got = 0.0
    for x in (d, d + timedelta(days=1)):
        v = snow.get(x)
        if v is None:
            return None
        if v == 0:
            continue
        m = datetime(x.year, x.month, x.day, tzinfo=timezone.utc) + outcomes.LST
        wet = [r["t"] for r in outcomes.routine_reports(rows) if r["precip_m"] > 0 and m < r["t"] <= m + timedelta(days=1)]
        inside = [a < t <= b for t in wet]
        if not inside or any(inside) != all(inside):
            return None
        got += v if all(inside) else 0.0
    return round(got, 5)


def truths(root: Path) -> dict[tuple[str, str], dict]:
    out = {}
    for f in sorted((root / cfg()["truth_dir"]).glob("*/*/*.jsonl")):
        for ln in f.read_text().splitlines():
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            out[(d["place"], d["date"])] = d
    return out


def stations(place: dict) -> tuple[str | None, str | None]:
    """(airport, official daily record) for a place."""
    known = config.load("places")["places"].get(place.get("code") or place["id"]) or {}
    if known.get("asos"):
        return known["asos"], known.get("acis")
    near = outcomes.near_airport(place["lat"], place["lon"])
    return (near["asos"], None) if near else (None, None)


def due(root: Path, now: datetime) -> dict[str, tuple[dict, list[date]]]:
    """{place id: (place, days over but not written)}: only places and days somebody forecast."""
    c, have, out = cfg(), truths(root), {}
    for ln in officialread.read(root, "daily"):
        p = ln["place"]
        first = _t(ln["recorded_utc"]).astimezone(zone(p)).date()
        for k in range(c["max_lead"] + 1):
            d = first + timedelta(days=k)
            over = officialread.day_window(d)[1] + timedelta(hours=c["settle_h"])
            if over <= now <= over + timedelta(days=c["look_back_days"]) and (p["id"], d.isoformat()) not in have:
                days = out.setdefault(p["id"], (p, []))[1]
                if d not in days:
                    days.append(d)
    return out


def look_up(root: Path, now: datetime, get=grib.http_get) -> list[dict]:
    c, lines = cfg(), []
    for pid, (p, days) in sorted(due(root, now).items()):
        asos, acis = stations(p)
        if not asos:
            continue
        a, b = min(days), max(days) + timedelta(days=1)
        try:
            rows = outcomes.parse_asos(obs.asos_text(outcomes.asos_url(
                asos, _local(a - timedelta(days=1), 12, zone(p)), _local(b, 12, zone(p))), get, now, backup=True)[0])
            official = outcomes.parse_acis_extremes(get(outcomes.acis_extremes_url(acis, a, b), None).decode()) if acis else {}
            snow = outcomes.parse_acis_snow(get(outcomes.acis_url(acis, a, b), None).decode()) if acis else {}
        except (OSError, ValueError, KeyError) as e:
            print(f"bb.dayscore: {pid}: {type(e).__name__}", file=sys.stderr)      # tried again tomorrow
            continue
        for d in sorted(days):
            t = truth_row(p, d, rows, official, snow)
            need = [k for k in t if acis or not k.startswith("snow")]
            late = now > officialread.day_window(d)[1] + timedelta(days=c["give_up_days"])
            next_in = not acis or snow.get(d + timedelta(days=1)) is not None      # 7 am to 7 am needs both days' snow
            if late or (next_in and all(t[k] is not None for k in need if k != "snow_m")):
                lines.append({"schema": "daytruth.v1", "place": pid, "date": d.isoformat(), "station": asos,
                              "written_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"), **t})
    return lines


def write_truth(root: Path, now: datetime, run: str, get=grib.http_get) -> Path | None:
    lines = look_up(root, now, get)
    if not lines:
        return None
    path = root / cfg()["truth_dir"] / f"{now:%Y}" / f"{now:%m}" / f"{run}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.writelines(json.dumps(ln, sort_keys=True) + "\n" for ln in lines)
    return path


# ----- who said what -------------------------------------------------------------------------------
def market_median(markets: list[dict]) -> float | None:
    """The temperature (K) the market puts at even odds, from its yes prices. Strikes are whole °F, so a bucket "33 to 34"
    runs from 32.5 to 34.5; inside a bucket the chance is spread evenly. None when the middle sits in an open-ended bucket."""
    b = []
    for m in markets:
        bid, ask, last = m.get("yes_bid"), m.get("yes_ask"), m.get("last")
        p = (bid + ask) / 2 if bid is not None and ask else last
        if p is None:
            return None
        lo = None if m["strike_type"] == "less" else m["floor_f"] + (0.5 if m["strike_type"] == "greater" else -0.5)
        hi = None if m["strike_type"] == "greater" else m["cap_f"] + (-0.5 if m["strike_type"] == "less" else 0.5)
        b.append((float("-inf") if lo is None else lo, hi, p))
    b.sort(key=lambda x: x[0])
    if not b or b[0][1] is None or any(x[1] != y[0] for x, y in zip(b, b[1:])) or b[-1][1] is not None:
        return None                                     # not a complete set of buckets
    half, run = sum(x[2] for x in b) / 2, 0.0
    if half <= 0:
        return None
    for lo, hi, p in b:
        if run + p >= half:
            if lo == float("-inf") or hi is None:
                return None
            return round(units.to_si(lo + (hi - lo) * (half - run) / p, "degF", "temperature"), 3)
        run += p
    return None


def _outside(root: Path, log: str) -> list[dict]:
    out = []
    for f in sorted((root / config.load("outsidelog")["out_dir"] / log).glob("*/*/*/*.jsonl")):
        for ln in f.read_text().splitlines():
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            if not d.get("error") and not d.get("note"):
                out.append(d)
    return out


def _openmeteo(line: dict, d: date, tz: ZoneInfo) -> dict:
    h = line["hourly"]
    at = {_t(t if len(t) > 17 else t.replace("Z", ":00Z")): i for i, t in enumerate(h["time_utc"])}

    def span(name, a, b, after):
        """Hourly values from a to b; a total's hour is stamped at its end, so its first is the one after `a`."""
        ts = [a + timedelta(hours=k) for k in range(1 if after else 0, int((b - a).total_seconds() // 3600) + 1)]
        xs = [h[name][at[t]] if t in at else None for t in ts]
        return None if any(x is None for x in xs) else xs
    out = {}
    for var, pick in (("high", max), ("low", min)):
        xs = span("temperature_2m_k", *hours_of(var, d, tz), False)
        out[var] = pick(xs) if xs else None
    for var, name in (("rain", "precipitation_m"), ("snow", "snowfall_m")):
        xs = span(name, *officialread.day_window(d), True)
        out[var] = round(sum(xs), 6) if xs else None
    return out


def forecasts(root: Path) -> list[dict]:
    """[{who, place, var, date, lead, made_utc, value, q, cal}]: one morning log a place a day (the first)."""
    c, out, seen = cfg(), [], set()
    daily = officialread.read(root, "daily")
    meteo, market = _outside(root, "openmeteo"), _outside(root, "kalshi")
    shown = [ln for ln in ledger.read(root / "ledger") if ln.get("issuer") == "wn3_shown" and ln.get("status") == "ok"]
    models = {m: modelcheck.records(root, m) for m in ENSEMBLES}
    mornings: dict[tuple[str, str], list[dict]] = {}
    for ln in daily:
        key = (ln["place"]["id"], _t(ln["recorded_utc"]).astimezone(zone(ln["place"])).date().isoformat())
        got = mornings.setdefault(key, [])
        if not got or got[0]["run"] == ln["run"]:
            got.append(ln)
    for (pid, morning), lines in sorted(mornings.items()):
        place, tz, at = lines[0]["place"], zone(lines[0]["place"]), _t(lines[0]["recorded_utc"])
        first = date.fromisoformat(morning)
        late = at > _local(first, c["high_hours"][0] + c["same_day_h"], tz)

        def add(who, var, d, value, q=None, cal=False):
            lead = (date.fromisoformat(d) - first).days
            if value is None or not 0 <= lead <= c["max_lead"] or (var == "low" and lead == 0) or (late and var == "high" and lead == 0) or (who, pid, var, d, lead) in seen:
                return                                  # the night already over, or a day already warming, is no forecast
            seen.add((who, pid, var, d, lead))
            out.append({"who": who, "place": pid, "var": var, "date": d, "lead": lead, "made_utc": lines[0]["recorded_utc"],
                        "value": round(value, 6), "q": q, "cal": cal})

        ahead = [(first + timedelta(days=k)).isoformat() for k in range(c["max_lead"] + 1)]
        for ln in lines:
            if ln["source"] == "nws_grid":
                for var, days in officialread.nws_extremes(ln, tz).items():
                    for d, v in days.items():
                        add("nws", var, d, v)
                for var, name in (("rain", "precip_m"), ("snow", "snowfall_m")):
                    for d in ahead:
                        add("nws", var, d, officialread.nws_total(ln, name, *officialread.day_window(d)))
            elif ln.get("product") == "nbp":
                for var, days in officialread.blend_days(ln).items():
                    for d, q in days.items() if var in VARS else ():
                        add("blend", var, d, q[50], q)
        near = [m for m in meteo if m["place"]["id"] == pid and abs(_t(m["recorded_utc"]) - at) <= timedelta(hours=c["as_of_max_h"])]
        if near:
            m = min(near, key=lambda m: abs(_t(m["recorded_utc"]) - at))
            for d in ahead:
                for var, v in _openmeteo(m, date.fromisoformat(d), tz).items():
                    add("openmeteo", var, d, v)
        mine = [ln for ln in shown if ln["frame"]["place"] == pid and _t(ln["made_utc"]) <= at
                and _t(ln["made_utc"]).astimezone(tz).date() == first]
        for ln in sorted(mine, key=lambda ln: ln["made_utc"], reverse=True):
            q = {int(k): v for k, v in ln["quantiles"].items()}
            if q.get(50) is not None:
                add("shown", ln["frame"]["group"], ln["frame"]["date"], q[50], q, cal=True)
        for who, recs in models.items():
            held = [(r, p) for r in recs for p in r.get("places") or [] if p["id"] == pid and p.get("days")
                    and _t(r["pulled_utc"]) <= at and at - _t(r["run_utc"]) <= timedelta(hours=c["model_max_age_h"])]
            for d in held[-1][1]["days"] if held else []:
                if d.get("partial"):
                    continue
                for var in ("high", "low"):
                    q = d.get(f"{var}_k") or {}
                    if q.get("p50") is not None:
                        add(who, var, d["date"], q["p50"], {int(k[1:]): v for k, v in q.items() if k[1:].isdigit()}, cal=True)
                add(who, "rain", d["date"], d.get("precip_m_p50"), cal=True)
        if pid == c["kalshi"]["place"]:
            snaps = [m for m in market if _t(m["recorded_utc"]) <= at and at - _t(m["recorded_utc"]) <= timedelta(hours=2 * c["as_of_max_h"])]
            newest = max((m["recorded_utc"] for m in snaps), default=None)
            events: dict[tuple[str, str], list[dict]] = {}
            for m in snaps:
                if m["recorded_utc"] == newest and m["series"] in c["kalshi"]["series"]:
                    d = datetime.strptime(m["event"].split("-")[1].title(), "%y%b%d").date().isoformat()
                    events.setdefault((c["kalshi"]["series"][m["series"]], d), []).append(m)
            for (var, d), ms in events.items():
                add("kalshi", var, d, market_median(ms), cal=True)
    return out


# ----- scores --------------------------------------------------------------------------------------
def scored(root: Path) -> list[dict]:
    """Every forecast whose day is written, with `truth`, `error` (forecast minus truth) and, with a range, `inside`."""
    t, out = truths(root), []
    unit = {"high": "k", "low": "k", "rain": "m", "snow": "m"}
    for f in forecasts(root):
        row = t.get((f["place"], f["date"])) or {}
        y = row.get(f"{f['var']}{'_cal' if f['cal'] else ''}_{unit[f['var']]}")
        if y is None:
            continue
        q = f["q"] or {}
        out.append({**f, "truth": y, "error": round(f["value"] - y, 6),
                    "inside": q[10] <= y <= q[90] if 10 in q and 90 in q and f["var"] in ("high", "low") else None})
    return out


def week(d: str) -> str:
    y, w, _ = date.fromisoformat(d).isocalendar()
    return f"{y}-{w:02d}"


def margin(rows: list[tuple[str, float]]) -> list[float] | None:
    """The 90% range of the mean of (date, value), whole weeks redrawn; None with too few weeks."""
    by: dict[str, list[float]] = {}
    for d, v in rows:
        by.setdefault(week(d), []).append(v)
    if len(by) < cfg()["interval_min_weeks"]:
        return None
    s = np.array([[sum(v), len(v)] for v in by.values()])
    pick = np.random.default_rng(BOOT["seed"]).integers(0, len(s), (BOOT["n"], len(s)))
    tot = s[pick].sum(axis=1)
    return [round(float(x), 4) for x in np.quantile(tot[:, 0] / tot[:, 1], [0.05, 0.95])]


def _temps(rows: list[dict], nws: dict) -> dict:
    out = {"n": len(rows), "off_k": round(float(np.mean([abs(r["error"]) for r in rows])), 3),
           "bias_k": round(float(np.mean([r["error"] for r in rows])), 3)}
    rng = [r["inside"] for r in rows if r["inside"] is not None]
    if rng:
        out |= {"range_n": len(rng), "range_held": sum(rng)}
    both = [(r, nws[k]) for r in rows if (k := (r["place"], r["var"], r["date"], r["lead"])) in nws]
    if both and rows[0]["who"] != "nws":
        diff = [(r["date"], abs(r["error"]) - abs(o["error"])) for r, o in both]
        out["beside_nws"] = {"n": len(both), "off_k": round(float(np.mean([abs(r["error"]) for r, _ in both])), 3),
                             "nws_off_k": round(float(np.mean([abs(o["error"]) for _, o in both])), 3),
                             "closer": sum(d < 0 for _, d in diff), "margin_k": margin(diff)}
    return out


def _wet(rows: list[dict], line: float) -> dict:
    """Did it call the day right? A day neither forecast nor measured wet is counted apart: a dry week proves little."""
    f, y = [r["value"] >= line for r in rows], [r["truth"] >= line for r in rows]
    return {"n": len(rows), "hit": sum(a and b for a, b in zip(f, y)), "false_alarm": sum(a and not b for a, b in zip(f, y)),
            "miss": sum(b and not a for a, b in zip(f, y)), "both_dry": sum(not a and not b for a, b in zip(f, y))}


def summary(rows: list[dict]) -> dict:
    """{"days": place-days, "first", "last", "leads": {lead group: {var: {who: scores}}}}; highs and lows also as `temp`."""
    groups = {"0": (0, 0), "1": (1, 1), "2-3": (2, 3), "4-7": (4, 7)}
    out: dict = {"days": len({(r["place"], r["date"]) for r in rows}), "first": min((r["date"] for r in rows), default=None),
                 "last": max((r["date"] for r in rows), default=None), "leads": {}}
    nws = {(r["place"], r["var"], r["date"], r["lead"]): r for r in rows if r["who"] == "nws"}
    c = cfg()
    for g, (lo, hi) in groups.items():
        part = [r for r in rows if lo <= r["lead"] <= hi]
        got: dict = {}
        for who in c["names"]:
            mine = [r for r in part if r["who"] == who]
            for name, vs in (("temp", ("high", "low")), ("high", ("high",)), ("low", ("low",))):
                sel = [r for r in mine if r["var"] in vs]
                if sel:
                    got.setdefault(name, {})[who] = _temps(sel, nws)
            for var, line in (("rain", c["wet_m"]), ("snow", c["snow_m"])):
                sel = [r for r in mine if r["var"] == var]
                if sel:
                    got.setdefault(var, {})[who] = _wet(sel, line)
        if got:
            out["leads"][g] = got
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.dayscore")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("truth")
    t.add_argument("--run", required=True)
    sub.add_parser("show")
    a = ap.parse_args(argv)
    if a.cmd == "truth":
        path = write_truth(config.ROOT, datetime.now(timezone.utc), a.run)
        print(json.dumps({"ok": True, "path": str(path.relative_to(config.ROOT)) if path else None}))
    else:
        print(json.dumps(summary(scored(config.ROOT)), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
