"""bb ledger: K-ville predictions and outcomes, append-only (level 2.4 segment 13).

Product Document section 21 ("The ledger") and section 19 ("Outcomes"). Lines go to run-unique
files `ledger/YYYY/MM/DD/<run_id>.jsonl` (UTC date of the run); each carries `desk_version`
and a content hash (`sha256` of the line's canonical JSON without the hash), which
`verify` checks (the basis of `bb selfcheck`). A run writes only its own file, so two runs
never touch the same file; `*.jsonl` merges by union.

Line kinds:

    python -m bb.ledger predict --run RUN [--grace out/grace.json]
    python -m bb.ledger twc --run RUN --forecast out/twc_forecast.json
    python -m bb.ledger taps --run RUN --listing-dir out/taps/taps
    python -m bb.ledger readings --run RUN --night YYYY-MM-DD --readings out/readings.json
    python -m bb.ledger verify [--date YYYY-MM-DD]
    python -m bb.ledger score [--final]     (Bluebird vs TWC, bb.livecomp)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import backtest, cards, config, runmeta

ROOT = Path("ledger")
KINDS = ("prediction", "twc_forecast", "outcome_phys", "outcome_call", "outcome_check", "outcome_event", "vote")
CHECKPOINTS = ("s", "by_2am")


class Invalid(ValueError):
    pass


def _tz() -> str:
    return config.load("climo")["night"]["tz"]


def canonical(line: dict) -> str:
    return json.dumps({k: v for k, v in line.items() if k != "hash"}, sort_keys=True, separators=(",", ":"))


def stamp(line: dict) -> dict:
    return {**line, "hash": hashlib.sha256(canonical(line).encode()).hexdigest()}


def path_for(run_id: str, now: datetime, root: Path = ROOT) -> Path:
    if not runmeta.valid_run_id(run_id):
        raise Invalid(f"bad run id {run_id!r}")
    return root / f"{now:%Y}" / f"{now:%m}" / f"{now:%d}" / f"{run_id}.jsonl"


def append(lines: list[dict], run_id: str, now: datetime, version: str | None = None,
           root: Path = ROOT) -> Path:
    """Stamp and append lines to this run's own file (never another run's)."""
    p = path_for(run_id, now, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    v = version or cards.desk_version()
    with open(p, "a", encoding="utf-8") as f:
        for ln in lines:
            if ln.get("kind") not in KINDS:
                raise Invalid(f"unknown kind {ln.get('kind')!r}")
            f.write(json.dumps(stamp({**ln, "run_id": run_id, "written_utc": cards.utc_text(now),
                                      "desk_version": v}), sort_keys=True) + "\n")
    return p


def read(root: Path = ROOT, day: date | None = None) -> list[dict]:
    files = sorted((root / f"{day:%Y/%m/%d}").glob("*.jsonl") if day else root.glob("*/*/*/*.jsonl"))
    return [json.loads(t) for f in files for t in f.read_text().splitlines() if t.strip()]


def verify(root: Path = ROOT, day: date | None = None) -> list[str]:
    """Problems found: a line whose hash doesn't match its content."""
    bad = []
    files = sorted((root / f"{day:%Y/%m/%d}").glob("*.jsonl") if day else root.glob("*/*/*/*.jsonl"))
    for f in files:
        for i, t in enumerate(f.read_text().splitlines(), 1):
            if not t.strip():
                continue
            ln = json.loads(t)
            if ln.get("hash") != hashlib.sha256(canonical(ln).encode()).hexdigest():
                bad.append(f"{f}:{i} hash mismatch")
    return bad


