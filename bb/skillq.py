"""The morning skill questions: one number from each forecaster where the models and the Weather Service disagree
(step 3 C3, 3.3(b), Q9; JC-S3-21).

The automatic question: measurable precipitation (0.01 in or more, rain or snow) in one of the Weather Service's own
12-hour forecast periods, at the places the daily official log watches (the home places and every live plan place,
bb.officiallog.daily_places). Both sides publish a number for exactly that:
- the Weather Service: the period's chance of precipitation in its point forecast (api.weather.gov);
- the models: the three ensembles' member shares with 0.254 mm or more over the period's whole native blocks
  (Open-Meteo: American GEFS copy, European, Canadian; one equal vote each, the start's rule, bb.snowstart).
A period counts when it starts within `horizon_h` and the two differ by `min_points` or more; the largest
differences are kept, at most `max_questions`.

The morning run hosts it (bb.morningbrief.start, not a test routine): the questions go to cases/<case>/skill.json,
and every analyst's brief carries them as a side question (bb.brief). Each seat answers in its memo's optional
`skill` list ({"q": "K1", "p": 0.35}); nothing reaches the briefing. Scoring (bb.skillscore) reads skill.json and the
memos after the periods end.

    python -m bb.skillq pick [--case CASE]      (prints the questions; with --case writes skill.json)
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time as _time
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, whatifs

UTC = timezone.utc
FILE = "skill.json"
LINE_M = 0.000254                    # 0.01 in: the Weather Service's "measurable" precipitation
NAMES = {"gefs": "American", "ecmwf": "European", "geps": "Canadian"}


def cfg() -> dict:
    return config.load("skillq")


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC)


def _utc(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _within(deadline: float, fn, *args):
    """fn(*args), given up at `deadline` (time.monotonic). The call runs on a daemon thread, so a host that hangs can't
    hold the forecasters' start or the process's exit (JC-FR-3)."""
    left = deadline - _time.monotonic()
    if left <= 0:
        raise OutOfTime("out of time")
    box: dict = {}

    def work():
        try:
            box["value"] = fn(*args)
        except Exception as e:  # noqa: BLE001 - handed to the caller
            box["error"] = e
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(left)
    if "error" in box:
        raise box["error"]
    if "value" not in box:
        raise OutOfTime("out of time")
    return box["value"]


class OutOfTime(Exception):
    """The questions' time budget is spent."""


def candidates(periods: list[dict], now: datetime, horizon_h: float) -> list[dict]:
    """The point forecast's periods that start after `now` and within `horizon_h`, with a chance of precipitation."""
    out = []
    for p in periods:
        if p.get("pop") is None or not p.get("start") or not p.get("end"):
            continue
        st, en = _parse(p["start"]), _parse(p["end"])
        if st < now or (st - now).total_seconds() > horizon_h * 3600:
            continue
        out.append({"name": p.get("name"), "start": st, "end": en, "pop": float(p["pop"])})
    return out


def models_share(fam: dict) -> tuple[float | None, dict]:
    """{family: {"wet": p, ...}} -> (equal-vote mean, {centre name: p}); fewer than two families -> None."""
    votes = {NAMES.get(k, k): round(float(v["wet"]), 4) for k, v in fam.items() if v.get("wet") is not None}
    if len(votes) < 2:
        return None, votes
    return sum(votes.values()) / len(votes), votes


