"""Bluebird's numbers are saved in a dozen places in as many forms: forecasters' memos, the ledger, the models' votes, the
Weather Service's and the Blend's saved text, the measured days. This reads them all and writes one table: who said it,
the exact model and instructions behind it, the place and kind of place, the weather, how far ahead, and what happened.
It owns no facts: the table is rebuilt from the saved files each morning, so a fixed rule applies to old days too.

- Forecasters: every chance they gave, in both rounds, on briefing events and the standing questions, also in runs that
  failed later. A chance in the memo's `skill` list wins over a `judgment` on the same event (it is asked of everyone).
- Code, models and official forecasts: as bb.scoring picks them (the number in force 72, 24 and 6 hours before and at
  the start), so an hourly number counts once a stage and not forty times. Highs, lows, rain and snow amounts: bb.dayscore.
- `status`: scored, waiting, or can't be scored (with why). K-ville's odds are listed, in their own weather kind.

    python -m bb.records build [--root .]        (writes config/records.yaml out_dir, one CSV a month)
    python -m bb.records show                    (counts, as JSON)
"""

from __future__ import annotations

import argparse
import csv
import functools
import io
import json
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config

UTC = timezone.utc
FIELDS = ("who", "group", "round", "model", "instructions", "case", "run", "question", "place", "point", "area", "region", "weather",
          "start_utc", "end_utc", "made_utc", "lead_h", "lead", "spell", "line", "op", "units", "p", "value", "shown_nws", "shown_blend",
          "status", "happened", "measured", "why", "source")
KIND = {"precip_total": "rain", "snow_total": "snow", "gust_max": "wind", "wind_max": "wind", "temp_max": "high", "temp_min": "low",
        "thunder": "storms", "ice_total": "ice"}
SCREEN = {"snow": "snow", "snow_major": "snow", "wind": "wind", "cold": "low", "rain": "heavy_rain", "high": "high", "low": "low",
          "ice": "ice", "storms": "storms", "thunder": "storms"}

# bb.assemble's own fields; every run is read, also one whose briefing never went out
TEAM = {"desk_team": "p_team", "desk_baseline": "p_base", "desk_team_without_novel": "p_team_without_novel", "desk_team_full": "p_before_backstop",
        "desk_team_flat_limit": "p_team_flat_limit"}


PRIVATE = "data/records/points.yaml"          # the owner's own places: never in config, which is shared


@functools.lru_cache(maxsize=None)
def _own_points(path: Path) -> tuple[dict, ...]:
    import yaml
    return tuple((yaml.safe_load(path.read_text()) or {}).get("points") or []) if path.is_file() else ()


def cfg() -> dict:
    c = config.load("records")
    return {**c, "points": [*c["points"], *_own_points(config.ROOT / PRIVATE)]}


def _t(s: str) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(UTC)