# ----- predictions -------------------------------------------------------------------------
def predictions_from_grace(rec: dict) -> list[dict]:
    """bb_baseline lines from `out/grace.json` (gap nights are recorded as gaps, no number)."""
    out = []
    for n in rec["nights"]:
        base = {"kind": "prediction", "issuer": "bb_baseline", "event": "kville_grace_a",
                "night": n["night"], "lead": n["lead"], "made_utc": rec["issued_utc"]}
        if n["status"] != "ok":
            out.append({**base, "status": "gap", "reason": n.get("reason", "")})
            continue
        p = n["payload"]
        out.append({**base, "status": "ok", "p_raw": round(n["number_a"], 4), "p_displayed": min(100, max(0, p["number_a_pct"])),
                    "p_rounded": p["number_a_pct"],
                    "paths": {k: round(v, 4) for k, v in n.get("paths", {}).items()} or p["split_pct"],
                    "dominant": p["dominant"], "number_b": None if p["number_b_pct"] is None else p["number_b_pct"],
                    "q_s": n["q_s"], "q_06": n["q_06"], "confidence": p["confidence"],
                    "rank": p.get("rank"), "paths_unavailable": p.get("paths_unavailable", []),
                    "model": p.get("night1_model") or p.get("lead_model")})
        for name, q in (n.get("shadow") or {}).items():
            line = {"kind": "prediction", "issuer": f"kville_q_{name}", "event": "kville_grace_q",
                    "night": n["night"], "lead": n["lead"], "made_utc": rec["issued_utc"],
                    "shipped": name == (p.get("night1_model") or p.get("lead_model"))}
            out.append({**line, "status": "gap"} if q is None else {**line, "status": "ok", "p_raw": q})
    return out


def desk_lines(assembled: dict, baseline: dict, staff: dict | None, memos: dict[str, dict],
               made_utc: str) -> list[dict]:
    """Prediction lines for a desk case (level 3.2): one per event and issuer."""
    from bb import render as _render
    case = assembled["case"]
    models = {s["seat"]: s["model"] for s in (staff or {}).get("seats", [])}
    out = []

    def line(event, issuer, p, **extra):
        base = {"kind": "prediction", "issuer": issuer, "event": f"{case}:{event}",
                "made_utc": made_utc, "label": assembled.get("label")}
        if p is None:
            return {**base, "status": "gap", **extra}
        return {**base, "status": "ok", "p_raw": round(p, 4), "p_displayed": _render.display_pct(p), **extra}

    for e in baseline.get("events", []):
        out.append(line(e["event"], "desk_baseline", e.get("p_base"), basis=e.get("basis")))
    for e in assembled.get("events", []):
        out.append(line(e["event"], "desk_team", e.get("p_team"),
                        backstop_hit=e.get("backstop_hit"),
                        moves=[{"seat": m.get("seat"), "code": m["mechanism_code"], "status": m.get("status")}
                               for m in e.get("moves", [])]))
        out.append(line(e["event"], "desk_team_without_novel", e.get("p_team_without_novel")))
        out.append(line(e["event"], "desk_team_full", e.get("p_before_backstop")))
        out.append(line(e["event"], "desk_team_flat_limit", e.get("p_team_flat_limit"),
                        limit_logodds=e.get("flat_limit_logodds")))
    for seat, memo in sorted(memos.items()):
        for e in memo.get("events", []):
            j = e.get("judgment")
            if j:
                out.append(line(e["id"], f"judgment:{seat}", j["p"], model=models.get(seat)))
    return out


def twc_lines(fc: dict) -> list[dict]:
    """The app's forecast lines for nights 1-7. `fc` = {made_utc, location, nights: [{night, lead,
    low_k, hourly: [[valid_utc, temp_k], ...]}]}; SI only (the fetcher converts)."""
    out = []
    for n in fc["nights"]:
        date.fromisoformat(n["night"])
        if not 1 <= int(n["lead"]) <= 7:
            raise Invalid("lead must be 1-7")
        hourly = [[cards.utc_text(cards.parse_utc(t, "hourly")), round(float(k), 2)] for t, k in n.get("hourly", [])]
        if any(not 180 < k < 340 for _, k in hourly) or (n.get("low_k") is not None and not 180 < n["low_k"] < 340):
            raise Invalid("TWC temperatures must be kelvin")
        out.append({"kind": "twc_forecast", "issuer": "twc", "night": n["night"], "lead": int(n["lead"]),
                    "made_utc": cards.utc_text(cards.parse_utc(fc["made_utc"], "made_utc")),
                    "location": fc.get("location", "27708"),
                    "low_k": None if n.get("low_k") is None else round(float(n["low_k"]), 2), "hourly": hourly})
    return out


# ----- outcomes ----------------------------------------------------------------------------
def checkpoint_times(night: date) -> dict[str, datetime]:
    tz = _tz()
    return {"s": backtest.checkpoint_utc(night, backtest.shift_start(night), tz),
            "by_2am": backtest.checkpoint_utc(night, "02:00", tz)}


def night_of(t: datetime) -> date:
    """The night (evening date) a moment belongs to: before noon local is the previous night."""
    loc = t.astimezone(ZoneInfo(_tz()))
    return loc.date() - timedelta(days=1) if loc.hour < 12 else loc.date()


