"""The Column's scene (model fields around one spot, many hours) is far bigger than any card so far. The page loads
data only from its own database (collection `cards`, written by runs through ArtifactData) and its own published
files. The artifacts server documents 256 KiB a document and 960 KiB a call for file-based writes; what the run's
ArtifactData tool accepts, and whether it can write from a local file (so the scene never passes through the
model's context), is unknown. This probe answers that inside a real run (test `scene-write`, routine
bluebird-tests, run step ops/run-steps/scene-write.md).

    python -m bb.scenefire batches --run RUN [--out out/scene-probe]   # small (20 KB) + big (200 KB) probe batches
    python -m bb.scenefire listed DIR --id DOC_ID                        # present + bytes seen in a list
    python -m bb.scenefire note --run RUN --key KEY --text TEXT          # record one answer

Probe cards are `ops/test/scene-probe-small` and `ops/test/scene-probe-big`; no page view reads `ops/test/` cards
and both go stale in 30 minutes. Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "ops" / "runs" / "testfire"
SIZES = {"small": 20_000, "big": 200_000}          # bytes of base64 payload
KEYS = ("params", "file_write", "limit_text", "small", "big", "deleted", "answer")


def card_id(kind: str) -> str:
    return f"ops/test/scene-probe-{kind}"


def blob(n: int, seed: str) -> str:
    """n characters of base64 that don't compress (a scene's packed bytes look like this)."""
    raw = b""
    i = 0
    while len(raw) * 4 // 3 < n + 4:
        raw += hashlib.sha256(f"{seed}:{i}".encode()).digest()
        i += 1
    return base64.b64encode(raw).decode()[:n]


def probe_card(kind: str, run: str, now: datetime) -> dict:
    from bb import cards
    return cards.validate_card({
        "card_id": card_id(kind), "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(minutes=30)), "desk_version": "test",
        "writer": run, "model_runs": [],
        "payload": {"run": run, "what": "scene size probe; safe to remove", "bytes": SIZES[kind],
                    "blob": blob(SIZES[kind], run + kind)}})


def batches(run: str, out_dir: Path, now: datetime | None = None) -> dict:
    """One `set` batch file per size (also the bare card, for a tool that writes one document from a file) and one
    `delete` batch for both."""
    from bb import cards
    now = now or datetime.now(timezone.utc)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {}
    for kind in SIZES:
        c = probe_card(kind, run, now)
        p = out_dir / f"set_{kind}.json"
        p.write_text(json.dumps({"writer": run, "writes": [
            {"op": "set", "collection": "cards", "doc_id": cards.doc_id(card_id(kind)), "data": c}]}))
        (out_dir / f"card_{kind}.json").write_text(json.dumps(c))
        paths[f"set_{kind}"] = str(p)
        paths[f"card_{kind}"] = str(out_dir / f"card_{kind}.json")
    p = out_dir / "delete.json"
    p.write_text(json.dumps({"writer": run, "writes": [
        {"op": "delete", "collection": "cards", "doc_id": cards.doc_id(card_id(k))} for k in SIZES]}, indent=1))
    paths["delete"] = str(p)
    return paths


def listed(listing_dir: Path, doc_id: str) -> dict:
    """Whether a list saved into `listing_dir` holds the probe, and how many blob characters came back."""
    want = (doc_id.replace("/", "~"), doc_id.replace("/", "_"))
    if listing_dir.is_dir():
        for f in sorted(listing_dir.rglob("*")):
            if not f.is_file():
                continue
            text = f.read_text(errors="replace")
            if any(w in f.name for w in want) or doc_id in text:
                n = 0
                try:
                    data = json.loads(text)
                except ValueError:
                    data = None
                for d in (data if isinstance(data, list) else [data]):
                    if isinstance(d, dict):
                        doc = d.get("data", d)
                        if isinstance(doc, dict) and doc.get("card_id") == doc_id:
                            n = len(doc.get("payload", {}).get("blob", ""))
                return {"present": True, "blob_chars": n, "file": f.name}
    return {"present": False, "blob_chars": 0}


def note(run: str, key: str, text: str) -> Path:
    if key not in KEYS:
        raise ValueError(f"key must be one of {', '.join(KEYS)}")
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"scene-{run}.json"
    doc = json.loads(p.read_text()) if p.exists() else {"run": run, "kind": "scene_write"}
    doc[key] = text[:600]
    p.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return p


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.scenefire")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("batches")
    b.add_argument("--run", required=True)
    b.add_argument("--out", type=Path, default=Path("out/scene-probe"))
    li = sub.add_parser("listed")
    li.add_argument("listing", type=Path)
    li.add_argument("--id", required=True, choices=[card_id(k) for k in SIZES])
    n = sub.add_parser("note")
    n.add_argument("--run", required=True)
    n.add_argument("--key", required=True, choices=KEYS)
    n.add_argument("--text", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "batches":
        print(json.dumps(batches(a.run, a.out), indent=1))
    elif a.cmd == "listed":
        print(json.dumps(listed(a.listing, a.id)))
    else:
        print(f"wrote {note(a.run, a.key, a.text).relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