def pick(now: datetime, places: list[dict] | None = None, nws=None, ens=None,
         official=None, blend=None) -> tuple[list[dict], list[str]]:
    """-> (questions, gaps). `nws(lat, lon)` -> point-forecast periods; `ens(lat, lon, wins)` -> (shares, gaps) as
    bb.snowfamilies.windows with var "precipitation" (both injectable for tests)."""
    c = cfg()
    if not c.get("enabled", True):
        return [], ["skill questions: off in config"]
    if places is None:
        from bb import officiallog
        places = officiallog.daily_places(now)
    nws = nws or _nws_periods
    ens = ens or _ens_shares
    found, gaps = [], []
    deadline = _time.monotonic() + float(c["budget_s"])
    for pl in places[: int(c.get("max_places", 4))]:
        try:
            per = candidates(_within(deadline, nws, pl["lat"], pl["lon"]), now, float(c["horizon_h"]))
        except Exception as e:  # noqa: BLE001 - one place failing is a gap
            gaps.append(f"{pl['name']}: Weather Service forecast: {type(e).__name__}: {e}"[:160])
            continue
        if not per:
            continue
        wins = [(str(i), p["start"], p["end"]) for i, p in enumerate(per)]
        try:
            shares, g = _within(deadline, ens, pl["lat"], pl["lon"], wins)
        except OutOfTime as e:
            gaps.append(f"{pl['name']}: models: {e}")
            break
        gaps += [f"{pl['name']}: {x}"[:160] for x in g]
        for i, p in enumerate(per):
            pm, votes = models_share(shares.get(str(i)) or {})
            if pm is None:
                continue
            diff = pm - p["pop"]
            if abs(diff) + 1e-9 < float(c["min_points"]) / 100:
                continue
            found.append({"place": {"name": pl["name"], "lat": pl["lat"], "lon": pl["lon"], "code": pl.get("code")},
                          "period": p["name"], "start_utc": _utc(p["start"]), "end_utc": _utc(p["end"]),
                          "line_m": LINE_M, "p_nws": p["pop"], "p_models": round(pm, 4), "votes": votes,
                          "diff_points": round(diff * 100, 1)})
    found.sort(key=lambda q: -abs(q["diff_points"]))
    qs = found[: int(c["max_questions"])]
    more, g = fixed(now, qs, official, blend)
    qs, gaps = qs + more, gaps + g
    for n, q in enumerate(qs, 1):
        q["id"] = f"K{n}"
    return qs, gaps


def _official(lat: float, lon: float) -> dict:
    """The Weather Service's forecast at a point: {"periods": [...], "series": {...}} as the official log reads it."""
    from bb import net, officiallog
    recs, _ = officiallog.nws_lines(lat, lon, net.default(), officiallog.cfg())
    return recs[0]


def _overlap(series: dict, name: str, a: datetime, b: datetime) -> list[float]:
    """The values of every native interval touching [a, b)."""
    out = []
    for start, hours, v in series.get(name) or []:
        s = _parse(start)
        if v is not None and s < b and s + timedelta(hours=hours) > a:
            out.append(float(v))
    return out


def _blend(now: datetime, stations: list[str]) -> dict[str, dict]:
    """{station: {product: bulletin block}} from the National Blend's newest text files (one file a product, every station)."""
    from bb import net, officiallog
    files = officiallog.Blend(now, net.default(), officiallog.cfg()).files()
    return {s: {prod: got[1][s] for prod, got in files.items() if got and s in got[1]} for s in stations}


def blend_view(blk: dict, days: list[tuple[int, datetime, datetime]], day: datetime.date) -> dict:
    """"""
    from bb import officiallog, officialread, units
    out: dict = {"wet": {}}
    if "nbp" in blk:
        q = officialread.blend_days({"product": "nbp", "text": blk["nbp"]})
        out["cycle_utc"] = officiallog.parse_block(blk["nbp"])["cycle_utc"]
        out["high"] = (q.get("high") or {}).get(day.isoformat())
        out["low"] = (q.get("low") or {}).get((day + timedelta(days=1)).isoformat())
    rows = {p: officiallog.parse_block(blk[p])["rows"] for p in ("nbs", "nbe") if p in blk}
    for d, a, b in days:
        for p in ("nbs", "nbe"):                     # the short bulletin first: it is the newer run at these leads
            got = [v for t, v in (rows.get(p) or {}).get("P12") or [] if abs(_parse(t) - b) <= timedelta(hours=2) and 0 <= v <= 100]
            if got:
                out["wet"][str(d)] = got[0] / 100
                break
    if days and "nbs" in rows:
        a, b = days[0][1], days[0][2]
        sd = {t: v for t, v in rows["nbs"].get("GSD") or []}
        g = [(v, sd.get(t)) for t, v in rows["nbs"].get("GST") or [] if a < _parse(t) <= b and 0 <= v < 200]
        if g:
            top = max(g, key=lambda x: x[0])
            out["gust_ms"] = round(units.to_si(top[0], "kt", "speed"), 4)
            if top[1] is not None and 0 < top[1] < 99:
                out["gust_sd_ms"] = round(units.to_si(top[1], "kt", "speed"), 4)
    return out