def _utc(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _json(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


# ----- where, when, who ----------------------------------------------------------------------------
def area(lat: float, lon: float) -> tuple[str, str, str | None]:
    """(kind of place, region, the listed point it belongs to). A place near no listed point has the kind "unsorted" but
    keeps the nearest point's region within `region_km`: one storm over New York and Boston is one spell."""
    from bb.officiallog import km
    c = cfg()
    near = sorted(((km(lat, lon, p["lat"], p["lon"]), p) for p in c["points"]), key=lambda x: x[0])
    p = next((p for d, p in near if d <= p.get("km", c["km"])), None) or next((p for d, p in near if d <= c["km"]), None)
    if p:
        return p["area"], p["region"], p["name"]
    return "unsorted", near[0][1]["region"] if near and near[0][0] <= c["region_km"] else "unsorted", None


def lead_band(hours: float) -> str:
    return next(b["id"] for b in cfg()["leads"] if hours < b["under_h"])


def spell(region: str, start: datetime) -> str:
    """One region and one three-day block: storms take a day or two to pass, and its places share them."""
    c = cfg()
    d = start.astimezone(ZoneInfo(c["tz"])).date()
    n = c["spell_days"]
    return f"{region}:{date.fromordinal(d.toordinal() // n * n).isoformat()}"


def who(name: str) -> str:
    name = name.removeprefix("guidance:").removeprefix("judgment:")
    return cfg()["same_as"].get(name, name)


def group(name: str) -> str:
    """`way`: a model's snow counted another way (`ens_ecmwf_split`; bb.watchledger logs these to be scored, and no page shows them)."""
    known = cfg()["who"]
    if name not in known and re.fullmatch(r"ens_[a-z0-9]+_\w+", name) and "_".join(name.split("_")[:2]) in known:
        return "way"
    return (known.get(name) or {}).get("group", "other")


def _row(name: str, start: datetime, end: datetime | None, made: datetime, place: str, at: tuple[float, float] | None, weather: str, **kw) -> dict:
    ar, reg, point = area(*at) if at else ("unsorted", "unsorted", None)
    lead = (start - made).total_seconds() / 3600
    return {**{k: None for k in FIELDS}, "who": name, "group": group(name), "place": place, "point": point, "area": ar, "region": reg, "weather": weather,
            "start_utc": _utc(start), "end_utc": _utc(end) if end else None, "made_utc": _utc(made), "lead_h": round(lead, 1),
            "lead": lead_band(lead), "spell": spell(reg if reg != "unsorted" else place, start), "status": "waiting", **kw}


def _settle(row: dict, o: dict | None) -> dict:
    if o is None:
        return row
    if o.get("status") == "verified" and o.get("hit") is not None:
        value = o.get("value") if o.get("value") is not None else o.get("value_m")
        return {**row, "status": "scored", "happened": int(bool(o["hit"])), "measured": value}
    return {**row, "status": "not scorable", "why": o.get("reason")}


# ----- the forecasters -----------------------------------------------------------------------------
class Versions:
    """The exact model behind "opus": from the run's own record, else the only version of that family any run used that
    day (the usage records), else the family name alone, marked with a question mark."""

    def __init__(self, root: Path):
        self.days: dict[str, Counter] = {}
        for f in (root / "ops" / "runs" / "usage").glob("*.json"):
            d = _json(f) or {}
            for m, v in (d.get("by_model") or {}).items():
                if v.get("subagent_messages"):
                    self.days.setdefault(str(d.get("measured_utc"))[:10], Counter())[m] += v["subagent_messages"]

    def exact(self, alias: str | None, day: str, used: dict | None) -> str | None:
        if used and used.get("models"):
            return max(used["models"].items(), key=lambda kv: kv[1].get("output_tokens", 0))[0]
        if not alias or alias.startswith("claude-"):
            return alias
        got = [m for m in self.days.get(day, {}) if f"-{alias}-" in m]
        return got[0] if len(got) == 1 else f"{alias}?"


def chances(memo: dict) -> dict[str, float]:
    """{question: chance} from one memo: the `skill` list, and a `judgment` where that list has nothing."""
    from bb import skillq
    out = {}
    for e in memo.get("events") or []:
        try:
            out[e["id"]] = float(e["judgment"]["p"])
        except (KeyError, TypeError, ValueError):
            continue
    return {k: v for k, v in (out | skillq.answers(memo)).items() if 0 <= v <= 1}


def _question_meta(q: dict) -> dict:
    """A standing or disagreement question's own fields for a row."""
    kind = q.get("kind", "precip_total")
    pl = q["place"]
    line = q.get("line", q.get("line_m"))
    return {"start": _t(q["start_utc"]), "end": _t(q["end_utc"]), "place": pl["name"], "at": (pl["lat"], pl["lon"]), "weather": KIND[kind],
            "extra": {"line": line, "op": "<=" if kind == "temp_min" else ">=", "units": {"temp_max": "K", "temp_min": "K", "gust_max": "m/s"}.get(kind, "m"),
                      "shown_nws": q.get("p_nws"), "shown_blend": q.get("p_blend")}}


def _event_meta(e: dict) -> dict | None:
    from bb import events
    try:
        ev = events.parse(e)
    except events.EventError:
        return None
    if ev.kind not in KIND:
        return None
    th = e["threshold"]
    weather = KIND[ev.kind]
    if weather == "rain" and float(th["value"]) >= 0.0127:        # half an inch or more is a heavy rain question
        weather = "heavy_rain"
    return {"start": ev.start, "end": ev.end, "place": ev.place, "at": (ev.lat, ev.lon), "weather": weather,
            "extra": {"line": th["value"], "op": th["op"], "units": th["units"]}}


def case_rows(root: Path, outcomes: dict[str, dict], skill: dict[str, dict]) -> list[dict]:
    """Everything said inside the cases: forecasters in both rounds, the draft, and on the standing questions the Weather
    Service, the Blend and the models beside them, and the team's numbers at each step."""
    from bb import skillq
    versions, out = Versions(root), []
    for case_dir in sorted((root / "cases").glob("*")):
        q = _json(case_dir / "question.json")
        if not q:
            continue
        case = q.get("case", case_dir.name)
        side = skillq.read(case_dir) or {}
        metas = {e["id"]: m for e in q.get("events", []) if (m := _event_meta(e))}
        metas |= {k["id"]: _question_meta(k) for k in side.get("questions") or []}
        # K-ville nights are judged on the call or the freeze, not on a case event, and stay apart
        kv = str(case).startswith("kville")

        def add(name, qid, p, made, **kw):
            m = metas.get(qid)
            if m is None or p is None:
                return
            r = _row(name, m["start"], m["end"], made, m["place"], m["at"], "grace" if kv else m["weather"], case=case, question=qid, p=round(float(p), 4),
                     **m["extra"], **kw)
            out.append(_settle(r, skill.get(f"{case}:{qid}") if qid.startswith("K") else outcomes.get(f"{case}:{qid}")))

        if side.get("asked_utc"):
            at = _t(side["asked_utc"])
            for k in side.get("questions") or []:
                for name, key in (("nws", "p_nws"), ("blend", "p_blend"), ("models", "p_models")):
                    add(name, k["id"], k.get(key), at, source="skill.json")
        for run in sorted((case_dir / "runs").glob("*")):
            staff = {s["seat"]: s for s in (_json(run / "staff.json") or {}).get("seats", [])}
            used = (_json(run / "seats_used.json") or {}).get("seats") or {}
            stamp = re.search(r"(\d{8}T\d{6})Z", run.name)
            made = datetime.strptime(stamp.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=UTC) if stamp else _t(q["asked_utc"])
            for rnd, folder in ((1, run / "memos" / "r1"), (2, run / "memos" / "r2"), (1, run / "challenge")):
                for f in sorted(folder.glob("*.json")):
                    memo = None if f.name.endswith(".check.json") else _json(f)
                    if not isinstance(memo, dict):
                        continue
                    seat = memo.get("seat", f.stem)
                    u = used.get(seat) or {}
                    model = versions.exact((staff.get(seat) or {}).get("model"), _utc(made)[:10], u)
                    for qid, p in chances(memo).items():
                        add(seat, qid, p, made, round=rnd, run=run.name, model=model, instructions=u.get("instructions"),
                            source=str(f.relative_to(case_dir)))
            for f, names in (("assembled-provisional.json", {"draft": "p_team"}), ("assembled.json", TEAM)):
                for e in (_json(run / f) or {}).get("events") or []:
                    for name, key in names.items():
                        add(name, e["event"], e.get(key), made, run=run.name, source=f)
    return out


# ----- code, the models and the official forecasts -------------------------------------------------
def guidance_rows(root: Path, outcomes: dict[str, dict]) -> list[dict]:
    """Each model's own chance on a briefing's events, as saved beside the briefing."""
    out = []
    metas: dict[str, dict] = {}
    for f in sorted((root / "cases").glob("*/question.json")):
        q = _json(f) or {}
        metas |= {f"{q.get('case', f.parent.name)}:{e['id']}": m for e in q.get("events", []) if (m := _event_meta(e))}
    for f in sorted((root / "ledger" / "guidance").rglob("*.jsonl")):
        for ln in f.read_text().splitlines():
            try:
                g = json.loads(ln)
            except ValueError:
                continue
            key, m = f"{g.get('case')}:{g.get('event')}", metas.get(f"{g.get('case')}:{g.get('event')}")
            if m is None or g.get("p") is None or g["system"] == "baseline" or not str(g.get("run")).startswith("d"):
                continue
            out.append(_settle(_row(who(g["system"]), m["start"], m["end"], _t(g["recorded_utc"]), m["place"], m["at"], m["weather"], case=g["case"],
                                    question=g["event"], run=g["run"], p=g["p"], source="guidance", **m["extra"]), outcomes.get(key)))
    return out


def ledger_rows(lines: list[dict], cases: Path) -> list[dict]:
    """What bb.scoring picks from the ledger, stage by stage: the watch, the desk, the national odds, K-ville's nights."""
    from bb import scoring
    binary, _ = scoring.items(lines, cases)
    meta = scoring.case_events(cases)
    frames = {ln["event"]: ln["frame"] for ln in lines if ln.get("frame")}
    case_meta = {}
    for f in cases.glob("*/question.json"):
        q = _json(f) or {}
        case_meta |= {f"{q.get('case', f.parent.name)}:{e['id']}": m for e in q.get("events", []) if (m := _event_meta(e))}
    out, seen = [], set()
    for r in binary:
        if r["issuer"].startswith(("judgment:", "guidance:", "desk_")):    # the cases' own files have these, with more detail
            continue
        kv = r["family"] == "kville"
        ev, fr = r["event"], frames.get(r["event"]) or {}
        start = next((m["start"] for m in (meta.get(ev), scoring.frame_event(ev, fr) if fr else None) if m), None)
        if kv:
            start = datetime.combine(date.fromisoformat(r["date"]), datetime.min.time(), ZoneInfo(cfg()["tz"])).astimezone(UTC) + timedelta(hours=26)
            place, at, weather, extra = "K-ville", (36.0019, -78.9403), "grace", {}
        elif ev in case_meta:
            m = case_meta[ev]
            place, at, weather, extra = m["place"], m["at"], m["weather"], {**m["extra"], "case": ev.split(":")[0], "question": ev.split(":")[1]}
        else:
            here = fr.get("at") or {}
            if fr.get("event"):
                from bb import events
                e, pl = fr["event"], fr["event"]["place"]
                at = (pl["lat"], pl["lon"]) if pl.get("lat") is not None else _place_at(ev.split(":")[1])
                place, weather = pl.get("name") or ev.split(":")[1], KIND.get(events.classify(e), "other")
                extra = {"line": e["threshold"]["value"], "op": e["threshold"]["op"], "units": e["threshold"]["units"]}
            else:
                place = fr.get("place") or r.get("place")
                at = (here["lat"], here["lon"]) if here.get("lat") is not None else _place_at(place)
                weather, extra = SCREEN.get(str(r.get("group")), str(r.get("group"))), {}
        name = who(r["issuer"])
        if start is None or (name, r["sig"], r["made_utc"]) in seen:           # one forecast in force at two stages is one row
            continue
        seen.add((name, r["sig"], r["made_utc"]))
        out.append(_row(name, start, None, _t(r["made_utc"]), place, at, weather, **{"question": ev, **extra}, p=round(r["p"], 4), status="scored",
                        happened=int(r["y"]), source=r["family"]))
    return out


@functools.lru_cache(maxsize=None)
def _place_at(key: str | None) -> tuple[float, float] | None:
    if not key:
        return None
    m = re.fullmatch(r"(?:tp|dr|tr)-\d{8}-(\d{4})n(\d{4,5})w", key)          # a plan's own point is in its id
    if m:
        return int(m.group(1)) / 100, -int(m.group(2)) / 100
    p = config.load("places")["places"].get(key)
    if not p:                    # the daily skill questions' airports are scored too, and only their own list has them all
        p = next((q for q in config.load("skillq")["fixed"]["places"] if f"k{q['asos'].lower()}" == key), None)
    if not p:                    # the far end of a drive, flight or train has the plan's id with "-to" (bb.plans)
        from bb import plans
        plan = plans.read_registry(config.ROOT).get(key.removesuffix("-to")) or {}
        p = plan.get("to") if key.endswith("-to") else plan.get("place")
    return (p["lat"], p["lon"]) if p and p.get("lat") is not None else None


def amount_rows(root: Path) -> list[dict]:
    """Highs, lows, rain and snow amounts at the home and trip places, from the daily scoreboard."""
    from bb import dayscore
    c, out = dayscore.cfg(), []
    for r in dayscore.scored(root):
        tz = ZoneInfo(c["tz"])
        d = date.fromisoformat(r["date"])
        start = datetime(d.year, d.month, d.day, 7, tzinfo=tz).astimezone(UTC) - (timedelta(hours=12) if r["var"] == "low" else timedelta(0))
        out.append(_row(who(r["who"]), start, None, _t(r["made_utc"]), r["place"], _place_at(r["place"]), r["var"], question=f"{r['place']}:{r['date']}:{r['var']}",
                        value=round(r["value"], 5), units="K" if r["var"] in ("high", "low") else "m", status="scored",
                        measured=round(r["truth"], 5), source="daily scoreboard"))
    return out


# ----- the table -----------------------------------------------------------------------------------
def build(root: Path | None = None) -> list[dict]:
    from bb import ledger, skillscore
    root = root or config.ROOT
    lines = ledger.read(root / "ledger")
    outcomes = {ln["event"]: ln for ln in lines if ln.get("kind") == "outcome_event"}
    rows = (case_rows(root, outcomes, skillscore.recorded(root / "ledger")) + guidance_rows(root, outcomes)
            + ledger_rows(lines, root / "cases") + amount_rows(root))
    return sorted(rows, key=lambda r: (r["start_utc"], r["who"], r["made_utc"], str(r["question"]), r["round"] or 0, str(r["run"])))


def write(rows: list[dict], root: Path | None = None) -> list[Path]:
    from bb.output import atomic_write
    folder = (root or config.ROOT) / cfg()["out_dir"]
    months: dict[str, list[dict]] = {}
    for r in rows:
        months.setdefault(r["start_utc"][:7], []).append(r)
    out = []
    folder.mkdir(parents=True, exist_ok=True)
    for m, rs in sorted(months.items()):
        buf = io.StringIO()
        w = csv.DictWriter(buf, FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rs)
        atomic_write(folder / f"{m}.csv", buf.getvalue().encode())
        out.append(folder / f"{m}.csv")
    return out


def counts(rows: list[dict]) -> dict:
    return {"rows": len(rows), "status": dict(Counter(r["status"] for r in rows)), "who": dict(Counter(r["who"] for r in rows).most_common()),
            "unsorted": sorted({str(r["place"]) for r in rows if r["area"] == "unsorted"}),
            "unnamed": sorted({r["who"] for r in rows if r["group"] == "other"})}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.records")
    ap.add_argument("cmd", choices=["build", "show"])
    ap.add_argument("--root", default=str(config.ROOT))
    a = ap.parse_args(argv)
    rows = build(Path(a.root))
    if a.cmd == "build":
        write(rows, Path(a.root))
    print(json.dumps({"ok": True, **counts(rows)}, indent=1 if a.cmd == "show" else None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
