"""    bb page --case CASE --run RUN      # what the designer runs: bundles its page, opens it, prints what to fix and which pictures to read

1. `bundle`: the page and everything it names from `kit/` become one HTML file, which the app shows in a sealed frame.
2. `numbers`: a number typed on the page must be one the briefing, its facts or the river gauges give, in the same unit. A number the
   page's own script reads from the kit's data is the data's, so it isn't typed; a chance is checked either way.
3. `look`: a real browser opens it as a phone and as a Mac, tries every control, and takes pictures (bb/pagelook.js).

`must` holds what keeps a page from going out; `look at` is the designer's to judge.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, pagekit

KINDS = {".webp": "image/webp", ".png": "image/png", ".svg": "image/svg+xml", ".jpg": "image/jpeg"}
FONTS = "https://fonts.googleapis.com/"
FRAME = ('<script>(()=>{const s=()=>parent.postMessage({bbHeight:Math.ceil(document.documentElement.getBoundingClientRect().height)},"*");'
         'new ResizeObserver(s).observe(document.documentElement);addEventListener("load",s)})()</script>')


# ---- one file -----------------------------------------------------------------------------------------------------------------

class PageError(ValueError):
    pass


def _uri(p: Path) -> str:
    return f"data:{KINDS[p.suffix]};base64," + base64.b64encode(p.read_bytes()).decode()


def _own(folder: Path, name: str) -> Path | None:
    """A file of this page, or None: never one outside its folder."""
    p = (folder / name.split("?")[0].split("#")[0]).resolve()
    return p if p.is_file() and p.is_relative_to(folder.resolve()) else None


def source(folder: Path) -> tuple[str, str, str]:
    """(html, css, js): the page with its own files folded in, and those two apart from the kit's."""
    page = folder / "index.html"
    if not page.is_file():
        raise PageError("there is no index.html yet")
    html, css, js = page.read_text(), [], []

    def style(m):
        href = re.search(r'href\s*=\s*["\']([^"\']+)', m[0])
        if not href or "stylesheet" not in m[0]:
            return m[0]
        p = _own(folder, href[1])
        if p is None:
            if href[1].startswith(FONTS):
                return m[0]
            raise PageError(f"the page links {href[1]}, which isn't in its folder")
        css.append(p.read_text() if p.parent.name != "kit" else "")
        return "<style>\n" + p.read_text() + "\n</style>"

    def script(m):
        p = _own(folder, m[1])
        if p is None:
            raise PageError(f"the page loads {m[1]}, which isn't in its folder")
        text = p.read_text()
        js.append(text if p.parent.name != "kit" else "")
        return "<script>\n" + text.replace("</script", "<\\/script") + "\n</script>"
    html = re.sub(r"<link\b[^>]*>", style, html)
    inline = re.findall(r"<script(?![^>]*\bsrc\b)[^>]*>(.*?)</script>", html, re.S)
    html = re.sub(r'<script[^>]*\bsrc\s*=\s*["\']([^"\']+)["\'][^>]*>\s*</script>', script, html)
    return html, "\n".join(css), "\n".join(js + inline)