def p_blend(q: dict, v: dict) -> float | None:
    """The Blend's own chance for a standing question, or None where its numbers don't cover it (24-hour snow runs 7 am to
    7 am, the question midnight to midnight). A gust chance is the normal chance at its strongest hour (JC-FR-4)."""
    from statistics import NormalDist
    from bb import baseline
    kind = q["kind"]
    if kind == "precip_total":
        return v["wet"].get(str(q["days_ahead"]))
    if kind in ("temp_max", "temp_min"):
        pcts = v.get("high" if kind == "temp_max" else "low")
        F = baseline.cdf_from_percentiles(pcts, q["line"]) if pcts else None
        return None if F is None else round(min(max(1 - F if kind == "temp_max" else F, 0.0), 1.0), 4)
    if kind == "gust_max" and v.get("gust_sd_ms"):
        return round(1 - NormalDist(v["gust_ms"], v["gust_sd_ms"]).cdf(q["line"]), 4)
    return None


def fixed(now: datetime, asked: list[dict], official=None, blend=None) -> tuple[list[dict], list[str]]:
    """"""
    from bb import units
    c = cfg().get("fixed") or {}
    out, gaps = [], []
    if not c.get("places"):
        return out, gaps
    official = official or _official
    tz = ZoneInfo(c["tz"])
    today = now.astimezone(tz).date()

    def at(days: int, hour: int) -> datetime:
        return datetime.combine(today + timedelta(days=days), time(hour), tz).astimezone(UTC)

    deadline = _time.monotonic() + float(c["budget_s"])
    h0, h1 = int(c["start_hour"]), int(c["start_hour"]) + int(c["hours"])
    try:                                      # one download for every place, before the slower per-place calls
        views = _within(min(deadline, _time.monotonic() + float(c["blend_budget_s"])), blend or _blend, now,
                        ["K" + pl["asos"] for pl in c["places"]])
    except Exception as e:  # noqa: BLE001 - the questions are asked without it
        views = {}
        gaps.append(f"National Blend: {type(e).__name__}: {e}"[:160])
    for pl in c["places"]:
        try:
            rec = _within(deadline, official, pl["lat"], pl["lon"])
            if rec.get("error"):
                gaps.append(f"{pl['name']}: Weather Service {rec['error']}"[:160])
        except Exception as e:  # noqa: BLE001 - the rain questions are asked without it
            gaps.append(f"{pl['name']}: Weather Service forecast: {type(e).__name__}: {e}"[:160])
            rec = {}
        series = rec.get("series") or {}
        per = {(_parse(p["start"]), _parse(p["end"])): p for p in rec.get("periods") or [] if p.get("start") and p.get("end")}
        place = {k: pl.get(k) for k in ("name", "lat", "lon", "code", "asos", "acis")}
        try:
            view = blend_view(views.get("K" + pl["asos"]) or {}, [(d, at(d, h0), at(d, h1)) for d in c["rain_days"]],
                              today + timedelta(days=1))
        except Exception as e:  # noqa: BLE001
            view = {"wet": {}}
            gaps.append(f"{pl['name']}: National Blend: {type(e).__name__}: {e}"[:160])
        first = len(out)

        def ask(kind: str, a: datetime, b: datetime, line: float, wording: str, days: int, p_nws=None, **more) -> None:
            out.append({"place": place, "kind": kind, "start_utc": _utc(a), "end_utc": _utc(b), "wording": wording,
                        "p_nws": p_nws, "p_models": None, "votes": {}, "line": line, "days_ahead": days,
                        "setting": pl["setting"], "fixed": True, **more})

        for d in c["rain_days"]:
            a, b = at(d, h0), at(d, h1)
            same = next((q for q in asked if q["start_utc"] == _utc(a) and q["end_utc"] == _utc(b)
                         and abs(q["place"]["lat"] - pl["lat"]) < 0.02 and abs(q["place"]["lon"] - pl["lon"]) < 0.02), None)
            if same:
                same.update(setting=pl["setting"], fixed=True, days_ahead=d, p_blend=view["wet"].get(str(d)))
                if len(view) > 1:
                    same["blend"] = view
                continue
            pop = (per.get((a, b)) or {}).get("pop")
            ask("precip_total", a, b, LINE_M, "measurable rain or snow", d, None if pop is None else float(pop))
        a, b = at(1, h0), at(1, h1)
        for kind, w0, w1, word in (("temp_max", a, b, "a high of {} or more"), ("temp_min", b, at(2, h0), "a low of {} or less")):
            t = (per.get((w0, w1)) or {}).get("temperature_k")
            if t is None:
                gaps.append(f"{pl['name']}: no Weather Service {kind} for tomorrow")
                continue
            slack = float(c["temp_slack_k"]) * (-1 if kind == "temp_max" else 1)
            end = at(2, int(c.get("low_end_hour", h0))) if kind == "temp_min" else w1
            ask(kind, w0, end, round(float(t) + slack, 3), word.format(units.render(float(t), "temperature")), 1)
        gusts = _overlap(series, "wind_gust_ms", a, b)
        if gusts:
            step = int(c["gust_step_mph"])     # airports report whole knots: a gust that rounds to the line counts
            mph = max(int(c["gust_min_mph"]), step * round(units.from_si(max(gusts), "speed", "mph") / step))
            ask("gust_max", a, b, round(units.to_si(mph - 0.5, "mph", "speed"), 4), f"a gust of {mph} mph or more", 1,
                shown=round(max(gusts), 4))
        else:
            gaps.append(f"{pl['name']}: no Weather Service gusts for tomorrow")
        # an airport's snowfall day is midnight to midnight standard time all year
        s0 = datetime.combine(today + timedelta(days=1), time(5), UTC)
        s1 = s0 + timedelta(days=1)
        if pl.get("acis") and sum(_overlap(series, "snowfall_m", s0, s1)) > 0:
            inch = c["snow_line_in"]
            ask("snow_total", s0, s1, units.to_si(inch, "in", "length"), f"{inch} inch or more of new snow", 1)
        for q in out[first:]:
            q["p_blend"] = p_blend(q, view)
            if len(view) > 1:
                q["blend"] = view
    return out, gaps