def phys_lines(night: date, readings: list[dict], evidence: str, context: dict | None = None) -> list[dict]:
    """E_phys at each checkpoint from the coldest reading 18:00 to the checkpoint, at both lines
    (below 32.5 °F and below 31.5 °F"""
    if evidence not in ("logger", "readings"):
        raise Invalid("evidence is logger or readings")
    lines = backtest.lines_k()
    w32 = float(config.load("kville")["threshold"]["w32"])
    start = backtest.checkpoint_utc(night, "18:00", _tz())
    rs = sorted((cards.parse_utc(r["read_utc"], "read_utc"), float(r["temp_k"])) for r in readings)
    out = []
    for c, end in checkpoint_times(night).items():
        sel = [k for t, k in rs if start <= t <= end]
        cr = {}
        for h in ("h32", "h31"):
            hit = any(k < lines[h] for k in sel)
            cr[h] = hit if (hit or evidence == "logger") else None
        if cr["h31"] and cr["h32"] is None:
            cr["h32"] = True                               # below 31.5 is below 32.5
        y = None if None in cr.values() else round(w32 * cr["h32"] + (1 - w32) * cr["h31"], 4)
        out.append({"kind": "outcome_phys", "event": "kville_e_phys", "night": night.isoformat(), "checkpoint": c,
                    "checkpoint_utc": cards.utc_text(end), "crossed_h32": cr["h32"], "crossed_h31": cr["h31"],
                    "y": y, "w32": w32, "evidence": evidence, "readings": len(sel),
                    "min_k": round(min(sel), 2) if sel else None, "context": context or {}})
    return out


def logged_tap_ids(root: Path = ROOT) -> set[str]:
    return {ln["tap_id"] for ln in read(root) if ln.get("kind") in ("outcome_call", "outcome_check")}


def call_lines(taps: list[dict], seen: set[str]) -> list[dict]:
    """"""
    out = []
    for t in sorted(taps, key=lambda x: x["tapped_utc"]):
        if t["tap_id"] in seen:
            continue
        if t["kind"] == "unknown":
            tapped = cards.parse_utc(t["tapped_utc"], "tapped_utc")
            out.append({"kind": "outcome_check", "event": "kville_unknown",
                        "night": (t["nights"][0] if t.get("nights") else night_of(tapped).isoformat()),
                        "tap_id": t["tap_id"], "tapped_utc": t["tapped_utc"]})
            seen.add(t["tap_id"])
            continue
        if t["kind"] == "catchup_check":
            tapped = cards.parse_utc(t["tapped_utc"], "tapped_utc")
            out.append({"kind": "outcome_check", "event": "kville_catchup_dryrun",
                        "night": (t["nights"][0] if t.get("nights") else night_of(tapped).isoformat()),
                        "tap_id": t["tap_id"], "tapped_utc": t["tapped_utc"]})
            seen.add(t["tap_id"])
            continue
        if t["kind"] == "not_yet":
            tapped = cards.parse_utc(t["tapped_utc"], "tapped_utc")
            out.append({"kind": "outcome_check", "event": "kville_not_yet", "night": night_of(tapped).isoformat(),
                        "tap_id": t["tap_id"], "tapped_utc": t["tapped_utc"]})
            seen.add(t["tap_id"])
            continue
        if t["kind"] != "grace":
            continue
        tapped = cards.parse_utc(t["tapped_utc"], "tapped_utc")
        called = cards.parse_utc(t["called_utc"], "called_utc") if t.get("called_utc") else tapped
        until = cards.parse_utc(t["until_utc"], "until_utc") if t.get("until_utc") else None
        nights = [date.fromisoformat(n) for n in t["nights"]] if t.get("nights") else [night_of(called)]
        reason = t.get("reason")
        weather = None if reason is None else reason in cards.WEATHER_REASONS
        for night in nights:
            for c, end in checkpoint_times(night).items():
                on = bool(t["value"]) and called <= end and (until is None or until >= end)
                out.append({"kind": "outcome_call", "event": "kville_e_call", "night": night.isoformat(),
                            "checkpoint": c, "checkpoint_utc": cards.utc_text(end), "called": on,
                            "reason": reason, "weather": weather, "tap_id": t["tap_id"],
                            "tapped_utc": t["tapped_utc"], "called_utc": cards.utc_text(called) if t["value"] else None,
                            "until_utc": t.get("until_utc"),
                            "night_source": "tap" if t.get("nights") else "clock",
                            "time_source": "called_utc" if t.get("called_utc") else "tapped_utc"})
        seen.add(t["tap_id"])
    return out


