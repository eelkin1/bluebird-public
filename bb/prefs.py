"""The latest valid `survey` tap is checked against config/survey.yaml and written to
config/preferences.yaml: act-at thresholds p* per plan type, the K-ville swap margin, and the
go-home time. Code acts when a probability reaches p*; the team never guesses these.

    python -m bb.prefs --listing-dir out/taps/taps [--out config/preferences.yaml]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from bb import cards, config


class Invalid(ValueError):
    pass


def check(answers: dict, survey: dict | None = None) -> dict:
    """Validated preferences from one survey's answers. Every question must be answered."""
    sv = survey or config.load("survey")
    act = answers.get("act_at")
    if not isinstance(act, dict) or set(act) != set(sv["act_at"]["questions"]):
        raise Invalid(f"act_at must answer {sorted(sv['act_at']['questions'])}")
    for k, v in act.items():
        if v not in sv["act_at"]["options"]:
            raise Invalid(f"act_at.{k}={v!r} not one of {sv['act_at']['options']}")
    if answers.get("swap_margin") not in sv["swap_margin"]["options"]:
        raise Invalid("swap_margin not an offered option")
    if answers.get("home_by") not in sv["home_by"]["options"]:
        raise Invalid("home_by not an offered option")
    return {"act_at": {k: float(act[k]) for k in sorted(act)},
            "kville": {"swap_margin_points": int(answers["swap_margin"]), "home_if_called_by": answers["home_by"]}}


def latest(taps: list[dict], survey: dict | None = None) -> tuple[dict, dict] | None:
    sv = survey or config.load("survey")
    ss = sorted((t for t in taps if t["kind"] == "survey" and t["survey_version"] == sv["version"]),
                key=lambda t: (t["tapped_utc"], t["tap_id"]))
    for t in reversed(ss):
        try:
            return t, check(t["answers"], sv)
        except Invalid:
            continue
    return None


def render(tap: dict, prefs: dict) -> str:
    head = ("# Owner's preferences, from the page's 5-minute survey (Plan E14). Written by\n"
            "# `python -m bb.prefs`; change by retaking the survey or by asking the Chief (echoed as a\n"
            f"# diff, applied after he confirms). Source tap: {tap['tap_id']} at {tap['tapped_utc']}.\n")
    return head + yaml.safe_dump(prefs, sort_keys=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.prefs", description=__doc__.splitlines()[0])
    ap.add_argument("--listing-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=config.ROOT / "config" / "preferences.yaml")
    args = ap.parse_args(argv)
    valid, _ = cards.sort_taps(cards.load_listing_dir(args.listing_dir))
    got = latest(valid)
    if not got:
        print("no valid survey yet")
        return 1
    args.out.write_text(render(*got))
    print(f"preferences from {got[0]['tap_id']} -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
