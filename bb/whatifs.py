"""The Wildcard's job is to name outcomes nobody framed, in words. Words can't be scored, so its brief also asks for up to
`max` of them as numbers: what, where, when, the line, and its chance. They go in the memo's `seat_extra.checkable`,
are logged only, and are settled by the same rules as every other event (bb.outcomes.decide) or, for a warning, by
whether the Weather Service issued one for the place (bb.vtec). An item that can't be read is dropped, never the memo.

    python -m bb.whatifs --run RUN [--dry-run]     (settle what is over; one line each in ledger/skill/whatifs/<run>.jsonl)
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import config

UTC = timezone.utc
# kind -> (event kind, variable, statistic, op, display unit or None, units kind, SI unit)
KINDS = {"rain": ("precip_total", "precipitation_amount", "total", ">=", "in", "length", "m"),
         "snow": ("snow_total", "snow_depth_new", "total", ">=", "in", "length", "m"),
         "gust": ("gust_max", "wind_gust", "max", ">=", "mph", "speed", "m/s"),
         "high": ("temp_max", "air_temperature", "max", ">=", "degF", "temperature", "K"),
         "low": ("temp_min", "air_temperature", "min", "<=", "degF", "temperature", "K"),
         "thunder": ("thunder", "thunderstorm", "any", ">=", None, None, "1")}
WARNINGS = {"flood": {"FL", "FA", "FF"}, "coastal flood": {"CF"}, "high wind": {"HW"}, "winter storm": {"WS", "BZ", "IS"},
            "severe storm": {"SV"}, "tornado": {"TO"}, "extreme cold": {"EC", "WC"}, "extreme heat": {"XH", "EH"}}
MAX = 3
MAX_DAYS = 10


def _t(s: str) -> datetime:
    t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("no time zone")
    return t.astimezone(UTC)


def _utc(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def section(q: dict) -> str:
    """The ask in the Wildcard's brief."""
    ids = ", ".join(e["id"] for e in q.get("events", []))
    kinds = "`rain` (inches), `snow` (inches), `gust` (mph), `high` or `low` (°F), `thunder` (no line), `warning`"
    return ("\n## Your what-ifs, in a form that can be checked\n\n"
            f"What you raise only counts later if code can tell whether it happened. So put up to {MAX} of your what-ifs, the ones "
            "nobody framed, in `seat_extra.checkable` as well, each with your honest chance. Good ones are outcomes a reader "
            "would be sorry to have missed, not near-certainties or a restated event. Example: "
            '`{"kind": "gust", "at": "E1", "line": 60, "start_utc": "2027-01-09T00:00:00Z", "end_utc": "2027-01-09T12:00:00Z", '
            '"p": 0.1, "text": "a late burst of wind after the event closes"}`. '
            f"`kind` is one of {kinds}. `at` is the event whose place you mean ({ids}). For `warning`, `line` is one of "
            f"{', '.join(WARNINGS)}: it happened if the Weather Service had one in effect there. Logged only; leave the list "
            "out when nothing fits.\n")


def read(memo: dict) -> list[dict]:
    """The usable items of a Wildcard memo, in SI."""
    from bb import units
    extra = memo.get("seat_extra") or {}
    raw = extra.get("checkable") or (extra.get("unexpected") or {}).get("checkable") or []
    out = []
    for i, x in enumerate(raw if isinstance(raw, list) else []):
        try:
            a, b, p = _t(x["start_utc"]), _t(x["end_utc"]), float(x["p"])
            if not (0 <= p <= 1 and a < b <= a + timedelta(days=MAX_DAYS)):
                continue
            item = {"n": i + 1, "kind": x["kind"], "at": str(x["at"]), "start_utc": _utc(a), "end_utc": _utc(b), "p": p,
                    "text": str(x.get("text") or "")[:200]}
            if x["kind"] == "warning":
                if x["line"] not in WARNINGS:
                    continue
                item["line"] = x["line"]
            elif x["kind"] == "thunder":
                item["line"] = 1.0
            else:
                _, _, _, _, unit, dim, _ = KINDS[x["kind"]]
                item["line"] = round(units.to_si(float(x["line"]), unit, dim), 6)
        except (KeyError, TypeError, ValueError):
            continue
        out.append(item)
    return out[:MAX]


