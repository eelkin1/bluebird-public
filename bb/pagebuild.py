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
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
SRC = APP / "src"
OUT = APP / "page.html"
CLASSIC = APP / "page-classic.html"


NEXT = APP / "next"
LONGSKY = APP / "longsky"
LONGSKY_ABOUT = ("A personal weather desk app. Today is one painted sky you scroll through the week, with a bluebird riding the temperature line over "
                 "3D land; each plan is a floating island with its own weather. Days, alerts, plans, briefings and a scorecard open behind one tap. "
                 "Deep blue sky, white light numerals, watercolor birds; on a computer the week runs left to right.")
LONGSKY_FONT = "https://fonts.googleapis.com/css2?family=Figtree:wght@300;400;500;600;700&display=swap"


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


def _longsky_facts() -> str:
    """What the Long Sky layer needs besides code: its layout (config/longsky.yaml) and the bird drawings."""
    import re
    import yaml
    birds = {}
    for f in sorted((LONGSKY / "birds").glob("*.svg")):
        m = re.fullmatch(r'<svg [^>]*viewBox="([^"]+)"[^>]*>(.*)</svg>\s*', f.read_text(), re.S)
        if not m:
            raise ValueError(f"{f.name} is not a plain svg with a viewBox")
        birds[f.stem] = {"box": m.group(1), "art": m.group(2)}
    facts = yaml.safe_load((ROOT / "config" / "longsky.yaml").read_text())
    facts.pop("own_tab", None)
    kv = yaml.safe_load((ROOT / "config" / "places.yaml").read_text())["places"]["kville"]
    facts["kville"] = {"lat": kv["lat"], "lon": kv["lon"]}      # where its island stands
    campus = (LONGSKY / "campus" / "duke-west.json").read_text().strip()      # K-ville's island (app/longsky/campus/bake.py)
    return "const LS_CAMPUS = " + campus + ";\nconst LS_FACTS = " + json.dumps(facts) + ";\nconst LS_BIRDS = " + json.dumps(birds) + ";\n"


def _own_tab(own: bool) -> str:
    """The owner's extra tab (`own_tab` in config/longsky.yaml): a folder with tab.js, tab.css and tab.html. Without the folder the page has no such tab."""
    import yaml
    name = yaml.safe_load((ROOT / "config" / "longsky.yaml").read_text()).get("own_tab")
    if not (own and name and (ROOT / name / "tab.js").is_file()):
        return "const LS_TAB = null;\n"
    d = ROOT / name
    return "const LS_TAB = " + json.dumps({k: (d / f"tab.{k}").read_text() for k in ("css", "html")}) + ";\n" + (d / "tab.js").read_text()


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


def build(preview: str = "", nxt: bool = False, classic: bool = False, own: bool = True) -> str:
    """The page"""
    if nxt and not preview:
        raise ValueError("the next-phase layer is preview-only")
    longsky = not (classic or nxt)
    shell = (SRC / "page.html").read_text()
    css = (SRC / "style.css").read_text()
    parts = [(SRC / "birds.js").read_text()]
    parts += [p.read_text() for p in sorted((SRC / "js").glob("*.js"))]
    if nxt:
        css += "\n/* ---- next-phase preview layer (app/next) ---- */\n" + (NEXT / "style.css").read_text()
        parts += [_next_facts()] + [p.read_text() for p in sorted((NEXT / "js").glob("*.js"))]
    if longsky:
        css += "\n/* ---- Long Sky (app/longsky) ---- */\n" + (LONGSKY / "style.css").read_text()
        parts += [_longsky_facts(), _own_tab(own)] + [p.read_text() for p in sorted((LONGSKY / "js").glob("*.js"))]
        shell = re.sub(r'(<meta name="claude:search" content=")[^"]*', lambda m: m[1] + LONGSKY_ABOUT, shell, count=1)
        shell = shell.replace("<style>", f'<link rel="stylesheet" href="{LONGSKY_FONT.replace("&", "&amp;")}">\n<style>', 1)
        if preview:
            parts.insert(0, (LONGSKY / "copy.js").read_text())
    flag = "const BB_PREVIEW = " + (json.dumps(preview) if preview else "false") + ";\n"
    page_js = "{\n\"use strict\";\n" + flag + _facts() + "\n".join(parts) + "\n}\n"
    assist = (APP / "assist.js").read_text()
    guard = (SRC / "guard.js").read_text()
    column = (SRC / "column3d.js").read_text()     # V1 The Column: its own script block (window.BBColumn)
    if longsky:
        for old, new in json.loads((LONGSKY / "column3d.json").read_text())["changes"]:
            if column.count(old) != 1:
                raise ValueError("app/longsky/column3d.json: not found exactly once in column3d.js: " + old[:60])
            column = column.replace(old, new)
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
    ap.add_argument("--classic", action="store_true", help="the page before Long Sky, as a preview; needs --preview")
    a = ap.parse_args(argv)
    if a.classic and not a.preview:
        ap.error("--classic needs --preview (a plain build always writes both pages)")
    if a.preview:
        if not a.out:
            ap.error("--preview needs --out (the preview build is never app/page.html)")
        html = build(a.preview, nxt=a.next, classic=a.classic)
        Path(a.out).write_text(html)
        print(f"wrote preview {a.out} ({len(html):,} bytes)")
        return 0
    for path, html in ((OUT, build()), (CLASSIC, build(classic=True))):
        if a.check:
            if not path.is_file() or path.read_text() != html:
                print(f"{path.relative_to(ROOT)} is out of date: run python -m bb.pagebuild")
                return 1
            print(f"{path.relative_to(ROOT)} is up to date")
            continue
        path.write_text(html)
        print(f"wrote {path.relative_to(ROOT)} ({len(html):,} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
