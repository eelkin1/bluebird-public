"""App cards: build, validate and pin the batch a run writes to the app database.

The card contract is app/schema.md (Product Document section 22). A run never hand-writes a
card: `bb.cards` builds `out/cards_batch.json`, the agent reads current database versions
into a small JSON map, `pin` adds `if_version` to each write, and the agent passes `writes`
to one ArtifactData batch call.

    python -m bb.cards heartbeat --run RUN --slot SLOT --stage STAGE [--status ok]
    python -m bb.cards pin --versions versions.json
    python -m bb.cards validate [--batch out/cards_batch.json]
    python -m bb.cards taps --listing taps.json | --listing-dir out/taps/taps
    python -m bb.cards ack --run RUN --slot SLOT --listing-dir out/taps/taps [--batch PATH]

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

CONTRACT_VERSION = 1
MAX_WRITES = 50
TABS = ("now", "kville", "briefings", "trips", "scorecard", "ops",
        "context", "knows",   # level R1: the context pack and the "What Bluebird knows" sheet (bb.pack)
        "replies",
        "desk")               # level R1: the desk room of each briefing run (bb.deskroom)
PART = r"[a-z0-9][a-z0-9_.-]{0,63}"
CARD_ID = re.compile(rf"^({'|'.join(TABS)})/{PART}/{PART}$")
TAP_ID = re.compile(rf"^{PART}$")
UTC = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
HEARTBEAT_STAGES = ("start", "baseline_published", "agents_done", "pushed")
TAP_KINDS = ("grace", "not_yet", "unknown", "pause_pushes", "tenting_season", "test", "reading", "shift", "survey",
             "push_limit",
             "vote",            # step 4 P1: useful / not on one briefing
             "catchup_check")   # catchup_check: level 4.2 dry-run morning check-in
CARD_FIELDS = {"card_id", "version", "issued_utc", "stale_after_utc", "desk_version",
               "writer", "model_runs", "payload"}
DEFAULT_BATCH = Path("out/cards_batch.json")


class Invalid(ValueError):
    pass


def utc_text(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(text: object, field: str) -> datetime:
    if not isinstance(text, str) or not UTC.match(text):
        raise Invalid(f"{field} must be UTC YYYY-MM-DDTHH:MM:SSZ")
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def doc_id(card_id: str) -> str:
    return card_id.replace("/", "~")


def validate_card(card: object) -> dict:
    if not isinstance(card, dict):
        raise Invalid("card is not an object")
    missing, extra = CARD_FIELDS - card.keys(), card.keys() - CARD_FIELDS
    if missing or extra:
        raise Invalid(f"card fields: missing {sorted(missing)}, unexpected {sorted(extra)}")
    if not isinstance(card["card_id"], str) or not CARD_ID.match(card["card_id"]):
        raise Invalid(f"bad card_id {card['card_id']!r}")
    if card["version"] != CONTRACT_VERSION:
        raise Invalid(f"version must be {CONTRACT_VERSION}")
    issued = parse_utc(card["issued_utc"], "issued_utc")
    if parse_utc(card["stale_after_utc"], "stale_after_utc") <= issued:
        raise Invalid("stale_after_utc must be later than issued_utc")
    for field in ("desk_version", "writer"):
        if not isinstance(card[field], str) or not card[field]:
            raise Invalid(f"{field} must be a non-empty string")
    runs = card["model_runs"]
    if not isinstance(runs, list) or not all(
        isinstance(r, dict) and set(r) == {"model", "cycle_utc"} and isinstance(r["model"], str)
        and parse_utc(r["cycle_utc"], "model_runs.cycle_utc") for r in runs
    ):
        raise Invalid("model_runs must be a list of {model, cycle_utc}")
    if not isinstance(card["payload"], dict):
        raise Invalid("payload must be an object")
    if card["card_id"].startswith("now/heartbeat/"):
        validate_heartbeat(card)
    return card


def validate_heartbeat(card: dict) -> None:
    stage = card["card_id"].rsplit("/", 1)[1]
    p = card["payload"]
    if stage not in HEARTBEAT_STAGES:
        raise Invalid(f"heartbeat stage must be one of {HEARTBEAT_STAGES}")
    if set(p) != {"run_id", "slot", "stage", "status"} or p["stage"] != stage:
        raise Invalid("heartbeat payload must be {run_id, slot, stage, status} matching the id")
    if p["status"] not in ("ok", "failed"):
        raise Invalid("heartbeat status must be ok or failed")


def validate_batch(batch: object) -> dict:
    if not isinstance(batch, dict) or set(batch) != {"writer", "writes"}:
        raise Invalid("batch must be {writer, writes}")
    writes = batch["writes"]
    if not isinstance(writes, list) or not 1 <= len(writes) <= MAX_WRITES:
        raise Invalid(f"batch needs 1 to {MAX_WRITES} writes")
    seen: set[str] = set()
    for w in writes:
        if not isinstance(w, dict) or w.get("op") != "set" or w.get("collection") != "cards":
            raise Invalid("each write is a set on the cards collection")
        if not set(w) <= {"op", "collection", "doc_id", "data", "if_version"}:
            raise Invalid(f"unexpected write fields {sorted(set(w))}")
        card = validate_card(w.get("data"))
        if w.get("doc_id") != doc_id(card["card_id"]):
            raise Invalid(f"doc_id must be {doc_id(card['card_id'])}")
        if card["writer"] != batch["writer"]:
            raise Invalid(f"card {card['card_id']} belongs to writer {card['writer']}, not {batch['writer']}")
        if w["doc_id"] in seen:
            raise Invalid(f"duplicate doc_id {w['doc_id']}")
        seen.add(w["doc_id"])
        v = w.get("if_version")
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 1):
            raise Invalid("if_version must be a positive integer")
    return batch


def desk_version() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True,
                             text=True, timeout=10, check=True)
        return out.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def heartbeat_card(run_id: str, slot: str, stage: str, status: str = "ok", *,
                   now: datetime | None = None, stale_minutes: int = 90,
                   version: str | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    card = {
        "card_id": f"now/heartbeat/{stage}",
        "version": CONTRACT_VERSION,
        "issued_utc": utc_text(now),
        "stale_after_utc": utc_text(now + timedelta(minutes=stale_minutes)),
        "desk_version": version or desk_version(),
        "writer": slot,
        "model_runs": [],
        "payload": {"run_id": run_id, "slot": slot, "stage": stage, "status": status},
    }
    return validate_card(card)


def wn3_card(cycle_utc: str, slot: str, status: str = "ok", *, now: datetime | None = None,
             stale_minutes: int = 120, version: str | None = None) -> dict:
    """The footer's WeatherNext 3 line (section 22 "Heartbeat"): the newest cycle the wn3-fetch
    task stored. The page shows "WN3 cycle 18Z ✓", amber past stale_after, red one more period on."""
    parse_utc(cycle_utc, "cycle_utc")
    now = now or datetime.now(timezone.utc)
    if status not in ("ok", "failed"):
        raise Invalid("status is ok or failed")
    return validate_card({
        "card_id": "ops/wn3/status", "version": CONTRACT_VERSION, "issued_utc": utc_text(now),
        "stale_after_utc": utc_text(now + timedelta(minutes=stale_minutes)),
        "desk_version": version or desk_version(), "writer": slot,
        "model_runs": [{"model": "wn3", "cycle_utc": cycle_utc}],
        "payload": {"cycle_utc": cycle_utc, "status": status}})


def _contract() -> dict:
    from bb import config
    try:
        return config.load("contract")
    except Exception:  # noqa: BLE001 - no contract file: everything is written
        return {}


def retired(card_id: str, contract: dict | None = None) -> str | None:
    """What replaces this card once contract v2 is live (config/contract.yaml), else None."""
    import fnmatch
    c = _contract() if contract is None else contract
    if not c.get("v2_live"):
        return None
    for pat, why in (c.get("retired") or {}).items():
        if fnmatch.fnmatchcase(card_id, pat):
            return str(why)
    return None


def prune_list(docs: list[dict], now: datetime, contract: dict | None = None) -> list[dict]:
    """Documents (from an ArtifactData listing: {id, data}) to delete at go-live: retired cards, and cards past their
    stale time by more than `prune.days` outside the tabs kept forever."""
    import fnmatch
    c = _contract() if contract is None else contract
    days = int((c.get("prune") or {}).get("days", 14))
    keep = set((c.get("prune") or {}).get("keep_tabs") or [])
    out = []
    for d in docs:
        data = d.get("data") or {}
        cid = data.get("card_id") or str(d.get("id", "")).replace("~", "/")
        why = next((str(w) for p, w in (c.get("retired") or {}).items() if fnmatch.fnmatchcase(cid, p)), None)
        if why:
            out.append({"id": d.get("id"), "card_id": cid, "why": f"retired: {why}"})
            continue
        try:
            stale = parse_utc(data.get("stale_after_utc"), "stale_after_utc")
        except Invalid:
            continue
        if cid.split("/")[0] not in keep and now - stale > timedelta(days=days):
            out.append({"id": d.get("id"), "card_id": cid, "why": f"stale since {data['stale_after_utc']}"})
    return out


def add_to_batch(path: Path, card: dict) -> dict:
    """Add (or replace) one card in the batch file, keeping one writer per batch. Once contract v2 is live, a retired
    card is left out (the batch is returned unchanged, and not created for it)."""
    if retired(card["card_id"]):
        return json.loads(path.read_text()) if path.exists() else {"writer": card["writer"], "writes": []}
    batch = json.loads(path.read_text()) if path.exists() else {"writer": card["writer"], "writes": []}
    did = doc_id(card["card_id"])
    batch["writes"] = [w for w in batch["writes"] if w.get("doc_id") != did]
    batch["writes"].append({"op": "set", "collection": "cards", "doc_id": did, "data": card})
    validate_batch(batch)
    write_json(path, batch)
    return batch


def pin(batch: dict, versions: dict) -> dict:
    """Add if_version from {doc_id: version}; documents not in the map are new (no pin)."""
    if not isinstance(versions, dict):
        raise Invalid("versions must be a {doc_id: version} object")
    for w in batch["writes"]:
        v = versions.get(w["doc_id"])
        if v is None:
            w.pop("if_version", None)
        else:
            w["if_version"] = v
    return validate_batch(batch)


TAP_REQUIRED = {"tap_id", "kind", "value", "tapped_utc"}
TAP_OPTIONAL = {"nights", "called_utc", "until_utc", "reason"}
READING_FIELDS = {"read_utc", "app_f", "location"}
READING_LOCATIONS = ("27708", "kville_gps", "durham", "other")
GRACE_REASONS = ("cold", "ice", "snow", "storm", "wind", "lightning", "weather",
                 "p_checks", "event", "game", "other")
WEATHER_REASONS = GRACE_REASONS[:7]


def validate_tap(tap: object) -> dict:
    if isinstance(tap, dict) and tap.get("kind") == "reading":
        return validate_reading(tap)
    if isinstance(tap, dict) and tap.get("kind") == "shift":
        return validate_shift(tap)
    if isinstance(tap, dict) and tap.get("kind") == "survey":
        return validate_survey(tap)
    if isinstance(tap, dict) and tap.get("kind") == "push_limit":
        return validate_push_limit(tap)
    if isinstance(tap, dict) and tap.get("kind") == "vote":
        return validate_vote(tap)
    if not isinstance(tap, dict) or not TAP_REQUIRED <= set(tap) or not set(tap) <= TAP_REQUIRED | TAP_OPTIONAL:
        raise Invalid("tap must be {tap_id, kind, value, tapped_utc} plus optional nights, called_utc, until_utc, reason")
    opt = set(tap) & TAP_OPTIONAL
    if opt and tap.get("kind") != "grace" and not (tap.get("kind") in ("unknown", "catchup_check") and opt == {"nights"}):
        raise Invalid("only grace taps carry nights, called_utc, until_utc or reason (unknown and catchup_check: nights only)")
    times = {k: parse_utc(tap[k], k) for k in ("called_utc", "until_utc") if tap.get(k) is not None}
    if "called_utc" in times and isinstance(tap.get("tapped_utc"), str) and UTC.match(tap["tapped_utc"]) \
            and times["called_utc"] > parse_utc(tap["tapped_utc"], "tapped_utc") + timedelta(minutes=1):
        raise Invalid("called_utc is after the tap")
    if "until_utc" in times and "called_utc" in times and times["until_utc"] <= times["called_utc"]:
        raise Invalid("until_utc must be after called_utc")
    if tap.get("reason") is not None and tap["reason"] not in GRACE_REASONS:
        raise Invalid(f"reason must be one of {GRACE_REASONS}")
    if tap.get("nights") is not None:
        ns = tap["nights"]
        if not isinstance(ns, list) or not 1 <= len(ns) <= 7 or not all(
                isinstance(n, str) and re.match(r"^\d{4}-\d\d-\d\d$", n) for n in ns):
            raise Invalid("nights must be 1-7 dates YYYY-MM-DD")
    if not isinstance(tap["tap_id"], str) or not TAP_ID.match(tap["tap_id"]):
        raise Invalid("bad tap_id")
    if tap["kind"] not in TAP_KINDS:
        raise Invalid(f"tap kind must be one of {TAP_KINDS}")
    if not isinstance(tap["value"], bool):
        raise Invalid("tap value must be true or false")
    parse_utc(tap["tapped_utc"], "tapped_utc")
    return tap


LIMIT_FIELDS = {"n"}
VOTE_FIELDS = {"case"}


def validate_vote(tap: dict) -> dict:
    """Useful (true) or not (false) on one briefing (step 4 P1): the four tap fields plus `case`. The latest per case wins."""
    if set(tap) != TAP_REQUIRED | VOTE_FIELDS:
        raise Invalid("vote tap must be {tap_id, kind, value, tapped_utc, case}")
    if not isinstance(tap["tap_id"], str) or not TAP_ID.match(tap["tap_id"]):
        raise Invalid("bad tap_id")
    if not isinstance(tap["value"], bool) or not isinstance(tap["case"], str) or not TAP_ID.match(tap["case"]):
        raise Invalid("vote tap needs value true or false and a briefing's case id")
    parse_utc(tap["tapped_utc"], "tapped_utc")
    return tap


def validate_push_limit(tap: dict) -> dict:
    """The daily push limit from Settings (step 4 Q2): the four tap fields plus `n`. bb.pushtable checks `n` against the
    offered options (config/alerts.yaml daily_limit) when it reads it."""
    if set(tap) != TAP_REQUIRED | LIMIT_FIELDS:
        raise Invalid("push_limit tap must be {tap_id, kind, value, tapped_utc, n}")
    if not isinstance(tap["tap_id"], str) or not TAP_ID.match(tap["tap_id"]):
        raise Invalid("bad tap_id")
    if tap["value"] is not True or isinstance(tap["n"], bool) or not isinstance(tap["n"], int) or not 1 <= tap["n"] <= 20:
        raise Invalid("push_limit tap needs value true and a whole number n from 1 to 20")
    parse_utc(tap["tapped_utc"], "tapped_utc")
    return tap


def validate_reading(tap: dict) -> dict:
    """A reading tap: exactly the four tap fields plus read_utc, app_f (a whole number, as the
    app displays it) and location. Range checks against config live in bb.readings."""
    if set(tap) != TAP_REQUIRED | READING_FIELDS:
        raise Invalid("reading tap must be {tap_id, kind, value, tapped_utc, read_utc, app_f, location}")
    if not isinstance(tap["tap_id"], str) or not TAP_ID.match(tap["tap_id"]):
        raise Invalid("bad tap_id")
    if tap["value"] is not True:
        raise Invalid("reading tap value must be true")
    tapped = parse_utc(tap["tapped_utc"], "tapped_utc")
    read = parse_utc(tap["read_utc"], "read_utc")
    if read > tapped + timedelta(minutes=1):
        raise Invalid("read_utc is after the tap")
    if isinstance(tap["app_f"], bool) or not isinstance(tap["app_f"], int):
        raise Invalid("app_f must be a whole number (°F as the app shows it)")
    if tap["location"] not in READING_LOCATIONS:
        raise Invalid(f"location must be one of {READING_LOCATIONS}")
    return tap


SHIFT_FIELDS = {"day", "shift"}
SHIFTS = ("off", "day", "night")


def validate_shift(tap: dict) -> dict:
    """A shift-strip tap: the four tap fields plus `day` (Eastern date) and `shift` (off, day or
    night; night = the night that begins that evening). The latest tap per day wins."""
    if set(tap) != TAP_REQUIRED | SHIFT_FIELDS:
        raise Invalid("shift tap must be {tap_id, kind, value, tapped_utc, day, shift}")
    if not isinstance(tap["tap_id"], str) or not TAP_ID.match(tap["tap_id"]):
        raise Invalid("bad tap_id")
    if tap["value"] is not True:
        raise Invalid("shift tap value must be true")
    parse_utc(tap["tapped_utc"], "tapped_utc")
    if not isinstance(tap["day"], str) or not re.match(r"^\d{4}-\d\d-\d\d$", tap["day"]):
        raise Invalid("day must be YYYY-MM-DD")
    if tap["shift"] not in SHIFTS:
        raise Invalid(f"shift must be one of {SHIFTS}")
    return tap


def validate_survey(tap: dict) -> dict:
    """A survey tap: the four tap fields plus `answers` (an object) and `survey_version`. The
    answer values are checked against config/survey.yaml by bb.prefs."""
    if set(tap) != TAP_REQUIRED | {"answers", "survey_version"}:
        raise Invalid("survey tap must be {tap_id, kind, value, tapped_utc, answers, survey_version}")
    if not isinstance(tap["tap_id"], str) or not TAP_ID.match(tap["tap_id"]):
        raise Invalid("bad tap_id")
    if tap["value"] is not True or not isinstance(tap["answers"], dict):
        raise Invalid("survey tap needs value true and an answers object")
    if not isinstance(tap["survey_version"], int) or isinstance(tap["survey_version"], bool):
        raise Invalid("survey_version must be an integer")
    parse_utc(tap["tapped_utc"], "tapped_utc")
    return tap


def sort_taps(listing: object) -> tuple[list[dict], list[dict]]:
    """Split a list of tap documents into (valid, rejected-with-reason). Never raises."""
    docs = listing if isinstance(listing, list) else []
    valid, rejected = [], []
    for d in docs:
        kind = d.get("kind") if isinstance(d, dict) else None
        extra = (READING_FIELDS if kind == "reading" else SHIFT_FIELDS if kind == "shift"
                 else {"answers", "survey_version"} if kind == "survey"
                 else LIMIT_FIELDS if kind == "push_limit" else VOTE_FIELDS if kind == "vote" else TAP_OPTIONAL)
        body = ({k: d.get(k) for k in ("tap_id", "kind", "value", "tapped_utc")}
                | {k: d[k] for k in extra if d.get(k) is not None}) if isinstance(d, dict) else d
        try:
            valid.append(validate_tap(body))
        except Invalid as e:
            rejected.append({"doc": d if isinstance(d, dict) else repr(d)[:200], "reason": str(e)})
    return valid, rejected


def load_listing_dir(folder: Path) -> list:
    """Documents saved by an ArtifactData read with out_dir: one JSON file per document."""
    docs = []
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            docs.append(json.loads(f.read_text()))
        except ValueError:
            docs.append(f"unreadable file {f.name}")
    return docs


def ack_card(run_id: str, slot: str, tap_ids: list[str], *, now: datetime | None = None) -> dict:
    """The round-trip proof: a run read these taps (the page shows "a run saw it")."""
    now = now or datetime.now(timezone.utc)
    return validate_card({
        "card_id": "ops/taps/ack",
        "version": CONTRACT_VERSION,
        "issued_utc": utc_text(now),
        "stale_after_utc": utc_text(now + timedelta(days=7)),
        "desk_version": desk_version(),
        "writer": slot,
        "model_runs": [],
        "payload": {"run_id": run_id, "tap_ids": sorted(tap_ids)},
    })


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.cards", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    hb = sub.add_parser("heartbeat", help="add a heartbeat card to the batch")
    hb.add_argument("--run", required=True)
    hb.add_argument("--slot", required=True)
    hb.add_argument("--stage", required=True, choices=HEARTBEAT_STAGES)
    hb.add_argument("--status", default="ok", choices=("ok", "failed"))
    hb.add_argument("--batch", type=Path, default=DEFAULT_BATCH)
    pn = sub.add_parser("pin", help="add if_version to each write from a {doc_id: version} file")
    pn.add_argument("--versions", type=Path, required=True)
    pn.add_argument("--batch", type=Path, default=DEFAULT_BATCH)
    pn.add_argument("--only", help="keep only the cards whose id starts with this (e.g. replies), for a write that keeps conflicting")
    va = sub.add_parser("validate", help="check the batch against app/schema.md")
    va.add_argument("--batch", type=Path, default=DEFAULT_BATCH)
    tp = sub.add_parser("taps", help="validate a JSON list of tap documents read from the app")
    src = tp.add_mutually_exclusive_group(required=True)
    src.add_argument("--listing", type=Path)
    src.add_argument("--listing-dir", type=Path)
    ak = sub.add_parser("ack", help="add an ops/taps/ack card naming every valid tap read")
    ak.add_argument("--run", required=True)
    ak.add_argument("--slot", required=True)
    ak.add_argument("--listing-dir", type=Path, required=True)
    ak.add_argument("--batch", type=Path, default=DEFAULT_BATCH)
    pr = sub.add_parser("prune", help="contract v2: list the old documents to delete at go-live")
    pr.add_argument("--listing-dir", type=Path, required=True)
    pr.add_argument("--now")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "prune":
            now = parse_utc(args.now, "--now") if args.now else datetime.now(timezone.utc)
            docs = []
            for f in sorted(args.listing_dir.glob("*.json")):
                data = json.loads(f.read_text())
                docs.append({"id": f.stem, "data": data})
            print(json.dumps(prune_list(docs, now), indent=1))
            return 0
        if args.cmd == "heartbeat":
            batch = add_to_batch(args.batch, heartbeat_card(args.run, args.slot, args.stage, args.status))
            print(f"ok: {len(batch['writes'])} card(s) in {args.batch}")
        elif args.cmd == "pin":
            batch = json.loads(args.batch.read_text())
            if args.only:
                batch["writes"] = [w for w in batch["writes"] if w["doc_id"].startswith(args.only + "~")]
            batch = pin(batch, json.loads(args.versions.read_text()))
            write_json(args.batch, batch)
            pinned = sum("if_version" in w for w in batch["writes"])
            print(f"ok: {pinned} pinned, {len(batch['writes']) - pinned} new")
        elif args.cmd == "validate":
            batch = validate_batch(json.loads(args.batch.read_text()))
            print(f"ok: {len(batch['writes'])} card(s) valid")
        elif args.cmd == "taps":
            listing = load_listing_dir(args.listing_dir) if args.listing_dir else json.loads(args.listing.read_text())
            valid, rejected = sort_taps(listing)
            print(json.dumps({"valid": valid, "rejected": rejected}, indent=2, sort_keys=True))
        elif args.cmd == "ack":
            valid, rejected = sort_taps(load_listing_dir(args.listing_dir))
            batch = add_to_batch(args.batch, ack_card(args.run, args.slot, [t["tap_id"] for t in valid]))
            print(f"ok: ack for {len(valid)} valid tap(s), {len(rejected)} rejected; {len(batch['writes'])} card(s) in {args.batch}")
    except (Invalid, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
