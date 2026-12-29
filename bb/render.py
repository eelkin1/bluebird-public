"""`bb render`: fill `{{ref:<id>|<format>}}` placeholders with numbers (level 3.2).

Formats: pct (probability as a displayed percent), word (the probability word for the displayed
percent), pctword ("likely (65%)"), freq ("about 4 in 10", for safety-relevant events), degF,
degFdelta, in, mph, hours, count, line (an event in words, amount included: "3 inches or more of rain").

    bb render --case <id> --run RUN

reads the run's `draft.md`, writes `briefing.md` (once; the quick take may be re-rendered before it is posted) and a trace (with --quick: `quick.md`
from `bb lint --quick` → `quick_take.md`, and prints the text for the intake reply); no command takes a path
(bb.output). Refuses (exit 1) if any placeholder fails to resolve; run `bb lint` first.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

from bb import refs, units

WORDS = [  # (lower, lower inclusive, upper, upper inclusive, phrase): half-open, every % one word
    (0, True, 5, False, "almost no chance"),
    (5, True, 20, False, "very unlikely"),
    (20, True, 45, False, "unlikely"),
    (45, True, 55, True, "roughly even odds"),
    (55, False, 80, True, "likely"),
    (80, False, 95, True, "very likely"),
    (95, False, 100, True, "almost certain"),
]
FORMATS = {"pct", "share", "word", "pctword", "freq", "degF", "degFdelta", "in", "mph", "hours", "count", "quote", "line"}
STARTS = re.compile(r"(?:^|\n|[.!?:]\s|[.!?]\*\*\s)[\s>#*-]*$")      # a sentence, heading or bullet starts here
PROB_FORMATS = {"pct", "word", "pctword", "freq"}
SMALL = {0.5: "half an inch", 1.0: "an inch"}


def _amount(m: float) -> str:
    inches = round(units.from_si(m, "length", "inch"), 2)
    return SMALL.get(inches) or f"{inches:g} inches"


def phrase(ev: dict) -> str:
    """The event in a few words, from its variable and line; its own wording when code has no phrase for it."""
    th = ev.get("threshold") or {}
    v, var, cold = th.get("value"), ev.get("variable"), str(th.get("op", ">=")).startswith("<")
    if v is not None and var == "snow_depth_new":
        return "any snow" if v < 0.005 else f"{_amount(v)} or more of snow"
    if v is not None and var == "ice_accretion":
        return "freezing rain" if v < 0.001 else f"{_amount(v)} or more of ice"
    if v is not None and var == "precip_amount":
        if v < 0.001:
            return "rain or snow" if "snow" in (ev.get("wording") or "").lower() else "rain"
        return f"{_amount(v)} or more of rain"
    if v is not None and var == "wind_gust":
        return f"gusts of {units.render(v, 'speed', 0)} or more"
    if var == "thunderstorm":
        return "a thunderstorm"
    if v is not None and var == "air_temperature":
        deg = units.render(v, "temperature", 0)
        strict = str(th.get("op")) in ("<", ">")
        if cold:
            return f"a low below {deg}" if strict else f"a low of {deg} or colder"
        return f"a high above {deg}" if strict else f"a high of {deg} or hotter"
    return (ev.get("wording") or "the weather you asked about").rstrip(".")


def display_pct(p: float) -> int:
    x = 100.0 * p
    r = 5 * math.floor(x / 5 + 0.5) if 10 <= x <= 90 else math.floor(x + 0.5)
    return int(min(max(r, 0), 100))


def pct_text(p: float) -> str:
    """The one display rule for a probability on any surface (step 1 F2 1.8): "85%"."""
    return f"{display_pct(p)}%"


def word(pct: int) -> str:
    for lo, lo_in, hi, hi_in, phrase in WORDS:
        if (pct > lo or (lo_in and pct == lo)) and (pct < hi or (hi_in and pct == hi)):
            return phrase
    raise ValueError(f"no word for {pct}%")


def fmt(value, f: str, kind: str) -> str:
    if (f == "quote") != (kind == "unofficial"):
        raise refs.RefError("the quote format is only for Scout items (scout-N), and Scout items only take quote")
    if f == "quote":
        return f"\u201c{value['what']}\u201d ({value['source_host']}, unofficial: {value['url']})"
    if (f == "line") != (kind == "event"):
        raise refs.RefError("the line format is only for q-<event>.line, told-<id>.watch.<N>.line, told-<id>.storms.<N>.line and fail-<N>.sign, and they only take line")
    if f == "line":
        return value
    if (f in PROB_FORMATS or f == "share") and not 0 <= value <= 1:
        raise refs.RefError(f"{value} is not a probability")
    if f == "pct":
        s = f"{display_pct(value)}%"
    elif f == "share":
        # a member share is a count, not a forecast: exact, no 1-99 floor, no rounding to 5s
        s = f"{math.floor(100.0 * value + 0.5)}%"
    elif f == "word":
        s = word(display_pct(value))
    elif f == "pctword":
        d = display_pct(value)
        s = f"{word(d)} ({d}%)"
    elif f == "freq":
        s = f"about {max(1, min(9, math.floor(value * 10 + 0.5)))} in 10"
    elif f == "degF":
        s = units.render(value, "temperature")
    elif f == "degFdelta":
        s = units.render_delta(value)
    elif f == "in":
        s = units.render(value, "length")
    elif f == "mph":
        s = units.render(value, "speed")
    elif f == "hours":
        s = f"{value / 3600:.0f} h" if abs(value / 3600 - round(value / 3600)) < 1e-9 else f"{value / 3600:.1f} h"
    elif f == "count":
        s = f"{int(round(value))}"
    else:
        raise refs.RefError(f"unknown format {f!r}")
    return s + (" (judgment)" if kind == "judgment" else "")


def render(text: str, case_id: str, run_id: str | None, root: Path | None = None) -> tuple[str, list[dict]]:
    """Filled text and one trace row per placeholder (ref, format, value, type, shown)."""
    trace: list[dict] = []

    def sub(m):
        val, kind, cmd = refs.resolve(m["ref"], case_id, run_id, root)
        f = m["fmt"]
        if f == "pct" and m["ref"].endswith(".share"):
            f = "share"  # member shares never take the probability display rules
        shown = fmt(val, f, kind)
        if kind == "event" and STARTS.search(text[:m.start()]):
            shown = shown[:1].upper() + shown[1:]
        trace.append({"ref": m["ref"], "format": m["fmt"], "value": val, "type": kind,
                      "command": cmd, "shown": shown})
        return shown

    return refs.PLACEHOLDER.sub(sub, text), trace


def _words_cfg() -> dict:
    from bb import config
    return config.load("lint")["words_only"]


def words_only_banner() -> str:
    return _words_cfg()["banner"]


def words_only(case_id: str, run_id: str, root: Path | None = None) -> bool:
    """True when the run's baseline.json exists and no event in it has a p_base: the briefing is
    then the team's reading in words (desk reliability segment 2)."""
    from bb import case as bbcase
    f = bbcase.run_dir(case_id, run_id, root) / "baseline.json"
    if not f.is_file():
        return False
    evs = json.loads(f.read_text()).get("events") or []
    asm = f.with_name("assembled.json")            # the forecasters' own odds can number what the models can't (bb.carryon.fill)
    evs += (json.loads(asm.read_text()).get("events") or []) if asm.is_file() else []
    return not any(e.get(k) is not None for e in evs for k in ("p_base", "p_team"))


