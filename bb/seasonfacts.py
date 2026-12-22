"""The season facts still open, with their defaults (level 5.4 segment 3; Implementation Plan "Open facts", E20).

    python -m bb.seasonfacts [--ask]
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone

from bb import config


def settings() -> dict:
    return config.load("kville")["open_facts"]


def facts(c: dict | None = None) -> list[dict]:
    c = c or settings()
    conf = c.get("confirmed") or {}
    return [{"fact": k, **v, "confirmed": conf.get(k)} for k, v in c["facts"].items()]


def unconfirmed(c: dict | None = None) -> list[str]:
    return [f["fact"] for f in facts(c) if not f["confirmed"]]


def due(today: date, c: dict | None = None) -> bool:
    """From `ask_from` until the first tenting night, unconfirmed facts are worth a notice."""
    c = c or settings()
    first = date.fromisoformat(str(config.load("kville")["first_tenting_night"]))
    return date.fromisoformat(str(c["ask_from"])) <= today <= first and bool(unconfirmed(c))


def ask_text(c: dict | None = None) -> str:
    """The E20 message: one numbered list of what's still a default, each with what Bluebird assumes now."""
    out = ["Season facts: reply with the numbers that changed (or \"all as assumed\").", ""]
    for i, f in enumerate([f for f in facts(c) if not f["confirmed"]], 1):
        out.append(f"{i}. {f['ask']} Bluebird assumes: {f['default']}.")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb seasonfacts", description=__doc__.splitlines()[0])
    ap.add_argument("--ask", action="store_true", help="print the E20 question")
    a = ap.parse_args(argv)
    if a.ask:
        print(ask_text())
        return 0
    for f in facts():
        state = f"confirmed {f['confirmed']}" if f["confirmed"] else "default"
        print(f"{f['fact']:24} {state:20} {f['default']}  ({f['where']})")
    today = datetime.now(timezone.utc).date()
    print(f"open: {len(unconfirmed())}; ask from {settings()['ask_from']}" + (" (due now)" if due(today) else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
