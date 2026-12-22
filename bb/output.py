"""Output files and compact stdout for every bb command (Product Document section 10).

Each command writes its full result to `cases/<case>/data/<ref>.json` and prints a compact
table of 40 lines or fewer, hard-capped at 6 KB, stamped with the source, the model run time
and the retrieval time. The ref id is a content hash of the saved record, so the same result
always gets the same ref and two runs writing it can't conflict. No command takes a path:
the case id is checked against a strict pattern and the file always lands under `cases/`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from bb import cards, config
from bb.runmeta import RunMeta

MAX_LINES = 40
MAX_BYTES = 6 * 1024
REF_LEN = 12
CASE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
REF_ID = re.compile(rf"^[0-9a-f]{{{REF_LEN}}}$")


class OutputError(ValueError):
    pass


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def ref_id(record: dict) -> str:
    body = {k: v for k, v in record.items() if k != "ref"}
    return hashlib.sha256(canonical(body)).hexdigest()[:REF_LEN]


def case_dir(case_id: str, root: Path | None = None) -> Path:
    if not CASE_ID.match(case_id or ""):
        raise OutputError(f"bad case id {case_id!r}: lowercase letters, digits, - and _ only")
    return (root or config.ROOT / "cases") / case_id


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


@dataclass
class Record:
    """One command's result. `data` is SI throughout; `native_step_h` per series is kept by
    the fetcher inside `data`, and the record says which source and model run it came from."""
    command: str
    source: str
    retrieved_utc: datetime
    data: dict
    run: RunMeta
    model_run_utc: datetime | None = None
    native_step_h: float | None = None
    gaps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "command": self.command,
            "source": self.source,
            "model_run_utc": cards.utc_text(self.model_run_utc) if self.model_run_utc else None,
            "retrieved_utc": cards.utc_text(self.retrieved_utc),
            "native_step_h": self.native_step_h,
            "gaps": list(self.gaps),
            "run": self.run.to_dict(),
            "units": "SI",
            "data": self.data,
        }


def save(record: Record, case_id: str, root: Path | None = None) -> tuple[str, Path]:
    """Write the record under its content-hash ref. Returns (ref, path)."""
    body = record.to_dict()
    ref = ref_id(body)
    body["ref"] = ref
    path = case_dir(case_id, root) / "data" / f"{ref}.json"
    atomic_write(path, json.dumps(body, sort_keys=True, indent=1, ensure_ascii=False,
                                  allow_nan=False).encode("utf-8") + b"\n")
    return ref, path


def load(case_id: str, ref: str, root: Path | None = None) -> dict:
    if not REF_ID.match(ref or ""):
        raise OutputError(f"bad ref {ref!r}")
    path = case_dir(case_id, root) / "data" / f"{ref}.json"
    rec = json.loads(path.read_text(encoding="utf-8"))
    if ref_id(rec) != ref:
        raise OutputError(f"ref {ref} does not match its content")
    return rec


def stamp(record: Record, ref: str) -> str:
    run = cards.utc_text(record.model_run_utc) if record.model_run_utc else "n/a"
    return f"{record.command} · {record.source} · run {run} · got {cards.utc_text(record.retrieved_utc)} · ref {ref}"


def table(headers: list[str], rows: list[list[object]]) -> list[str]:
    cells = [[str(h) for h in headers]] + [["" if c is None else str(c) for c in r] for r in rows]
    widths = [max(len(r[i]) for r in cells) for i in range(len(headers))]
    return ["  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in cells]


def compact(record: Record, ref: str, lines: list[str]) -> str:
    """The stdout text: stamp line, body, gaps; cut to 40 lines and 6 KB with a pointer to
    the saved file for the rest (seats read it; `bb show` is not in their rows). Always ends with a newline."""
    head = [stamp(record, ref)]
    tail = [f"gaps: {', '.join(record.gaps)}"] if record.gaps else []
    body = list(lines)

    def build(n: int) -> str:
        shown = body[:n]
        more = [f"… {len(body) - n} more lines: Read cases/<case>/data/{ref}.json"] if n < len(body) else []
        return "\n".join(head + shown + more + tail) + "\n"

    n = min(len(body), MAX_LINES - len(head) - len(tail) - (1 if len(body) > MAX_LINES - len(head) - len(tail) else 0))
    text = build(n)
    while (len(text.encode("utf-8")) > MAX_BYTES or text.count("\n") > MAX_LINES) and n > 0:
        n -= 1
        text = build(n)
    if len(text.encode("utf-8")) > MAX_BYTES:
        text = text.encode("utf-8")[:MAX_BYTES - 1].decode("utf-8", "ignore") + "\n"
    return text


def emit(record: Record, case_id: str, lines: list[str], root: Path | None = None) -> tuple[str, str]:
    """Save and render. Returns (ref, stdout text); the caller prints the text."""
    ref, _ = save(record, case_id, root)
    return ref, compact(record, ref, lines)