def bundle(folder: Path) -> str:
    """The whole page as one string: kit data and pictures it names travel inside it."""
    html, _, js = source(folder)
    kit = folder / "kit"
    text = html
    data, files = {}, {}
    for p in sorted(kit.glob("*.json")):
        if p.name in text:
            data["kit/" + p.name] = json.loads(p.read_text())
    named = set()
    if "kit/frames.json" in data:
        named = {m["file"] for k, m in data["kit/frames.json"]["maps"].items() if re.search(rf"\b{k}\b", js) or ".maps" in js}
    for p in sorted(kit.iterdir()):
        if p.suffix in KINDS and (p.name in named or p.name in text or (p.name == "map.webp" and "map.json" in text)):
            files[p.name] = _uri(p)
    for name, uri in files.items():
        html = re.sub(rf'((?:src|href)\s*=\s*["\'])kit/{re.escape(name)}(["\'])', lambda m, u=uri: m[1] + u + m[2], html)
        html = re.sub(rf"url\(\s*[\"']?kit/{re.escape(name)}[\"']?\s*\)", lambda m, u=uri: f"url({u})", html)
    pack = lambda d: json.dumps(d, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")  # noqa: E731
    shim = ("<script>window.KIT_FILES=" + pack(files) + ";{const D=" + pack(data) + ",f0=self.fetch;self.fetch=(u,o)=>{const k=String(u).replace(/^\\.\\//,'');"
            "return k in D?Promise.resolve({ok:true,status:200,json:()=>Promise.resolve(D[k])}):f0(u,o)}}</script>")
    head = re.search(r"<head[^>]*>", html)
    if not head or "</body>" not in html:
        raise PageError("index.html needs a <head> and a closing </body>")
    html = html[:head.end()] + shim + html[head.end():]
    cut = html.rindex("</body>")
    return html[:cut] + FRAME + html[cut:]


# ---- the numbers ----------------------------------------------------------------------------------------------------------------

NUM = r"(\d[\d,]*(?:\.\d+)?)"
UNIT = {"pct": r"\s*(?:%|percent\b|&#37;)", "in": r"[\s\u00a0-]*(?:inch(?:es)?\b|in\b(?!\s+(?:the|a|all|his|her|their|this|that|[A-Z]))|″)", "mph": r"\s*mph\b", "ft": r"\s*(?:ft\b|feet\b|foot\b)",
        "f": r"\s*(?:°\s*F?\b|°|degrees\b)", "mi": r"\s*(?:miles?\b|mi\b)"}
LINK = r"\s*(?:to|and|–|-|or)\s*"


def said(text: str) -> list[tuple[str, float, int]]:
    """[(unit, value, decimals)] for every number with a unit: "2 to 4 inches" is two."""
    out = []
    for unit, pat in UNIT.items():
        for m in re.finditer(NUM + r"(?:\s*(?:%|°))?(?:" + LINK + NUM + ")?" + pat, text, re.I if unit != "in" else 0):
            for g in (m[1], m[2]):
                if g:
                    v = g.replace(",", "").rstrip(".")
                    out.append((unit, float(v), len(v.split(".")[1]) if "." in v else 0))
    return out


class _Words(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        self.skip += tag in ("script", "style")
        self.out += [v for k, v in attrs if k in ("aria-label", "alt", "title") and v] + ([" "] if tag not in ("b", "i", "em", "strong", "span", "small", "sup") else [])

    def handle_endtag(self, tag):
        self.skip -= tag in ("script", "style") and self.skip > 0

    def handle_data(self, d):
        if not self.skip:
            self.out.append(d)


def typed(folder: Path) -> list[str]:
    """The words written into the page: its HTML text, and its scripts' sentences with `${...}` taken out."""
    html, _, js = source(folder)
    w = _Words()
    w.feed(re.sub(r"<script\b.*?</script>|<style\b.*?</style>", " ", html, flags=re.S))
    out = ["".join(w.out)]
    js = re.sub(r"/\*.*?\*/|(?<![:\"'`])//[^\n]*", " ", js, flags=re.S)
    for m in re.finditer(r"`((?:[^`\\]|\\.)*)`|\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'", js):
        s = re.sub(r"\$\{(?:[^{}]|\{[^{}]*\})*\}", "¤", next(g for g in m.groups() if g is not None))
        s = re.sub(r"<[^>]*>", " ", s)
        if re.search(r"[A-Za-z]{3,}\s|\s[A-Za-z]{3,}|\d\s*(?:mph|inch|°)", s) and not re.search(r"[;{}]|:\s*[\d#]|\b(?:rgba?|hsla?|calc|translate|scale)\(", s):
            out.append(s)
    return out


def pool(kit: Path) -> dict[str, set[float]]:
    """Every number the page may type, by unit: the briefing's own words, its facts, what was read on the ground, the gauges."""
    got: dict[str, set[float]] = {u: set() for u in UNIT}
    read = lambda n: (kit / n).read_text() if (kit / n).is_file() else ""  # noqa: E731
    for t in (read("briefing.md"), read("ground.md"), json.dumps(json.loads(read("facts.json") or "{}"), ensure_ascii=False)):
        for u, v, _ in said(t):
            got[u].add(v)
    f = json.loads(read("facts.json") or "{}")
    for e in f.get("events") or []:
        ps = [e.get("team_pct"), e.get("models_pct"), *(e.get("each_model_pct") or {}).values()]
        got["pct"] |= {float(p) for p in ps if p is not None} | {100.0 - p for p in ps if p is not None}
        got["in"] |= {float(v) for v in (e.get("american_runs_amount_in") or {}).values()}
    for r in (json.loads(read("rivers.json") or "{}")).get("rivers") or []:
        got["ft"] |= {float(v) for v in r["flood_ft"].values()} | {float(x[0]) for x in r["past_crests"]} | {float(x["at_ft"]) for x in r["floods"] if x["at_ft"] is not None}
        got["ft"] |= {float(r["peak"]["ft"])} if r.get("peak") else set()
        got["mi"] |= {float(r["miles_off"])} | ({float(r["mile"])} if r.get("mile") is not None else set())
        for w in r["floods"]:
            for u, v, _ in said(w["words"]):
                got[u].add(v)
    pl = json.loads(read("places.json") or "{}")
    got["mi"] |= {float(p["mile"]) for p in pl.get("places") or [] if p.get("mile") is not None}
    got["ft"] |= {float(p["height_ft"]) for p in pl.get("places") or [] if p.get("height_ft") is not None}
    if pl.get("route"):
        got["mi"].add(float(pl["route"]["miles"]))
        got["mph"].add(float(pl["route"]["steady_mph"]))
    return got


def known(unit: str, v: float, nd: int, ok: dict[str, set[float]]) -> bool:
    return any(abs(round(x, nd) - v) < 1e-9 or abs(int(x * 10 ** nd + 0.5) / 10 ** nd - v) < 1e-9 for x in ok[unit])


def numbers(folder: Path, shown: list[str] | None = None) -> list[str]:
    """Numbers on the page that nothing stands behind."""
    kit = folder / "kit"
    ok = pool(kit)
    out = []
    for t in typed(folder):
        for u, v, nd in said(t):
            if not known(u, v, nd, ok):
                out.append(f"{_say(u, v, nd)}, typed in “{_near(t, v, nd)}”: not in the briefing, its facts or the gauges")
    chances = ok["pct"] | {float(x) for x in _shares(kit)}
    for t in shown or []:
        for u, v, nd in said(t):
            if u == "pct" and not any(abs(round(x, nd) - v) < 1e-9 for x in chances):
                out.append(f"{_say(u, v, nd)}, shown in “{_near(t, v, nd)}”: no source gives that percentage")
    return list(dict.fromkeys(out))


def _shares(kit: Path) -> set[int]:
    p = kit / "models.json"
    if not p.is_file():
        return set()
    return {s[k] for pl in json.loads(p.read_text())["places"] for s in pl["steps"] for k in ("wet_pct", "snowing_pct", "cloud_pct") if s.get(k) is not None}


def _say(u: str, v: float, nd: int) -> str:
    return f"{v:.{nd}f}" + {"pct": "%", "in": " in", "mph": " mph", "ft": " ft", "f": "°F", "mi": " miles"}[u]


def _near(t: str, v: float, nd: int) -> str:
    t = re.sub(r"\s+", " ", t)
    at = t.find(f"{v:.{nd}f}")
    return t[max(0, at - 35): at + 40].strip()


def times(folder: Path) -> list[str]:
    """Clock times typed on the page that no source says: for the designer to check, since a time to choose isn't a forecast."""
    kit = folder / "kit"
    text = " ".join((kit / n).read_text() for n in ("briefing.md", "ground.md", "facts.json") if (kit / n).is_file()).lower()
    pl = kit / "places.json"
    z = ZoneInfo(json.loads(pl.read_text())["tz"]) if pl.is_file() else ZoneInfo("America/New_York")
    pat = re.compile(r"\b(\d{1,2})(?::(\d\d))?\s*(am|pm)\b", re.I)
    norm = lambda m: (m[1], m[2] or "00", m[3].lower())  # noqa: E731
    ok = {norm(m) for m in pat.finditer(text)}
    if (kit / "rivers.json").is_file():
        for r in json.loads((kit / "rivers.json").read_text())["rivers"]:
            if r.get("peak"):
                t = datetime.fromisoformat(r["peak"]["at"].replace("Z", "+00:00")).astimezone(z)
                ok.add((f"{t:%I}".lstrip("0"), f"{t:%M}", f"{t:%p}".lower()))
    return list(dict.fromkeys(m[0] for t in typed(folder) for m in pat.finditer(t) if norm(m) not in ok))[:12]


# ---- the look -------------------------------------------------------------------------------------------------------------------

def sheets(folder: Path, name: str, wide: int, tall: int, across: int) -> list[str]:
    """Each long picture cut into columns side by side, so a whole page fits in one readable image."""
    from PIL import Image
    out = []
    for p in sorted(folder.glob(f"{name}-*.png")):
        if p.stem.endswith("-sheet"):
            continue
        im = Image.open(p).convert("RGB")
        im = im.resize((wide, max(1, round(im.height * wide / im.width))))
        n = max(1, -(-im.height // tall))
        n = min(n, across)
        sh = Image.new("RGB", (n * wide + (n - 1) * 16, min(tall, im.height)), (120, 120, 120))
        for i in range(n):
            sh.paste(im.crop((0, i * tall, wide, min(im.height, (i + 1) * tall))), (i * (wide + 16), 0))
        q = p.with_name(p.stem + "-sheet.png")
        sh.save(q)
        out.append(str(q.relative_to(config.ROOT)) if q.is_relative_to(config.ROOT) else str(q))
    return out


def look(folder: Path, page: Path, sizes: dict, seconds: int = 100) -> dict:   # pragma: no cover - needs a browser
    out = folder / "look"
    out.mkdir(exist_ok=True)
    for p in out.glob("*"):
        p.unlink()
    r = subprocess.run(["node", str(config.ROOT / "bb" / "pagelook.js"), str(page), str(out), json.dumps(sizes)], capture_output=True, text=True, timeout=seconds)
    if r.returncode:
        raise PageError("the page wouldn't open: " + (r.stderr or r.stdout)[-400:])
    return json.loads((out / "look.json").read_text())


def check(case: str, run: str, root: Path | None = None, looker=None) -> dict:
    """{ok, must: [...], look_at: [...], pictures: [...]}; <folder>/page.html is the last page that passed, so
    a later try that fails or runs out of time never takes a good page away."""
    c, folder = config.load("briefpage")["page"], pagekit.folder(case, run, root)
    must: list[str] = []
    notes: list[str] = []
    page = folder / "page.html"
    try:
        text = bundle(folder)
        kb = len(text.encode()) // 1024
        if kb > int(c["max_kb"]):
            must.append(f"the page is {kb} KB with its data; it can be {c['max_kb']} at most. The kit files it names all travel with it")
        draft = folder / "draft.html"
        draft.write_text(text)
        got = (looker or look)(folder, draft, c["sizes"])
    except (PageError, subprocess.TimeoutExpired, OSError, ValueError) as e:
        return _record(folder, {"ok": False, "must": [str(e)[:500]], "look_at": [], "pictures": []})
    words: list[str] = []
    for name, r in got.items():
        words += r["words"]
        must += [f"{name}: the page's script failed: {e}" for e in r["errors"]]
        if r["wide"] > 2:
            must.append(f"{name}: the page is {r['wide']} px wider than the screen, so it slides sideways")
        must += [f"{name}: runs off the screen: “{t}”" for t in r["off"]]
        if r["grows"]:
            must.append(f"{name}: the page keeps growing taller: it sits in a frame as tall as itself, so vh units feed on themselves")
        if sum(len(t) for t in r["words"]) < 200:
            must.append(f"{name}: almost nothing shows")
        notes += [f"{name}: cut off by its box: “{t}”" for t in r["cut"]] + [f"{name}: small type: {t}" for t in r["small"]] + [f"{name}: a small thing to tap: {t}" for t in r["tap"]]
    must += numbers(folder, list(dict.fromkeys(words)))
    notes += [f"a typed time no source says: {t}. Fine for a time he can choose" for t in times(folder)]
    pics = []
    for name, (w, _) in c["sizes"].items():
        if (folder / "look").is_dir():
            pics += sheets(folder / "look", name, w if w < 600 else 900, 1500, 4 if w < 600 else 2)
    if not must:
        page.write_text(text)
    return _record(folder, {"ok": not must, "kb": kb, "must": must, "look_at": notes[:20], "pictures": pics})


def _record(folder: Path, got: dict) -> dict:
    p = folder / "checks.json"
    try:
        rows = json.loads(p.read_text())
    except (OSError, ValueError):
        rows = []
    rows.append({"at_utc": pagekit._z(datetime.now(pagekit.UTC)), **{k: got[k] for k in ("ok", "must", "look_at")}})
    if folder.is_dir():
        p.write_text(json.dumps(rows, indent=1, ensure_ascii=False) + "\n")
    return got


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb page", description=__doc__.split("\n")[0])
    ap.add_argument("--case", required=True)
    ap.add_argument("--run", required=True)
    a = ap.parse_args(argv)
    got = check(a.case, a.run)
    print(json.dumps(got, indent=1, ensure_ascii=False))
    return 0 if got["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
