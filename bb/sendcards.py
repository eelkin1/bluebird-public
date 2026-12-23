"""Send a card batch to the app from files, so no agent reads or retypes the cards.

    python -m bb.sendcards --versions out/versions.json --batch BATCH [--only replies]

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from bb import appdb, cards, config

PART_BYTES = 16_000          # a batch this small has always gone through by hand (the hourly runs of December)
FIRST = ("replies~", "briefings~", "ops~")


def _rank(w: dict) -> int:
    return next((i for i, p in enumerate(FIRST) if w["doc_id"].startswith(p)), len(FIRST))


def split(writes: list[dict], limit: int = PART_BYTES) -> list[list[dict]]:
    """Runs of writes of at most `limit` bytes each; a card bigger than that goes alone."""
    out, size = [], 0
    for w in writes:
        n = len(json.dumps(w))
        if not out or size + n > limit or len(out[-1]) >= cards.MAX_WRITES:
            out.append([])
            size = 0
        out[-1].append(w)
        size += n
    return out


def prepare(batch: dict, versions: dict, root: Path | None = None, only: str | None = None) -> dict:
    root = root or config.ROOT
    if only:
        batch = {**batch, "writes": [w for w in batch["writes"] if w["doc_id"].startswith(only + "~")]}
    batch = cards.pin(batch, versions)
    ws = sorted(batch["writes"], key=_rank)
    folder = root / "out" / "send"
    if folder.is_dir():
        for old in folder.glob("*.json"):
            old.unlink()                    # an earlier batch's cards are never sent by mistake
    docs = []
    for w in ws:
        p = folder / f"{w['doc_id'].replace('~', '_')}.json"
        cards.write_json(p, w["data"])
        docs.append({"doc_id": w["doc_id"], "file_path": str(p)})
    parts = []
    for i, part in enumerate(split(ws)):
        p = folder / f"part-{i + 1:02d}.json"
        cards.write_json(p, {"ops": [{"op": w["op"], "path": f"{w['collection']}/{w['doc_id']}", "data": w["data"],
                                      **({"ifVersion": w["if_version"]} if "if_version" in w else {})} for w in part]})
        parts.append(str(p))
    pinned = {w["doc_id"]: w["if_version"] for w in ws if "if_version" in w}
    return {"calls": appdb.calls(docs, "cards", pinned), "parts": parts}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.sendcards", description=__doc__.splitlines()[0])
    ap.add_argument("--versions", type=Path, required=True)
    ap.add_argument("--batch", type=Path, required=True)
    ap.add_argument("--only", help="keep only the cards whose id starts with this (e.g. replies)")
    a = ap.parse_args(argv)
    try:
        out = prepare(json.loads(a.batch.read_text()), json.loads(a.versions.read_text()), only=a.only)
    except (cards.Invalid, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(appdb.show(out["calls"])[:-1] + ',\n"parts": ' + json.dumps(out["parts"]) + "}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
