"""That day the platform replaced the ArtifactData tool with db_list, db_write_files and db_write. db_list saves one text file
with a document a line; this puts it where the code that reads the app already looks (one JSON file per document) and keeps
each document's version, so no agent copies versions by hand. `calls` groups documents into the lists db_write_files takes.

    python -m bb.appdb save --collection cards FILE...         # out/listing/cards/*.json and out/versions.json
    python -m bb.appdb calls --docs out/charts.json --versions out/versions.json
    python -m bb.appdb deletes --batch BATCH --versions out/versions_scenes.json

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from bb import config

FOLDERS = {"cards": "out/listing", "taps": "out/taps", "requests": "out/requests", "scenes": "out/scenes"}
CALL_DOCS = 10               # a call is all or nothing, so one stale card holds back at most nine others
CALL_BYTES = 900_000         # the tool takes 960 KiB of documents a call


class Invalid(ValueError):
    pass


def versions_path(collection: str) -> str:
    return "out/versions.json" if collection == "cards" else f"out/versions_{collection}.json"


def read_pages(files: list[Path]) -> list[dict]:
    """The documents in db_list's saved pages, one JSON object per line: {id, version, data?, ...}."""
    docs = []
    for f in files:
        for i, line in enumerate(f.read_text().split("\n"), 1):
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except ValueError:
                raise Invalid(f"{f.name} line {i} is not JSON: is it the file db_list saved?") from None
            v = d.get("version") if isinstance(d, dict) else None
            if not isinstance(d, dict) or not isinstance(d.get("id"), str) or not isinstance(v, int) or isinstance(v, bool) or v < 1:
                raise Invalid(f"{f.name} line {i} has no document id and version: is it the file db_list saved?")
            docs.append(d)
    return docs


def save(collection: str, files: list[Path], root: Path | None = None, out: Path | None = None) -> dict:
    """One file per document under <folder>/<collection>/, as ArtifactData's out_dir left them, and the versions map."""
    root = root or config.ROOT
    docs = read_pages(files)
    folder = root / (out or FOLDERS[collection]) / collection
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.json"):
        old.unlink()                         # a document deleted since the last listing is gone here too
    for d in docs:
        if "data" in d:                      # one too large to list has a version and no data
            (folder / f"{re.sub(r'[^A-Za-z0-9~_.-]', '_', d['id'])}.json").write_text(json.dumps(d["data"]) + "\n")
    vp = root / versions_path(collection)
    vp.parent.mkdir(parents=True, exist_ok=True)
    vp.write_text(json.dumps({d["id"]: d["version"] for d in docs}, indent=0, sort_keys=True) + "\n")
    return {"documents": len(docs), "folder": str(folder.relative_to(root)), "versions": versions_path(collection)}


def calls(docs: list[dict], collection: str, versions: dict) -> list[list[dict]]:
    """db_write_files `files` lists for [{doc_id, file_path}], in order, each within the tool's limits."""
    out, size = [], 0
    for d in docs:
        n = len(json.dumps(json.loads(Path(d["file_path"]).read_text()), separators=(",", ":"), ensure_ascii=False).encode())
        if not out or len(out[-1]) >= CALL_DOCS or size + n > CALL_BYTES:
            out.append([])
            size = 0
        e = {"op": "set", "path": f"{collection}/{d['doc_id']}", "file_path": str(Path(d["file_path"]).absolute())}   # the tool refuses a relative path
        if d["doc_id"] in versions:
            e["ifVersion"] = versions[d["doc_id"]]
        out[-1].append(e)
        size += n
    return out


def show(cs: list[list[dict]]) -> str:
    """{"calls": [...]} with one short line per document."""
    return '{"calls": [\n' + ",\n".join("[" + ",\n ".join(json.dumps(e) for e in c) + "]" for c in cs) + "\n]}"


def deletes(batch: dict, versions: dict) -> list[dict]:
    """db_write ops for a batch's deletes; a document that isn't listed is already gone."""
    return [{"op": "delete", "path": f"{w['collection']}/{w['doc_id']}", "ifVersion": versions[w["doc_id"]]}
            for w in batch["writes"] if w.get("op") == "delete" and w["doc_id"] in versions]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.appdb", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("save", help="file db_list's saved pages where the code reads them")
    s.add_argument("--collection", required=True, choices=sorted(FOLDERS))
    s.add_argument("--out", type=Path, help="another folder than the collection's own")
    s.add_argument("files", nargs="*", type=Path, help="every page's saved file; none if the collection is empty")
    c = sub.add_parser("calls", help="the db_write_files calls for documents already in files")
    c.add_argument("--docs", type=Path, required=True)
    c.add_argument("--collection", default="cards", choices=("cards", "scenes"))
    c.add_argument("--versions", type=Path, help="leave out when every document is new")
    d = sub.add_parser("deletes", help="the db_write ops for a batch's deletes")
    d.add_argument("--batch", type=Path, required=True)
    d.add_argument("--versions", type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "save":
            print(json.dumps(save(a.collection, a.files, out=a.out)))
        elif a.cmd == "calls":
            print(show(calls(json.loads(a.docs.read_text()), a.collection, json.loads(a.versions.read_text()) if a.versions else {})))
        else:
            print(json.dumps({"ops": deletes(json.loads(a.batch.read_text()), json.loads(a.versions.read_text()))}))
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
