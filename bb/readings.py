"""Rigor addendum R9 and Product Document section 19 ("Logging protocol", "Context stored with
each reading"). The page writes each reading to the `taps` collection as a `reading` tap
(app/schema.md). A run reads the taps, and this module turns each valid reading into one
record under data/kville/readings/, once per tap_id:

- the night it belongs to (evening date, Eastern), the whole °F the app showed (`app_f`, kept
  as typed because it is the observation) and the same value in kelvin (`temp_k`, for code);
- whether it falls in the offset window (21:00-02:00 Eastern) and whether it was prompted
  (within tolerance of 21:30 or 23:30) or spontaneous; spontaneous readings stay out of the fit
  unless a sensitivity check shows no difference (section 19);
- empty context fields (KRDU 5-minute, RTMA/RTMA-RU at the K-ville point, ECONet DURH 2 m and
  9 m, Synoptic stations near Cameron), filled by code afterwards from archives.

    python -m bb.readings ingest --run RUN --listing-dir out/taps/taps [--root data/kville/readings]
    python -m bb.readings night --night YYYY-MM-DD [--out out/readings.json]   # for bb ledger readings
    python -m bb.readings context --run RUN [--now UTC]   # level 4.2: context for each reading (bb.readctx)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import cards, config, ledger, units

ROOT = Path("data/kville/readings")
CONTEXT_FIELDS = ("krdu_k", "rtma_k", "rtma_ru_k", "econet_durh_2m_k", "econet_durh_9m_k", "synoptic")


class Invalid(ValueError):
    pass


def _cfg() -> dict:
    return config.load("kville")["readings"]


def _tz() -> ZoneInfo:
    return ZoneInfo(config.load("kville")["tz"])


def _mins(hm: str) -> int:
    h, m = hm.split(":")
    return int(h) * 60 + int(m)


def tag(read: datetime, cfg: dict | None = None) -> dict:
    """Night, window and prompted/spontaneous for one reading time (UTC)."""
    cfg = cfg or _cfg()
    loc = read.astimezone(_tz())
    night = ledger.night_of(read)
    # minutes since the night's evening midnight-start, so 01:00 next morning is 25 h
    m = loc.hour * 60 + loc.minute + (24 * 60 if loc.date() > night else 0)
    lo, hi = (_mins(t) for t in cfg["window_local"])
    hi += 24 * 60 if hi <= lo else 0
    prompt = None
    for p in cfg["prompts_local"]:
        pm = _mins(p) + (24 * 60 if _mins(p) < 12 * 60 else 0)
        if abs(m - pm) <= cfg["tolerance_min"]:
            prompt = p
    return {"night": night.isoformat(), "local": loc.strftime("%H:%M"), "in_window": lo <= m <= hi,
            "tag": "prompted" if prompt else "spontaneous", "prompt": prompt}


def record(tap: dict, run_id: str, cfg: dict | None = None) -> dict:
    """One reading record from a valid reading tap. Raises Invalid on an implausible value."""
    cfg = cfg or _cfg()
    lo, hi = cfg["app_f_range"]
    if not lo <= tap["app_f"] <= hi:
        raise Invalid(f"app_f {tap['app_f']} outside {lo}..{hi} °F (likely a typo)")
    if tap["location"] not in cfg["locations"]:
        raise Invalid(f"location {tap['location']} not in config")
    read = cards.parse_utc(tap["read_utc"], "read_utc")
    rec = {"kind": "app_reading", "tap_id": tap["tap_id"], "read_utc": tap["read_utc"],
           "tapped_utc": tap["tapped_utc"], "app_f": tap["app_f"],
           "temp_k": round(units.f_to_k(tap["app_f"]), 3), "location": tap["location"],
           **tag(read, cfg), "source": "hand", "run_id": run_id,
           "context": {k: None for k in CONTEXT_FIELDS}, "context_status": "pending"}
    rec["hash"] = hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()[:16]
    return rec


def read_all(root: Path = ROOT) -> list[dict]:
    files = sorted(root.glob("*/*/*/*.jsonl"))
    return [json.loads(t) for f in files for t in f.read_text().splitlines() if t.strip()]


def ingest(listing: list, run_id: str, root: Path = ROOT) -> dict:
    """Write new reading records (one file per run, under the night's date). Idempotent by tap_id."""
    valid, rejected = cards.sort_taps(listing)
    seen = {r["tap_id"] for r in read_all(root)}
    cfg = _cfg()
    new: list[dict] = []
    for t in sorted((t for t in valid if t["kind"] == "reading"), key=lambda x: x["read_utc"]):
        if t["tap_id"] in seen:
            continue
        try:
            new.append(record(t, run_id, cfg))
        except Invalid as e:
            rejected.append({"doc": t, "reason": str(e)})
        seen.add(t["tap_id"])
    by_night: dict[str, list[dict]] = {}
    for r in new:
        by_night.setdefault(r["night"], []).append(r)
    written = []
    for night, rs in sorted(by_night.items()):
        d = date.fromisoformat(night)
        f = root / f"{d:%Y/%m/%d}" / f"{run_id}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("a") as fh:
            for r in rs:
                fh.write(json.dumps(r, sort_keys=True) + "\n")
        written.append(str(f))
    rej_readings = [r for r in rejected if isinstance(r.get("doc"), dict) and r["doc"].get("kind") == "reading"]
    return {"new": len(new), "files": written, "rejected": rej_readings}


def for_night(night: date, root: Path = ROOT) -> list[dict]:
    """Readings of one night in the shape `bb ledger readings` takes: read_utc and temp_k."""
    return [{"read_utc": r["read_utc"], "temp_k": r["temp_k"], "location": r["location"], "tag": r["tag"]}
            for r in sorted(read_all(root), key=lambda x: x["read_utc"]) if r["night"] == night.isoformat()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb readings", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("ingest")
    i.add_argument("--run", required=True)
    i.add_argument("--listing-dir", type=Path, required=True)
    i.add_argument("--root", type=Path, default=ROOT)
    n = sub.add_parser("night")
    n.add_argument("--night", required=True)
    n.add_argument("--out", type=Path, default=Path("out/readings.json"))
    n.add_argument("--root", type=Path, default=ROOT)
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "context":
        from bb import readctx
        return readctx.main(argv[1:])
    sub.add_parser("context", help="fill each reading's context (bb.readctx)")
    args = ap.parse_args(argv)
    if args.cmd == "ingest":
        res = ingest(cards.load_listing_dir(args.listing_dir), args.run, args.root)
        print(json.dumps(res, indent=1))
        return 0
    rs = for_night(date.fromisoformat(args.night), args.root)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(rs, indent=1))
    print(f"{len(rs)} readings for {args.night} -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