def raised(cases: Path) -> list[dict]:
    """Every checkable what-if on file, with its place: the case's last memo by the Wildcard."""
    out = []
    for f in sorted(cases.glob("*/runs/*/challenge/wildcard.json")):
        case_dir = f.parents[3]
        try:
            memo, q = json.loads(f.read_text()), json.loads((case_dir / "question.json").read_text())
        except (OSError, ValueError):
            continue
        at = {e["id"]: e.get("place") or {} for e in q.get("events", [])}
        for x in read(memo):
            if (pl := at.get(x["at"])) and pl.get("lat") is not None:
                out.append({**x, "key": f"{case_dir.name}:{f.parents[1].name}:W{x['n']}", "case": case_dir.name,
                            "run": f.parents[1].name, "place": pl, "made_utc": memo.get("issued_utc") or q.get("asked_utc")})
    return out


def recorded(root: Path) -> dict[str, dict]:
    out = {}
    for f in sorted((root / "skill" / "whatifs").glob("*.jsonl")):
        for line in f.read_text().splitlines():
            try:
                r = json.loads(line)
                out[r["key"]] = r
            except (ValueError, KeyError):
                continue
    return out


def _warned(x: dict, now: datetime) -> dict | None:
    """Did the Weather Service have that warning in effect at the place in the window? None = ask again next run."""
    from bb import nwsapi, vtec
    if now < _t(x["end_utc"]) + timedelta(hours=1):
        return None
    pt = nwsapi._get(f"{nwsapi.API}/points/{x['place']['lat']:.4f},{x['place']['lon']:.4f}")["properties"]
    a, b = _t(x["start_utc"]), _t(x["end_utc"])
    rows = []
    for k in ("forecastZone", "county"):
        if pt.get(k):
            rows += vtec.events(pt[k].rsplit("/", 1)[-1], a.date() - timedelta(days=3), b.date() + timedelta(days=1))
    hit = [r for r in rows if r["phenomena"] in WARNINGS[x["line"]] and r["significance"] == "W" and r["issue_utc"]
           and r["issue_utc"] < b and (r["expire_utc"] or b) > a]
    return {"status": "verified", "hit": bool(hit), "value": None, "source": "NWS warnings (VTEC)", "reason": None}


def _measured(x: dict, now: datetime) -> dict | None:
    from bb import outcomes, skillscore
    kind, var, stat, op, _, _, unit = KINDS[x["kind"]]
    pl = {k: v for k, v in x["place"].items() if v is not None}
    if not pl.get("asos") and (sid := skillscore._station({"place": pl})):
        pl["asos"] = sid
    return outcomes.decide({"id": x["key"], "place": {"kind": "point", **pl}, "variable": var, "statistic": stat,
                            "window": {"start_utc": x["start_utc"], "end_utc": x["end_utc"], "tz": "America/New_York"},
                            "threshold": {"op": op, "value": x["line"], "units": unit}}, kind, now)


def run(now: datetime, run_id: str, cases: Path, root: Path, dry: bool = False, settle=None) -> list[dict]:
    have, new = recorded(root), []
    for x in raised(cases):
        if x["key"] in have or now < _t(x["end_utc"]):
            continue
        try:
            o = settle(x) if settle else _warned(x, now) if x["kind"] == "warning" else _measured(x, now)
        except Exception as e:  # noqa: BLE001 - a source that is down is asked again next run
            print(f"bb.whatifs: {x['key']}: {type(e).__name__}", file=sys.stderr)
            continue
        if o is not None:
            new.append({**{k: x[k] for k in ("key", "case", "run", "kind", "at", "line", "start_utc", "end_utc", "p", "text", "place",
                                             "made_utc")}, **{k: o.get(k) for k in ("status", "hit", "value", "source", "reason")},
                        "recorded_utc": _utc(now)})
    if new and not dry:
        d = root / "skill" / "whatifs"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / f"{run_id}.jsonl", "a") as fh:
            fh.writelines(json.dumps(r, sort_keys=True) + "\n" for r in new)
    return new


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bb.whatifs")
    ap.add_argument("--run", required=True)
    ap.add_argument("--cases", default=str(config.ROOT / "cases"))
    ap.add_argument("--root", default=str(config.ROOT / "ledger"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    print(json.dumps({"ok": True, "new": len(run(datetime.now(UTC), a.run, Path(a.cases), Path(a.root), a.dry_run))}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
