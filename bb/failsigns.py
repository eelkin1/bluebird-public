"""How a forecast could fail, and the first sign of it (engine plan, thread 5; rules for judging: ops/prereg/failure-signs.md).

With the new jobs on (bb.newjobs), the Red Team and the Wildcard each hand back `seat_extra.failure`: the event, how the forecast fails, a sign
code can check, and what to do then. Here the sign is read (`read`), put in words with code's own numbers (`words`), and kept in the run's
`failures.json` (`collect`), where the draft and the fact sheet find it. Once the sign's hours are over it is looked up (`run`, in the 7:12 am run)
and saved in `ledger/skill/failures/`. `summary` compares: did the sign show more often on the days Bluebird missed?

    python -m bb.failsigns run --run RUN [--dry-run]
    python -m bb.failsigns summary
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, whatifs

UTC = timezone.utc
FILE = "failures.json"
# what -> (column of a station report, display unit, kind of unit, how it reads)
READINGS = {"temperature": ("temp_k", "degF", "temperature", "the temperature"), "dew point": ("dew_k", "degF", "temperature", "the dew point"),
            "wind": ("wind_ms", "mph", "speed", "the wind"), "gust": ("gust_ms", "mph", "speed", "gusts"), "rain": ("precip_m", "in", "length", "rain")}
IS = ("reaches", "drops to", "stays above", "stays below")
SKY = ("cloudy", "clear")
# the event's variable -> (the reading that is the event itself, the ways of reading it that settle a yes)
SAME = {"air_temperature": "temperature", "wind_gust": "gust", "precip_amount": "rain", "precipitation_amount": "rain"}
AIRPORT = re.compile(r"^K?[A-Z0-9]{3}$")
FIGURE = re.compile(r"\d+(?:[.,:]\d+)*")
CLOUD = re.compile(r"\b(?:BKN|OVC|VV)")


def cfg() -> dict:
    return config.load("newjobs")


def _t(s: str) -> datetime:
    return whatifs._t(s)


def _cut(text: object, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


# ----- the ask ------------------------------------------------------------------------------------------------------------------
def ask(q: dict, seat: str) -> str:
    ids = ", ".join(e["id"] for e in q.get("events", []))
    whose = ("the likeliest way the main forecast turns out wrong" if seat == "red-team" else
             "a way it goes wrong that the main story leaves out, not the Red Team's likeliest one")
    c = cfg()["sign"]
    return ("Name one way this forecast could fail, so that he sees it coming. A good one is " + whose + ", with a first sign that would really show up "
            "earlier than the failure and wouldn't show up anyway, and something useful he could do when he sees it. Afterwards code checks whether the sign showed, and "
            "whether such signs were commoner on the days the forecast missed. Put it in `seat_extra.failure`, for example:\n\n"
            '`{"event": "E1", "how": "cloud holds the night above freezing", "sign": {"what": "temperature", "is": "stays above", "line": 38, '
            '"at": "KGSO", "place": "Greensboro airport", "from_utc": "2027-01-09T01:00:00Z", "until_utc": "2027-01-09T04:00:00Z"}, "do": "check the forecast again before bed"}`\n\n'
            f"- `event` is one with a number ({ids}).\n"
            f"- `what` is {', '.join(f'`{k}`' for k in READINGS)} (°F, mph, inches over the hours named), with `is` one of {', '.join(f'`{x}`' for x in IS)}; or `sky`, with `is` "
            "`cloudy` or `clear` and no line; or `warning`, with `line` one of " + ", ".join(whatifs.WARNINGS) + ": the Weather Service issues one there.\n"
            "- `at` is an event id, for that event's own place, or an airport's code when the sign shows first somewhere upstream, with its name in `place`.\n"
            f"- The hours: at most {c['max_h']} of them, still to come, and over at least {c['before_end_h']} hours before the event ends. A sign that is the event itself warns of nothing.\n"
            "- `how` and `do` are for him, in plain words without figures: code writes the sign's numbers.")


# ----- reading one --------------------------------------------------------------------------------------------------------------
def _settles(ev: dict, what: str, how: str, line: float, at: str) -> bool:
    """The sign would already be the event: the same reading, at its own place, over its own line."""
    pl, th = ev.get("place") or {}, ev.get("threshold") or {}
    own = {ev["id"], str(pl.get("asos") or "").upper(), str(pl.get("station") or "").upper().removeprefix("K")} - {""}
    if SAME.get(ev.get("variable")) != what or at.removeprefix("K") not in own | {x.removeprefix("K") for x in own} or th.get("value") is None:
        return False
    if str(th.get("op", ">=")).startswith("<"):
        return how in ("drops to", "stays below") and line <= float(th["value"]) + 1e-6
    return how in ("reaches", "stays above") and line >= float(th["value"]) - 1e-6


def read(memo: dict, q: dict) -> tuple[dict | None, str | None]:
    """(the failure in SI, why its sign can't be used). A failure told only in words still counts for the briefing: its `sign` is None."""
    from bb import units
    extra = memo.get("seat_extra") if isinstance(memo.get("seat_extra"), dict) else {}
    x = extra.get("failure") or (extra.get("unexpected") or {}).get("failure")
    if isinstance(x, list):
        x = x[0] if x else None
    if not isinstance(x, dict) or not str(x.get("how") or "").strip():
        return None, "none given"
    evs = {e["id"]: e for e in q.get("events", [])}
    ev = evs.get(str(x.get("event")))
    if ev is None:
        return None, "it names no event of the case"
    out = {"event": ev["id"], "how": _cut(x["how"], 300), "do": _cut(x.get("do"), 200), "sign": None}
    s, c = x.get("sign"), cfg()["sign"]
    try:
        what, how, at = str(s["what"]).replace("_", " "), str(s.get("is") or "").replace("_", " "), str(s["at"]).strip()
        a, b = _t(s["from_utc"]), _t(s["until_utc"])
        made = _t(q["asked_utc"]) if q.get("asked_utc") else a
        if not (a < b <= a + timedelta(hours=float(c["max_h"])) and b <= made + timedelta(days=float(c["ahead_days"]))):
            return out, "its hours don't work"
        if b <= made:
            return out, "its hours are already over"
        if b > _t(ev["window"]["end_utc"]) - timedelta(hours=float(c["before_end_h"])):
            return out, "it comes too late to warn of anything"
        sign = {"what": what, "is": how, "at": at, "from_utc": whatifs._utc(a), "until_utc": whatifs._utc(b), "line": None}
        if at in evs:
            pl = evs[at].get("place") or {}
            sign["place"] = {k: pl[k] for k in ("name", "lat", "lon", "asos", "station") if pl.get(k) is not None}
            if what == "warning" and pl.get("lat") is None:
                return out, "its place has no position"
        elif AIRPORT.match(at) and what != "warning":
            sign["place"] = {"asos": at[1:] if len(at) == 4 else at, "name": _cut(FIGURE.sub("", str(s.get("place") or "")), 60) or f"{at} airport"}
        else:
            return out, "its place isn't an event's or an airport's"
        if what == "warning":
            if s.get("line") not in whatifs.WARNINGS:
                return out, "no such warning"
            sign["line"], sign["is"] = s["line"], None
        elif what == "sky":
            if how not in SKY:
                return out, "sky is cloudy or clear"
        else:
            _, unit, dim, _ = READINGS[what]
            if how not in IS or (what == "rain" and how in ("drops to", "stays above")):
                return out, "no such reading"
            sign["line"] = round(units.to_si(float(s["line"]), unit, dim), 6)
            if _settles(ev, what, how, sign["line"], at):
                return out, "it is the event itself"
    except (KeyError, TypeError, ValueError, AttributeError):
        return out, "it can't be read"
    return out | {"sign": sign}, None


# ----- in words -----------------------------------------------------------------------------------------------------------------
ZONES = {"EST": "ET", "EDT": "ET", "CST": "CT", "CDT": "CT", "MST": "MT", "MDT": "MT", "PST": "PT", "PDT": "PT"}


def _hours(a: datetime, b: datetime, tz: str) -> str:
    a, b = a.astimezone(ZoneInfo(tz)), b.astimezone(ZoneInfo(tz))
    clock = lambda t: f"{t:%I}".lstrip("0") + (f":{t:%M}" if t.minute else "") + f" {t:%p}".lower()  # noqa: E731
    z = ZONES.get(f"{b:%Z}", f"{b:%Z}")
    if a.date() == b.date():
        return f"between {clock(a)} and {clock(b)} {z} on {b:%A}"
    return f"between {clock(a)} on {a:%A} and {clock(b)} {z} on {b:%A}"


def words(sign: dict, tz: str = "America/New_York") -> str:
    """"""
    from bb import units
    when, where = _hours(_t(sign["from_utc"]), _t(sign["until_utc"]), tz), sign["place"].get("name") or "the place"
    where = re.sub(r"\s*\(.*?\)", "", where).strip()
    if sign["what"] == "warning":
        return f"a {sign['line']} warning from the Weather Service for {where} {when}"
    if sign["what"] == "sky":
        return (f"clouds over {where} {when}" if sign["is"] == "cloudy" else f"a sky over {where} that stays clear {when}")
    _, _, dim, name = READINGS[sign["what"]]
    n = units.render(sign["line"], dim)
    if sign["what"] == "rain":
        if sign["is"] == "stays below":
            return f"less than {n} of rain at {where} {when}" if sign["line"] > 0.0003 else f"no rain at {where} {when}"
        return f"{n} or more of rain at {where} {when}" if sign["line"] > 0.0003 else f"rain at {where} {when}"
    does = {"reaches": f"reaching {n} or more", "drops to": f"dropping to {n} or less", "stays above": f"staying above {n}", "stays below": f"staying below {n}"}
    return f"{name} at {where} {does[sign['is']]} {when}"


def collect(rdir: Path, q: dict, jobs: dict | None) -> list[dict]:
    """The run's failures, the one to show first: one with a sign code can check before one told in words, the headline's event before
    another, then the Red Team's before the Wildcard's. Saved in the run's folder with each sign's words."""
    if not jobs:
        return []
    from bb import desk
    from bb.output import atomic_write
    first = next((e["id"] for e in q.get("events", [])), None)
    rows, why = [], {}
    for seat in jobs["failure_seats"]:
        x, no = read(desk._memo(rdir / "challenge" / f"{seat}.json") or {}, q)
        if no:
            why[seat] = no
        if x:
            tz = next((e["window"].get("tz") for e in q["events"] if e["id"] == x["event"]), None) or "America/New_York"
            rows.append({"seat": seat, **x, "line": words(x["sign"], tz) if x["sign"] else None})
    rows.sort(key=lambda r: (r["sign"] is None, r["event"] != first))
    atomic_write(rdir / FILE, (json.dumps({"failures": rows, "unusable": why}, indent=1) + "\n").encode())
    return rows


def of_run(rdir: Path) -> list[dict]:
    try:
        return json.loads((rdir / FILE).read_text())["failures"]
    except (OSError, ValueError, KeyError):
        return []


# ----- did it show --------------------------------------------------------------------------------------------------------------
def raised(cases: Path) -> list[dict]:
    out = []
    for f in sorted(cases.glob(f"*/runs/*/{FILE}")):
        for i, r in enumerate(of_run(f.parent)):
            if r.get("sign"):
                out.append({**r, "shown": i == 0, "case": f.parents[2].name, "run": f.parent.name, "key": f"{f.parents[2].name}:{f.parent.name}:{r['seat']}"})
    return out


def recorded(root: Path) -> dict[str, dict]:
    out = {}
    for f in sorted((root / "skill" / "failures").glob("*.jsonl")):
        for line in f.read_text().splitlines():
            try:
                r = json.loads(line)
                out[r["key"]] = r
            except (ValueError, KeyError):
                continue
    return out


def showed(sign: dict, rows: list[dict]) -> bool | None:
    """Did it show in these station reports (bb.outcomes.parse_asos)? None: too few reports to say no."""
    from bb import outcomes
    a, b = _t(sign["from_utc"]), _t(sign["until_utc"])
    got = [r for r in rows if a <= r["t"] <= b]
    need = max(1, round(0.75 * (b - a).total_seconds() / 3600))
    if len({r["t"].replace(minute=0) for r in got}) < need:
        return None
    if sign["what"] == "sky":
        sky = [r["sky"] for r in got if r.get("sky")]
        if not sky:
            return None
        clouds = any(CLOUD.search(s) for s in sky)
        return clouds if sign["is"] == "cloudy" else not clouds
    col = READINGS[sign["what"]][0]
    if sign["what"] == "rain":
        vals = [r["precip_m"] for r in outcomes.routine_reports([r for r in rows if a < r["t"] <= b + timedelta(minutes=10)])]
        if len(vals) < need:
            return None
        total = sum(vals) + 1e-9
        return total >= sign["line"] if sign["is"] == "reaches" else total < sign["line"]
    if sign["what"] == "gust":                 # a report without a gust had none worth reporting: its wind stands in
        vals = [r["gust_ms"] if r["gust_ms"] is not None else r["wind_ms"] for r in got]
    else:
        vals = [r[col] for r in got]
    vals = [v for v in vals if v is not None]
    if len(vals) < need:
        return None
    lo, hi, x, e = min(vals), max(vals), sign["line"], 1e-3
    return {"reaches": hi >= x - e, "drops to": lo <= x + e, "stays above": lo > x + e, "stays below": hi < x - e}[sign["is"]]


def _look(r: dict, now: datetime) -> dict | None:
    """None: ask again on the next run."""
    from bb import obs, outcomes, skillscore
    from bb import grib
    s = r["sign"]
    if s["what"] == "warning":
        o = whatifs._warned({"place": s["place"], "start_utc": s["from_utc"], "end_utc": s["until_utc"], "line": s["line"]}, now)
        return None if o is None else {"status": o["status"], "hit": o["hit"], "source": o["source"], "reason": None}
    sid = s["place"].get("asos") or (outcomes.station({"place": s["place"]}, "asos")[0] if s["place"].get("station") else skillscore._station({"place": s["place"]}))
    if not sid:
        return {"status": "unverified", "hit": None, "source": None, "reason": "no airport near it"}
    a, b = _t(s["from_utc"]), _t(s["until_utc"])
    hit = showed(s, outcomes.parse_asos(obs.asos_text(outcomes.asos_url(sid, a, b), grib.http_get, backup=True)[0]))
    if hit is None and now < b + timedelta(days=2):
        return None
    return {"status": "unverified" if hit is None else "verified", "hit": hit, "source": f"airport reports, {sid}", "reason": "too few reports" if hit is None else None}


def run(now: datetime, run_id: str, cases: Path, root: Path, dry: bool = False, look=None) -> list[dict]:
    have, new = recorded(root), []
    for r in raised(cases):
        if r["key"] in have or now < _t(r["sign"]["until_utc"]) + timedelta(hours=1):
            continue
        try:
            o = (look or _look)(r, now)
        except Exception as e:  # noqa: BLE001 - a source that is down is asked again next run
            print(f"bb.failsigns: {r['key']}: {type(e).__name__}", file=sys.stderr)
            continue
        if o is not None:
            new.append({**r, **o, "recorded_utc": whatifs._utc(now)})
    if new and not dry:
        d = root / "skill" / "failures"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / f"{run_id}.jsonl", "a") as fh:
            fh.writelines(json.dumps(r, sort_keys=True) + "\n" for r in new)
    return new


