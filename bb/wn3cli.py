"""`bb wn3 <subcommand>` dispatcher. Segment 4 adds `fetch` (the wn3-fetch task only; no seat
runs it, ops/policy/seats.json wn3_never) and `purge` (the deletion path, section 24; no seat runs
it either). Seat subcommands arrive with W-N2."""
from __future__ import annotations

import sys

SUBS = {"fetch": "wn3fetch", "purge": "wn3purge"}
SEAT = {"point": "main_point", "trend": "main_trend", "cloud": "main_cloud", "wind": "main_wind",
        "compare": "main_compare", "precip": "main_precip", "runs": "main_runs",
        "cross": "main_cross"}   # + precip, runs: level 4.4b     # bb/wn3seat.py (W-N2)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in SEAT:
        from bb import wn3seat
        return getattr(wn3seat, SEAT[argv[0]])(argv[1:])
    if not argv or argv[0] not in SUBS:
        print(f"usage: bb wn3 {{{','.join([*SUBS, *SEAT])}}} ...", file=sys.stderr)
        return 2
    import importlib
    return importlib.import_module(f"bb.{SUBS[argv[0]]}").main(argv[1:])


if __name__ == "__main__":
    sys.exit(main())