def vote_lines(taps: list[dict], lines: list[dict]) -> list[dict]:
    """One line for each new useful / not tap on a briefing (step 4 P1). Never an outcome."""
    seen = {ln.get("tap_id") for ln in lines if ln.get("kind") == "vote"}
    return [{"kind": "vote", "event": f"vote:{t['case']}", "case": t["case"], "useful": t["value"], "tap_id": t["tap_id"],
             "tapped_utc": t["tapped_utc"]} for t in sorted(taps, key=lambda t: t["tapped_utc"])
            if t["kind"] == "vote" and t["tap_id"] not in seen]


def votes(lines: list[dict]) -> dict[str, bool]:
    """"""
    got = sorted((ln for ln in lines if ln.get("kind") == "vote"), key=lambda ln: (ln["tapped_utc"], ln["tap_id"]))
    return {ln["case"]: bool(ln["useful"]) for ln in got}


def latest_calls(lines: list[dict]) -> list[dict]:
    """E_call lines with corrections applied: for each night and checkpoint the latest tap
    (by tapped_utc, then tap_id) wins, so a "No grace" tapped after a mistaken "Grace" (or the
    reverse) replaces it. The ledger keeps every line; scoring reads through this (JC-26)."""
    best: dict[tuple[str, str], dict] = {}
    for ln in lines:
        if ln.get("kind") != "outcome_call":
            continue
        k = (ln["night"], ln["checkpoint"])
        if k not in best or (ln["tapped_utc"], ln["tap_id"]) >= (best[k]["tapped_utc"], best[k]["tap_id"]):
            best[k] = ln
    return [best[k] for k in sorted(best)]


# ----- command -----------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb ledger", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("predict", "twc", "taps", "readings"):
        s = sub.add_parser(name)
        s.add_argument("--run", required=True)
        s.add_argument("--root", type=Path, default=ROOT)
    sub.choices["predict"].add_argument("--grace", type=Path, default=Path("out/grace.json"))
    sub.choices["twc"].add_argument("--forecast", type=Path, required=True)
    sub.choices["taps"].add_argument("--listing-dir", type=Path, required=True)
    sub.choices["readings"].add_argument("--night", required=True)
    sub.choices["readings"].add_argument("--readings", type=Path, required=True)
    sub.choices["readings"].add_argument("--evidence", default="readings", choices=("logger", "readings"))
    v = sub.add_parser("verify")
    v.add_argument("--date")
    v.add_argument("--root", type=Path, default=ROOT)
    sc = sub.add_parser("score", help="Bluebird vs The Weather Channel (prereg 2.4 amendment 4)")
    sc.add_argument("--final", action="store_true")
    sc.add_argument("--root", type=Path, default=ROOT)
    args = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    if args.cmd == "score":
        from bb import livecomp
        return livecomp.main(["--root", str(args.root)] + (["--final"] if args.final else []))
    try:
        if args.cmd == "verify":
            bad = verify(args.root, date.fromisoformat(args.date) if args.date else None)
            print("ledger ok" if not bad else "\n".join(bad))
            return 0 if not bad else 1
        if args.cmd == "predict":
            lines = predictions_from_grace(json.loads(args.grace.read_text()))
        elif args.cmd == "twc":
            lines = twc_lines(json.loads(args.forecast.read_text()))
        elif args.cmd == "taps":
            valid, rejected = cards.sort_taps(cards.load_listing_dir(args.listing_dir))
            for r in rejected:
                print(f"tap rejected: {r['reason']}", file=sys.stderr)
            lines = call_lines(valid, logged_tap_ids(args.root)) + vote_lines(valid, read(args.root))
        else:
            lines = phys_lines(date.fromisoformat(args.night), json.loads(args.readings.read_text()), args.evidence)
        if not lines:
            print("ledger: nothing new")
            return 0
        p = append(lines, args.run, now, root=args.root)
        print(f"ledger: {len(lines)} {args.cmd} lines -> {p}")
        return 0
    except (Invalid, cards.Invalid, KeyError, ValueError) as e:
        print(f"bb ledger: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