def main(argv: list[str] | None = None) -> int:
    from bb import case as bbcase
    from bb.output import atomic_write
    ap = argparse.ArgumentParser(prog="bb render")
    ap.add_argument("--case", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--quick", action="store_true", help="the quick take: quick.md (after bb lint --quick)")
    a = ap.parse_args(argv)
    try:
        rdir = bbcase.run_dir(a.case, a.run)
        src, dst = ("quick.md", "quick_take.md") if a.quick else ("draft.md", "briefing.md")
        text, trace = render((rdir / src).read_text(), a.case, a.run)
        wo = (not a.quick) and words_only(a.case, a.run)
        if wo:
            banner = words_only_banner()
            text = banner + "\n\n" + text.replace(banner, "").lstrip()
        out = rdir / dst
        if not a.quick:
            # Desk reliability segment 4: a briefing may be re-rendered (to fix a wording slip)
            # until its card is written, i.e. until this run has moved the case to published.
            # Lint gates every render; the previous render is kept as briefing.prev.md.
            from bb import lint
            errs = [e for e in lint.check_draft((rdir / src).read_text(), a.case, a.run)
                    if e["kind"] not in lint.WARN_KINDS]
            if errs:
                raise bbcase.CaseError(f"draft.md fails lint ({len(errs)} problem(s)); run bb lint and fix it first")
            try:
                ph = bbcase.read_phase(a.case)
            except bbcase.CaseError:
                ph = {}
            if ph.get("phase") == "published" and ph.get("run_id") == a.run:
                raise bbcase.CaseError("the card is already written for this run; the briefing can't change now")
            if out.exists():
                atomic_write(rdir / "briefing.prev.md", out.read_bytes())
        atomic_write(out, text.encode())
        atomic_write(rdir / ("quick_trace.json" if a.quick else "render_trace.json"),
                     (json.dumps(trace, indent=1) + "\n").encode())
    except (refs.RefError, bbcase.CaseError, OSError, ValueError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    print(json.dumps({"ok": True, "numbers": len(trace)}
                     | ({"text": text} if a.quick else {"words_only": wo})))
    return 0


if __name__ == "__main__":
    sys.exit(main())
