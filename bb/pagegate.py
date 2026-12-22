"""    python -m bb.pagegate check --cards FILE [--page app/page.html] [--now UTC]
    python -m bb.pagegate ok [--page app/page.html]      (exit 0 only if this exact page passed a gate today)

FILE is the live database's `cards` collection: a JSON list of card documents, or the lines an artifact database
listing writes ({"data": {...card...}} per line). Each check writes ops/runs/pagegate/<run>.json with the page's
sha256, the cards' count and every failure. Publishing steps: app/README.md "Publishing the live page".
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
LOG_DIR = "ops/runs/pagegate"


def load_cards(path: Path) -> list[dict]:
    text = Path(path).read_text()
    try:
        d = json.loads(text)
        docs = d if isinstance(d, list) else d.get("cards") or []
    except ValueError:
        docs = []
        for ln in text.splitlines():
            i = ln.find("{")
            if i < 0:
                continue
            try:
                docs.append(json.loads(ln[i:]))
            except ValueError:
                continue
    out = [x.get("data") if isinstance(x, dict) and isinstance(x.get("data"), dict) else x for x in docs]
    return [c for c in out if isinstance(c, dict) and isinstance(c.get("card_id"), str)]


def sha(page: Path) -> str:
    return hashlib.sha256(Path(page).read_bytes()).hexdigest()


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


RUNNER = None   # tests set a fake: fn(page, cards_path, now_iso, out_path) -> None (writes the results JSON)


def _node(page: Path, cards_path: Path, now_iso: str, out: Path) -> None:
    if RUNNER is not None:
        return RUNNER(page, cards_path, now_iso, out)
    node = shutil.which("node")
    if not node:
        raise RuntimeError("node is not installed")
    r = subprocess.run([node, str(APP / "tests" / "gate.js"), str(page), str(cards_path), now_iso, str(out)],
                       capture_output=True, text=True, timeout=900, cwd=APP)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout)[-600:])


def check(cards_file: Path, page: Path | None = None, now: datetime | None = None, root: Path | None = None) -> dict:
    root = root or ROOT
    page = Path(page or APP / "page.html").resolve()
    now = now or datetime.now(timezone.utc)
    cards = load_cards(cards_file)
    rec = {"schema": "pagegate.v1", "run": f"g{now:%Y%m%dT%H%M%SZ}", "at_utc": _utc(now), "page": str(page.name),
           "sha256": sha(page), "cards": len(cards), "screens": 0, "failures": [], "ok": False}
    if len(cards) < 10:
        rec["failures"].append({"screen": "-", "fails": [f"only {len(cards)} cards: not today's real set"]})
    else:
        with tempfile.TemporaryDirectory() as td:
            cp, out = Path(td) / "cards.json", Path(td) / "out.json"
            cp.write_text(json.dumps(cards))
            try:
                _node(page, cp, _utc(now), out)
                res = json.loads(out.read_text())
            except Exception as e:  # noqa: BLE001 - a gate that can't run refuses
                res = [{"screen": "-", "width": 0, "sky": "-", "fails": [f"the gate couldn't run: {e}"]}]
        rec["screens"] = len(res)
        rec["failures"] = [r for r in res if r.get("fails")]
        seen = []                         # plain words / time style: reported, never refused (step 3 C1-16)
        for r in res:
            for w in r.get("words") or []:
                if w not in seen:
                    seen.append(w)
        rec["words"] = seen[:200]
    rec["ok"] = not rec["failures"]
    p = root / LOG_DIR / f"{rec['run']}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, indent=1) + "\n")
    rec["path"] = str(p.relative_to(root))
    return rec


def passed_today(page: Path | None = None, now: datetime | None = None, root: Path | None = None) -> dict | None:
    """The newest passing gate record for this exact page, from the same UTC day, else None."""
    root = root or ROOT
    now = now or datetime.now(timezone.utc)
    want = sha(Path(page or APP / "page.html"))
    best = None
    for p in sorted((root / LOG_DIR).glob("g*.json")):
        try:
            r = json.loads(p.read_text())
        except ValueError:
            continue
        if r.get("ok") and r.get("sha256") == want and str(r.get("at_utc", ""))[:10] == _utc(now)[:10]:
            best = r
    return best


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.pagegate")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--cards", required=True)
    c.add_argument("--page")
    c.add_argument("--now")
    o = sub.add_parser("ok")
    o.add_argument("--page")
    a = ap.parse_args(argv)
    if a.cmd == "ok":
        r = passed_today(Path(a.page) if a.page else None)
        print(f"passed at {r['at_utc']} on {r['cards']} cards ({r['screens']} screens)" if r
              else "REFUSED: no passing gate today for this exact page; run `python -m bb.pagegate check`")
        return 0 if r else 1
    now = datetime.strptime(a.now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if a.now else None
    r = check(Path(a.cards), Path(a.page) if a.page else None, now)
    if r["ok"]:
        print(f"PASS: {r['screens']} screens on {r['cards']} cards; {r['path']}")
        if r.get("words"):
            print(f"Words to reword (not a refusal): {len(r['words'])} line(s), first: {r['words'][0][:120]}")
        return 0
    print(f"REFUSED: {len(r['failures'])} screen(s) failed on {r['cards']} cards; {r['path']}")
    for f in r["failures"][:20]:
        print(f"- {f.get('screen')} {f.get('width', '')} {f.get('sky', '')}: " + "; ".join(f["fails"])[:400])
    return 1


if __name__ == "__main__":
    sys.exit(main())
