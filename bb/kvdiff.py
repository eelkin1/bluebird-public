"""The intended-difference card (step 2 L1; equal-weight addendum section 3; next-phase addendum change 2).

    python -m bb.kvdiff --out DIR [--base origin/main] [--no-pictures]"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import kvreplay  # noqa: E402

SHOT = kvreplay.REPO / "app" / "tests" / "kville_shot.js"


def _pct(x) -> str:
    return "none" if x is None else f"{round(float(x) * 100)}%"


def numbers(case: dict) -> dict[str, float | None]:
    g = (case.get("files") or {}).get("out/grace.json") or {}
    return {n["night"]: n.get("number_a") for n in g.get("nights", []) if isinstance(n, dict)}


def table(pinned: dict, now: dict) -> list[dict]:
    diffs = kvreplay.compare(pinned, now, limit=200)
    rows = []
    for cid in sorted(set(pinned) | set(now)):
        a, b = pinned.get(cid, {}), now.get(cid, {})
        na, nb = numbers(a), numbers(b)
        nights = [{"night": n, "before": na.get(n), "after": nb.get(n)} for n in sorted(set(na) | set(nb))
                  if na.get(n) != nb.get(n)]
        pa, pb = a.get("pushes", []), b.get("pushes", [])
        rows.append({"case": cid, "changed": cid in diffs, "nights": nights,
                     "pushes": [] if pa == pb else [{"before": x, "after": y} for x, y in
                                                    zip(pa + [""] * (len(pb) - len(pa)), pb + [""] * (len(pa) - len(pb)))
                                                    if x != y],
                     "other_fields": max(0, len(diffs.get(cid, [])) - len(nights) - (pa != pb))})
    return rows


def card_text(rows: list[dict], why: str = "") -> str:
    changed = [r for r in rows if r["changed"]]
    out = ["# K-ville: before and after", ""]
    if why:
        out += [why, ""]
    if not changed:
        return "\n".join(out + ["No difference: every K-ville number, card and push is the same as what you approved."]) + "\n"
    out.append(f"{len(changed)} of {len(rows)} recorded K-ville evenings change. Everything else is identical.")
    for r in changed:
        out += ["", f"**{r['case']}**"]
        for n in r["nights"]:
            out.append(f"- night of {n['night']}: {_pct(n['before'])} before, {_pct(n['after'])} after")
        for p in r["pushes"]:
            out.append(f"- push before: {p['before'] or '(none)'}")
            out.append(f"- push after: {p['after'] or '(none)'}")
        if r["other_fields"]:
            out.append(f"- {r['other_fields']} other card field(s) change (wording or layout; see the pictures)")
    return "\n".join(out) + "\n"


def pictures(pinned: dict, now: dict, out: Path, base: str) -> list[str]:   # pragma: no cover - browser
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("node is not installed")
    made = []
    with tempfile.TemporaryDirectory(prefix="bb-kvdiff-") as d:
        old = Path(d) / "page-before.html"
        old.write_text(subprocess.run(["git", "show", f"{base}:app/page.html"], cwd=kvreplay.REPO, check=True,
                                      capture_output=True, text=True).stdout)
        for tag, page, cases in (("before", old, pinned), ("after", kvreplay.REPO / "app" / "page.html", now)):
            doc = [{"id": f"{tag}-{rid}", "now": t, "cards": kvreplay.tab_cards(cases, ids), "taps": kvreplay.tab_taps(t)}
                   for rid, ids, t in kvreplay.TAB_CASES if all(i in cases for i in ids)]
            f = Path(d) / f"{tag}.json"
            f.write_text(json.dumps(doc))
            r = subprocess.run([node, str(SHOT), str(page), str(f), str(out)], capture_output=True, text=True,
                               timeout=900, cwd=kvreplay.REPO / "app")
            if r.returncode:
                raise RuntimeError(f"kville_shot.js: {r.stderr[-600:]}")
            made += [f"{c['id']}.png" for c in doc]
    return made


def build(out: Path, base: str = "origin/main", why: str = "", with_pictures: bool = True,
          now: dict | None = None) -> dict:
    pinned = kvreplay.load_pin()["cases"]
    now = now if now is not None else kvreplay.capture()
    rows = table(pinned, now)
    out.mkdir(parents=True, exist_ok=True)
    (out / "card.md").write_text(card_text(rows, why))
    (out / "card.json").write_text(json.dumps(rows, indent=1) + "\n")
    shots = pictures(pinned, now, out, base) if with_pictures else []
    return {"changed": sum(r["changed"] for r in rows), "cases": len(rows), "pictures": shots}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.kvdiff", description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--why", default="")
    ap.add_argument("--no-pictures", action="store_true")
    a = ap.parse_args(argv)
    print(json.dumps(build(a.out, a.base, a.why, not a.no_pictures)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
