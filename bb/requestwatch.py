"""    python -m bb.requestwatch overdue --listing-dir out/requests/requests [--now UTC]

Standard library only. Times in UTC.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import config

ID = re.compile(r"^q-[a-z0-9]{6,40}$")
PUSHED = "ops/runs/requests/overdue.jsonl"


def _parse(s: str) -> datetime | None:
    try:
        return datetime.strptime(str(s), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def cfg() -> dict:
    return config.load("requests")


def listing(dir_: Path) -> list[dict]:
    """Request documents from an ArtifactData listing saved with out_dir (one JSON file per document)."""
    out = []
    for p in sorted(Path(dir_).glob("*.json")) if Path(dir_).is_dir() else []:
        try:
            d = json.loads(p.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(d, dict) and ID.match(str(d.get("request_id", ""))):
            out.append(d)
    return out


def records(root: Path | None = None) -> dict[str, dict]:
    """The repo's request records (requests/<YYYY-MM>/<id>.json), by id: what the run that took it says."""
    base = (root or config.ROOT) / "requests"
    out = {}
    for p in base.glob("*/*.json") if base.is_dir() else []:
        try:
            d = json.loads(p.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(d, dict) and d.get("id"):
            out[str(d["id"])] = d
    return out


def closed(root: Path | None = None) -> set[str]:
    """Request ids a run has closed: done or failed (a failure came back with its reason)."""
    return {rid for rid, d in records(root).items() if d.get("status") in ("done", "failed")}


def still_coming(rec: dict | None) -> bool:
    """A full briefing the team is on"""
    return bool(rec) and rec.get("status") == "working" and bool(rec.get("case"))


def pushed(root: Path | None = None) -> set[str]:
    p = (root or config.ROOT) / PUSHED
    out = set()
    for line in p.read_text().splitlines() if p.is_file() else []:
        try:
            out.add(str(json.loads(line)["request_id"]))
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
    return out


def _about(d: dict) -> str:
    """What a request is about, as the page's `askKey` (app/src/js/88-request.js): a button's place or plan, else its words."""
    t = re.sub(r"\s+", " ", str(d.get("text", ""))).strip().lower()
    m = re.search(r"\((place-[a-z0-9-]+|plan [a-z0-9-]+)\)", t)
    return m[1] if m else f"{d.get('action') or 'ask'}:{d.get('change_id') or ''}:{t}"      # two changes in the same words are two


def overdue(docs: list[dict], now: datetime, root: Path | None = None) -> list[dict]:
    """Documents past their deadline, not closed by a run, not yet pushed, sent within keep_days"""
    recs, done = records(root), pushed(root)
    cut = now - timedelta(days=int(cfg().get("keep_days", 14)))
    out, newest = [], {}
    for d in docs:
        newest[_about(d)] = max(newest.get(_about(d), ""), str(d.get("sent_utc", "")))
    for d in docs:
        if str(d.get("sent_utc", "")) < newest[_about(d)]:
            continue
        rid, dl, sent = str(d.get("request_id")), _parse(d.get("deadline_utc", "")), _parse(d.get("sent_utc", ""))
        if not ID.match(rid) or dl is None or sent is None or sent < cut or rid in done:
            continue
        rec = recs.get(rid)
        if rec and rec.get("status") in ("done", "failed"):
            continue
        eta = _parse((rec or {}).get("eta_utc", "")) if rec else None
        if eta and eta > dl:
            dl = eta
        if still_coming(rec):
            dl += timedelta(hours=float(cfg().get("team_grace_hours", 6)))
        if dl < now:
            out.append(dict(d, deadline_utc=dl.strftime("%Y-%m-%dT%H:%M:%SZ")))
    return sorted(out, key=lambda d: d["sent_utc"])


def pushable(docs: list[dict], now: datetime, root: Path | None = None) -> list[dict]:
    """The overdue requests the watchdog may push: deadline passed within overdue_push_max_hours (an older one stays a
    "didn't come back" row on the page; a push hours late would only confuse)."""
    c = cfg()
    if not c.get("overdue_push", False):
        return []
    cut = now - timedelta(hours=float(c.get("overdue_push_max_hours", 12)))
    return [d for d in overdue(docs, now, root) if _parse(d["deadline_utc"]) >= cut]


def message(d: dict) -> str:
    """The push's words, filled by code"""
    t = re.sub(r"\s+", " ", str(d.get("text", ""))).strip()
    if len(t) > 60:
        t = t[:57].rsplit(" ", 1)[0] + "…"
    what = "Your full briefing" if d.get("mode") in ("full", "live") else "Your question"
    return f"{what} “{t}” didn't come back. Open Bluebird to try again." if t else f"{what} didn't come back. Open Bluebird to try again."


def mark_pushed(d: dict, run: str, now: datetime, root: Path | None = None) -> None:
    p = (root or config.ROOT) / PUSHED
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.write(json.dumps({"request_id": d["request_id"], "run": run,
                            "pushed_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ")}, sort_keys=True) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.requestwatch")
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("overdue")
    o.add_argument("--listing-dir", required=True)
    o.add_argument("--now", default="")
    a = ap.parse_args(argv)
    now = _parse(a.now) if a.now else datetime.now(timezone.utc)
    late = overdue(listing(Path(a.listing_dir)), now)
    print(json.dumps([{"request_id": d["request_id"], "message": message(d)} for d in late], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
