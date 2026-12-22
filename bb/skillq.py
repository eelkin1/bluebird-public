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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config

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


def pick(now: datetime, places: list[dict] | None = None, nws=None, ens=None) -> tuple[list[dict], list[str]]:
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
    for pl in places[: int(c.get("max_places", 4))]:
        try:
            per = candidates(nws(pl["lat"], pl["lon"]), now, float(c["horizon_h"]))
        except Exception as e:  # noqa: BLE001 - one place failing is a gap
            gaps.append(f"{pl['name']}: Weather Service forecast: {type(e).__name__}: {e}"[:160])
            continue
        if not per:
            continue
        wins = [(str(i), p["start"], p["end"]) for i, p in enumerate(per)]
        shares, g = ens(pl["lat"], pl["lon"], wins)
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
    for n, q in enumerate(qs, 1):
        q["id"] = f"K{n}"
    return qs, gaps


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


def brief_section(doc: dict | None, seat: str) -> str:
    """The side question appended to an analyst's brief ("" when there are none or the seat isn't an analyst)."""
    if not doc or not doc.get("questions") or seat not in cfg().get("seats", []):
        return ""
    lines = ["", "## Side question: one number each, scored later", "",
             "Where the models and the Weather Service disagree, Bluebird is measuring whose number is better, yours "
             "included. For each question give your own chance in your memo's `skill` list, for example "
             '`"skill": [{"q": "K1", "p": 0.35}]`. One number each from what you read anyway; no argument, no move. '
             "It never reaches the briefing and is scored once the period is over. Skip a question you know nothing "
             "about.", ""]
    for q in doc["questions"]:
        votes = ", ".join(f"{k} {round(v * 100)}%" for k, v in q["votes"].items())
        lines.append(f"- **{q['id']}**: measurable rain or snow (0.01 in or more) at {q['place']['name']}, "
                     f"{q['period']} ({_local(q['start_utc'])} to {_local(q['end_utc'])}). Models "
                     f"{round(q['p_models'] * 100)}% ({votes}); Weather Service {round(q['p_nws'] * 100)}%.")
    return "\n".join(lines) + "\n"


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
