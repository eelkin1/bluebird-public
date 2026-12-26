"""The snow trial's two sealed forecasters: the folders they read, and their answers taken from what the hook saved.

    snowask.write(folder, files, pictures)       out/snow/<morning>/words/ and pictures/, then open.json lets the seats in
    snowask.reply(seat, since)                   the seat's newest hand-back after that time (ops/hooks/memo_capture.py saves it word for word)
    snowask.parse(text, morning, questions)      its answers, or ValueError saying what is wrong
"""

from __future__ import annotations

import io
import json
import lzma
import os
import shutil
import tarfile
from datetime import datetime
from pathlib import Path

from bb import config, output

SEATS = {"snow-forecaster-words": "words", "snow-forecaster-pictures": "pictures"}


def memo_dir() -> Path:
    return Path(os.environ.get("BLUEBIRD_MEMO_DIR", config.ROOT / "ops" / "runs" / "memos"))


def write(folder: Path, files: dict[str, str], pictures: dict[str, bytes]) -> None:
    """The same page twice; the second folder also holds the pictures, and its page says so."""
    for sub in SEATS.values():
        shutil.rmtree(folder / sub, ignore_errors=True)
        (folder / sub).mkdir(parents=True)
        for name, text in files.items():
            if name == "page.md" and sub == "pictures" and pictures:
                text += "\n## The pictures\nFor each airport and day, where the models reach it: `-soundings.png` is the HRRR's and the GFS's profile every 6 hours; `-storms.png` is every American and European member's storm centres.\n\n" + "\n".join(f"- {p}" for p in sorted(pictures)) + "\n"
            (folder / sub / name).write_text(text, encoding="utf-8")
    for name, b in pictures.items():
        (folder / "pictures" / name).write_bytes(b)


def open_for(home: Path, morning: str) -> None:
    output.atomic_write(home / "open.json", json.dumps({"morning": morning}).encode())


def bundle(folder: Path) -> bytes:
    """Everything the second forecaster could read (the first one's files are the same without the pictures), as one file whose bytes depend only on its contents."""
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w") as t:
        for sub in SEATS.values():
            for p in sorted((folder / sub).iterdir()):
                i = tarfile.TarInfo(f"{sub}/{p.name}")
                i.size = p.stat().st_size
                with p.open("rb") as fh:
                    t.addfile(i, fh)
    return lzma.compress(b.getvalue(), preset=6)


def reply(seat: str, since: datetime) -> dict | None:
    best = None
    for f in memo_dir().glob("*/index.jsonl"):
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
                at = datetime.fromisoformat(r["ts"].replace("Z", "+00:00"))
            except (ValueError, KeyError):
                continue
            # the hand-back is the answer of record; a plain last message counts only when there was none
            rank = (str(r.get("source", "")).startswith("handback"), at)
            if r.get("seat") == seat and at >= since and r.get("bytes") and (best is None or rank > best[0]):
                best = (rank, {"at": r["ts"], "sha256": r["sha256"], "text": (f.parent / r["file"]).read_text(encoding="utf-8")})
    return best[1] if best else None


def parse(text: str, morning: str, questions: list[dict]) -> dict:
    """{"answers": {id: {"chance", "why"}}, "remembered": bool}. Every question answered, or none of it counts."""
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b < a:
        raise ValueError("no JSON in the reply")
    d = json.loads(text[a:b + 1])
    if d.get("morning") != morning:
        raise ValueError(f"morning is {d.get('morning')!r}, not {morning}")
    got, out = d.get("answers"), {}
    if not isinstance(got, dict):
        raise ValueError("no answers")
    for q in questions:
        x = got.get(q["id"])
        p = x.get("chance") if isinstance(x, dict) else None
        if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0 <= p <= 1:
            raise ValueError(f"{q['id']}: no chance from 0 to 1")
        out[q["id"]] = {"chance": round(float(p), 4), "why": str(x.get("why") or "")[:1200]}
    if extra := set(got) - set(out):
        raise ValueError(f"answers to questions nobody asked: {sorted(extra)}")
    return {"answers": out, "remembered": bool(d.get("remembered"))}
