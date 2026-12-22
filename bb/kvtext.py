"""K-ville card words: probability phrases, the why line, the learning cap, the track record.

Product Document section 7 "Probability language" (round first, then pick the word; half-open
ranges), section 19 "Confidence", "Trust ramp" and "The K-ville tab". Code writes every word on
a K-ville card; the page only lays them out.
"""

from __future__ import annotations

import json

from bb import config

WORDS = (("almost no chance", lambda p: p < 5), ("very unlikely", lambda p: p < 20),
         ("unlikely", lambda p: p < 45), ("coin flip", lambda p: p <= 55),
         ("likely", lambda p: p <= 80), ("very likely", lambda p: p <= 95),
         ("almost certain", lambda p: True))

WHY = {"cold": None,
       "ice": "freezing rain or sleet in the forecast",
       "snow": "snow in the forecast",
       "nws": "an NWS winter watch, advisory or warning",
       "other": "wind or lightning (in the policy, never seen)",
       "programmed": "a scheduled event (game, P-Checks)"}


def why_text(dominant: str | None) -> str:
    if dominant == "cold":
        copy = config.load("kville")["threshold"]["card_copy"]          # "the app reading 32 or lower"
        return copy.replace("the app reading ", "the app reading dropping to ", 1)
    return WHY.get(dominant) or dominant or "?"


def word(pct: int, learning: bool = False) -> str:
    """The phrase for a displayed whole percent. While learning the arbiter, nothing stronger
    than "likely" or "unlikely" (section 19 trust ramp)."""
    w = next(name for name, ok in WORDS if ok(pct))
    if learning:
        w = {"almost no chance": "unlikely", "very unlikely": "unlikely",
             "very likely": "likely", "almost certain": "likely"}.get(w, w)
    return w


def frequency(pct: int) -> str:
    """"about 4 in 10" for the safety-relevant headline (section 7)."""
    if pct < 5:
        return "less than 1 in 20"
    if pct > 95:
        return "more than 19 in 20"
    return f"about {round(pct / 10)} in 10" if pct >= 10 else f"about 1 in {round(100 / pct)}"


def shift_start_words(night_iso: str | None) -> str | None:
    """"1 am" or "2:30 am": the shift start S for a night (config/kville.yaml night_hours, by the evening's weekday)."""
    if not night_iso:
        return None
    from datetime import date
    nh = config.load("kville")["night_hours"]
    hhmm = nh["fri_sat" if date.fromisoformat(str(night_iso)[:10]).weekday() in (4, 5) else "sun_thu"]["start"]
    h, m = (int(x) for x in hhmm.split(":"))
    ap = "am" if h < 12 else "pm"
    h12 = h % 12 or 12
    return f"{h12}:{m:02d} {ap}" if m else f"{h12} {ap}"


def event_line(night_iso: str | None) -> str:
    """What the headline percent is a chance of, and when (step 2 L1 0.4: the event and window in place of
    "about 1 in X")."""
    t = shift_start_words(night_iso)
    return f"Chance grace is in effect at your shift start{', ' + t if t else ''}"


def learning_nights(readings: list[dict]) -> int:
    """Nights with at least one in-window hand reading (bb.readings records)."""
    return len({r["night"] for r in readings if r.get("in_window")})


def display(pct: int) -> int:
    """A displayed whole percent, 0% to 100%"""
    return min(100, max(0, int(pct)))


def shown(pct: int, arbiter_nights: int) -> tuple[int, str]:
    """The displayed whole percent and its word, as the K-ville card shows them"""
    learning = arbiter_nights < config.load("kville")["trust"]["learning_nights"]
    pct = display(pct)
    return pct, word(pct, learning)


def decorate(payload: dict, arbiter_nights: int) -> dict:
    """Add the headline words to a `bb grace` night payload (level 2.4 shape)."""
    cfg = config.load("kville")["trust"]
    learning = arbiter_nights < cfg["learning_nights"]
    pct = display(payload["number_a_pct"])
    out = dict(payload)
    out["display_pct"] = pct
    out["word"] = word(pct, learning)
    # step 2 L1 0.4: the event and its window, not "about 1 in X" (frequency() stays for the backtest's tables)
    out["event_line"] = event_line(payload.get("night_date"))
    out["why"] = "Mostly " + why_text(payload.get("dominant")) + "."
    # step 2 L1 0.2: the phone-app correction is zero and not yet measured; one plain line says so
    off = config.load("kville").get("offset_note") or {}
    if off.get("show"):
        out["offset_note"] = off["line"]
    out["learning"] = f"Learning the arbiter ({arbiter_nights} of {cfg['learning_nights']} nights of readings)" if learning else None
    return out


def track_record(score: dict, ecall: dict) -> dict:
    """The K-ville tab's track record, day one = the backtest (section 19 trust ramp), from the
    level 2.3 score and E_call replay files."""
    # the live model's shipped numbers (B, A where ECMWF is missing) when scored; else model A's
    live = score.get("shipped_live")
    g = live or score["shipped"]["16:22|s"]
    t = live["track"] if live else score["cells"]["16:22|s"]["track"]
    rp = ecall["replay"]["16:22"]["track"]
    return {"source": "backtest", "title": "Track record (backtest, before any live night)",
            "lines": [
                f"Nights we said 60% or more: the airport froze about {round(t['hi']['froze'])} of {t['hi']['said']}.",
                f"Nights we said 30% or less: froze about {round(t['lo']['froze'])} of {t['lo']['said']}.",
                f"Last two seasons replayed: said 60% or more, graced {rp['hi']['froze']:g} of {rp['hi']['said']}; "
                f"said 30% or less, graced {rp['lo']['froze']:g} of {rp['lo']['said']}.",
                f"Skill against the normal rate for the week: {g['bss']:.2f} (90% range {g['bss_lo']:.2f} to {g['bss_hi']:.2f})."],
            "standing": "Bluebird is not a safety system."}


def live_lines(rows: list[dict]) -> list[str]:
    """The season so far (level 5.3, JC-186)"""
    first = str(config.load("kville").get("first_tenting_night", ""))
    rs = [r for r in rows if r["issuer"] == "bb_baseline" and r["checkpoint"] == "afternoon" and r["date"] >= first]
    if not rs:
        return []
    hi = [r for r in rs if r["p"] >= 0.6]
    lo = [r for r in rs if r["p"] <= 0.3]
    n = len(rs)
    return [f"This season so far ({n} night{'s' if n != 1 else ''} with a tap): said 60% or more, graced "
            f"{sum(int(r['y']) for r in hi)} of {len(hi)}; said 30% or less, graced {sum(int(r['y']) for r in lo)} of {len(lo)}."]


def load_track(ledger_root=None) -> dict:
    from bb import ledger, scoring
    cfg = config.load("backtest")
    sc = json.loads((config.ROOT / cfg["score"]["out_dir"] / "score.json").read_text())
    ec = json.loads((config.ROOT / cfg["ecall"]["out_dir"] / "ecall.json").read_text())
    out = track_record(sc, ec)
    try:
        live = live_lines(scoring.kville_items(ledger.read(ledger_root or config.ROOT / "ledger")))
    except (OSError, ValueError, KeyError):
        live = []
    if live:
        out = {**out, "title": "Track record", "lines": live + out["lines"]}
    return out