def standing_places(have: list[dict]) -> list[dict]:
    """The standing places not already in `have`, for the daily log of the official forecast and the Blend
    (bb.officiallog), so both can be scored on the same questions."""
    seen = {(round(p["lat"], 2), round(p["lon"], 2)) for p in have}
    return [{"id": "k" + pl["asos"].lower(), "name": pl["name"], "lat": pl["lat"], "lon": pl["lon"], "code": pl.get("code"),
             "nbm_station": "K" + pl["asos"]} for pl in (cfg().get("fixed") or {}).get("places") or []
            if (round(pl["lat"], 2), round(pl["lon"], 2)) not in seen]


def _nws_periods(lat: float, lon: float) -> list[dict]:
    from bb import nwsapi
    pt = nwsapi.points(lat, lon)
    return nwsapi.forecast(pt["forecast_url"])["periods"]


def _ens_shares(lat: float, lon: float, wins: list) -> tuple[dict, list[str]]:
    from bb import snowfamilies
    return snowfamilies.windows(lat, lon, wins, {"wet": LINE_M}, fams=snowfamilies.QUICK_FAMILIES, var="precipitation")


def write(case_dir: Path, qs: list[dict], gaps: list[str], now: datetime) -> Path:
    from bb.output import atomic_write
    path = case_dir / FILE
    atomic_write(path, (json.dumps({"asked_utc": _utc(now), "questions": qs, "gaps": gaps}, indent=1) + "\n").encode())
    return path


def read(case_dir: Path) -> dict | None:
    try:
        return json.loads((case_dir / FILE).read_text())
    except (OSError, ValueError):
        return None


def _local(utc: str, tz: str = "America/New_York") -> str:
    return _parse(utc).astimezone(ZoneInfo(tz)).strftime("%a %d %b %H:%M %Z")


def blend_line(v: dict | None) -> str:
    """One place's line of Blend data, the same in every forecaster's brief. Every number rendered here."""
    from bb import units
    if not v or not v.get("cycle_utc"):
        return ""
    t = lambda k: units.render(k, "temperature")  # noqa: E731
    bits = [f"{name} {t(q[50])} (middle half {t(q[25])} to {t(q[75])}, one in ten {under} {t(q[tail])})"
            for name, key, under, tail in (("high", "high", "above", 90), ("low", "low", "below", 10))
            if (q := {int(k): x for k, x in (v.get(key) or {}).items()})]
    bits += [f"rain or snow {'tomorrow' if d == '1' else f'in {d} days'} {round(p * 100)}%" for d, p in sorted(v["wet"].items())]
    if v.get("gust_ms") is not None:
        spread = f", give or take {units.render(v['gust_sd_ms'], 'speed')}" if v.get("gust_sd_ms") else ""
        bits.append(f"strongest gust {units.render(v['gust_ms'], 'speed')}{spread}")
    return f"National Blend, {_parse(v['cycle_utc']):%HZ} run: " + "; ".join(bits) + "." if bits else ""


