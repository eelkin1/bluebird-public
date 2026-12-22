"""Build the redesigned app page (level RD) from its sources.

Sources (app/src/): page.html (the shell, with the markers below), style.css, birds.js and js/*.js in name
order. app/src/guard.js (next-phase plan 4.1 layer 1, the page's self-report) is inlined first, in its own
script block, so it runs even when the page's script can't. app/assist.js (level R1) is inlined as-is in its own script block, before the page's script.
The page's script is wrapped in one block scope so a stray name never leaks; it never uses innerHTML
(bb/tests/test_heartbeat_page.py), and every value from a card is set as text.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
SRC = APP / "src"
OUT = APP / "page.html"


NEXT = APP / "next"


def _next_facts() -> str:
    """Season dates the preview needs, from config (never constants in page code): the K-ville tab shows from a week
    before the first tenting night (rehearsal nights) to the end of the last tenting period."""
    import datetime as dt
    import yaml
    kv = yaml.safe_load((ROOT / "config" / "kville.yaml").read_text())
    first = dt.date.fromisoformat(str(kv["first_tenting_night"]))
    end = max(str(p["end"]) for p in kv["periods"].values())
    return ("const NEXT_KV_SEASON = " + json.dumps({"from": (first - dt.timedelta(days=7)).isoformat(), "to": end[:10]}) + ";\n"
            + "const NEXT_KV_NIGHT = " + json.dumps(kv["night_hours"]) + ";\n")


def _facts() -> str:
    """Config the live page needs (never constants in page code): request deadlines (config/requests.yaml)."""
    import yaml
    rq = yaml.safe_load((ROOT / "config" / "requests.yaml").read_text())
    rq = {k: rq[k] for k in ("deadline_min", "keep_days", "team_grace_hours")}     # the page's part only (push settings stay out)
    return "const BB_FACTS = " + json.dumps({"requests": rq, "places": place_words()}, sort_keys=True) + ";\n"


def place_words() -> dict:
    """Station codes as plain place names (step 3 C1-13, config/words.yaml): {"KRDU": "Raleigh-Durham airport"}, from the
    names in config/places.yaml that carry their code ("Raleigh-Durham airport (KRDU)")."""
    import re
    import yaml
    out = {}
    for pl in (yaml.safe_load((ROOT / "config" / "places.yaml").read_text()).get("places") or {}).values():
        m = re.match(r"^(.*?)\s*\((K[A-Z]{3})\)", str((pl or {}).get("name", "")))
        if m:
            out[m.group(2)] = m.group(1).strip()
    return out


def build(preview: str = "", nxt: bool = False) -> str:
    """nxt: the next-phase preview (step 1 F4): app/next/style.css and app/next/js/*.js are layered after the live
    sources, so the live page itself is unchanged; only ever with a preview build."""
    if nxt and not preview:
        raise ValueError("the next-phase layer is preview-only")
    shell = (SRC / "page.html").read_text()
    css = (SRC / "style.css").read_text()
    parts = [(SRC / "birds.js").read_text()]
    parts += [p.read_text() for p in sorted((SRC / "js").glob("*.js"))]
    if nxt:
        css += "\n/* ---- next-phase preview layer (app/next) ---- */\n" + (NEXT / "style.css").read_text()
        parts += [_next_facts()] + [p.read_text() for p in sorted((NEXT / "js").glob("*.js"))]
    flag = "const BB_PREVIEW = " + (json.dumps(preview) if preview else "false") + ";\n"
    page_js = "{\n\"use strict\";\n" + flag + _facts() + "\n".join(parts) + "\n}\n"
    assist = (APP / "assist.js").read_text()
    guard = (SRC / "guard.js").read_text()
    column = (SRC / "column3d.js").read_text()     # V1 The Column: its own script block (window.BBColumn)
    for name, body in (("guard.js", guard), ("assist.js", assist), ("column3d.js", column), ("page", page_js)):
        if "</script" in body.lower():
            raise ValueError(f"{name} contains a closing script tag")
    out = shell.replace("/*@CSS@*/", css)
    out = out.replace("<!--@GUARD@-->", "<script>\n" + guard + "</script>")
    out = out.replace("<!--@ASSIST@-->", "<script>\n" + assist + "</script>")
    out = out.replace("<!--@COLUMN@-->", "<script>\n" + column + "</script>")
    out = out.replace("<!--@PAGE@-->", "<script>\n" + page_js + "</script>")
    if any(m in out for m in ("@CSS@", "@GUARD@", "@ASSIST@", "@COLUMN@", "@PAGE@")):
        raise ValueError("a build marker is missing from app/src/page.html")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.pagebuild")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--preview", default="", help="day the preview's cards were copied, e.g. '16 Dec'")
    ap.add_argument("--out", default="")
    ap.add_argument("--next", action="store_true", help="add the next-phase preview layer (app/next); needs --preview")
    a = ap.parse_args(argv)
    if a.preview:
        if not a.out:
            ap.error("--preview needs --out (the preview build is never app/page.html)")
        html = build(a.preview, nxt=a.next)
        Path(a.out).write_text(html)
        print(f"wrote preview {a.out} ({len(html):,} bytes)")
        return 0
    html = build()
    if a.check:
        if not OUT.is_file() or OUT.read_text() != html:
            print("app/page.html is out of date: run python -m bb.pagebuild")
            return 1
        print("app/page.html is up to date")
        return 0
    OUT.write_text(html)
    print(f"wrote {OUT.relative_to(ROOT)} ({len(html):,} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