# ----- do they earn their place -------------------------------------------------------------------------------------------------
def pairs(cases: Path, root: Path) -> list[dict]:
    """One row a briefing whose shown sign and event are both settled: did the sign show, and was the forecast on the wrong side of even?"""
    from bb import ledger
    happened = {ln["event"]: ln["hit"] for ln in ledger.read(root) if ln.get("kind") == "outcome_event" and ln.get("status") == "verified"}
    out = []
    for r in recorded(root).values():
        hit = happened.get(f"{r['case']}:{r['event']}")
        if not r["shown"] or r["status"] != "verified" or hit is None:
            continue
        try:
            asm = json.loads((cases / r["case"] / "runs" / r["run"] / "assembled.json").read_text())
            p = next(e["p_team"] for e in asm["events"] if e["event"] == r["event"])
        except (OSError, ValueError, KeyError, StopIteration):
            continue
        if p is not None:
            out.append({"key": r["key"], "sign": bool(r["hit"]), "missed": abs(p - bool(hit)) > 0.5, "p": p, "happened": bool(hit)})
    return out


def judge(rows: list[dict]) -> dict:
    """The rule written beforehand: after `briefings` briefings with at least `misses` misses, the job is dropped unless signs were commoner on the misses."""
    c = cfg()["judge"]
    miss, fine = [r["sign"] for r in rows if r["missed"]], [r["sign"] for r in rows if not r["missed"]]
    share = lambda v: round(sum(v) / len(v), 3) if v else None  # noqa: E731
    ready = len(rows) >= c["briefings"] and len(miss) >= c["misses"] and bool(fine)
    return {"briefings": len(rows), "misses": len(miss), "ready": ready} | (
        {"sign_on_misses": share(miss), "sign_on_the_rest": share(fine), "keep": share(miss) > share(fine)} if ready else {"needs": {k: c[k] for k in ("briefings", "misses")}})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bb.failsigns")
    ap.add_argument("cmd", choices=["run", "summary"])
    ap.add_argument("--run")
    ap.add_argument("--cases", default=str(config.ROOT / "cases"))
    ap.add_argument("--root", default=str(config.ROOT / "ledger"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "summary":
        print(json.dumps(judge(pairs(Path(a.cases), Path(a.root)))))
        return 0
    print(json.dumps({"ok": True, "new": len(run(datetime.now(UTC), a.run or "manual", Path(a.cases), Path(a.root), a.dry_run))}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