def brief_section(doc: dict | None, seat: str) -> str:
    """The side question appended to an analyst's brief ("" when there are none or the seat isn't an analyst)."""
    if not doc or not doc.get("questions") or seat not in cfg().get("seats", []):
        return ""
    from bb import units
    lines = ["", "## Side question: one number each, scored later", "",
             "Bluebird is measuring whose number is better: the models', the Weather Service's or yours. Some of these "
             "are where the two disagree; the standing ones are asked every morning at five kinds of place. For each question give your own chance in your memo's `skill` list, for example "
             '`"skill": [{"q": "K1", "p": 0.35}]`. One number each from what you read anyway; no argument, no move, and no extra tool calls. Answer in round one only. '
             "It never reaches the briefing and is scored once the period is over. Skip a question you know nothing "
             "about. Highs, lows and gusts are decided by the airport's routine hourly reports, not the official daily "
             "values: the official high is often a degree or more above the highest hourly report.", ""]
    where = None
    for q in doc["questions"]:
        if q.get("wording"):                    # a standing question: grouped by place, one short line each
            if where != q["place"]["name"]:
                where = q["place"]["name"]
                lines += ["", f"{where} ({q['setting']}):", *([b] if (b := blend_line(q.get("blend"))) else [])]
            nws = "" if q["p_nws"] is None else f" Weather Service {round(q['p_nws'] * 100)}%."
            if q["kind"] in ("temp_max", "temp_min"):
                nws = " The Weather Service forecasts exactly this."
            elif q["kind"] == "gust_max" and q.get("shown") is not None:
                nws = f" The Weather Service's strongest gust is {units.render(q['shown'], 'speed')}."
            lines.append(f"- **{q['id']}**: {q['wording']}, {_local(q['start_utc'])} to {_local(q['end_utc'])}.{nws}")
            continue
        votes = ", ".join(f"{k} {round(v * 100)}%" for k, v in q["votes"].items())
        lines.append(f"- **{q['id']}**: measurable rain or snow (0.01 in or more) at {q['place']['name']}, "
                     f"{q['period']} ({_local(q['start_utc'])} to {_local(q['end_utc'])}). Models "
                     f"{round(q['p_models'] * 100)}% ({votes}); Weather Service {round(q['p_nws'] * 100)}%.")
    return "\n".join(lines) + "\n"


def own_section(q: dict, seat: str) -> str:
    """The ask for this forecaster's own odds on every event ("" when off, for another seat, or for K-ville's cases,
    whose night desk is locked)."""
    c = cfg()
    if not c.get("own_odds") or seat not in c.get("own_seats", []) or str(q.get("case", "")).startswith("kville"):
        return ""
    ids = [e["id"] for e in q.get("events", [])]
    if not ids:
        return ""
    return ("\n## Your own odds, for the record\n\n"
            f"So each forecaster can be compared later, give your own chance for every event ({', '.join(ids)}) in your "
            f"memo's `skill` list, in every memo you hand back, for example `{{\"q\": \"{ids[0]}\", \"p\": <your chance, as a decimal>}}`. Say what you believe, "
            "also when you agree with the starting number. It is not a move or a `judgment` and needs no "
            "argument. Where code can't number an event, the middle of the forecasters' odds becomes the number Owner sees, so "
            "give your honest best even when the evidence is thin.\n"
            + (whatifs.section(q) if seat == "wildcard" else ""))


def answers(memo: dict) -> dict[str, float]:
    """A memo's skill answers {question id: p} (bad entries skipped)."""
    out = {}
    for a in memo.get("skill") or ((memo.get("seat_extra") or {}).get("unexpected") or {}).get("skill") or []:
        try:
            p = float(a["p"])
        except (KeyError, TypeError, ValueError):
            continue
        if isinstance(a.get("q"), str) and 0.0 <= p <= 1.0:
            out[a["q"]] = p
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bb.skillq")
    ap.add_argument("cmd", choices=["pick"])
    ap.add_argument("--case")
    a = ap.parse_args(argv)
    now = datetime.now(UTC)
    qs, gaps = pick(now)
    if a.case:
        from bb import case as bbcase
        write(bbcase.case_path(a.case), qs, gaps, now)
    print(json.dumps({"questions": qs, "gaps": gaps}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
