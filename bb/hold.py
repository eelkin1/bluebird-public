"""Exit 0 when the time has come, 3 when the call's maximum ran out first (call again).
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timezone


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.hold")
    ap.add_argument("--until", required=True)
    ap.add_argument("--max", type=float, default=590)
    a = ap.parse_args(argv)
    t = datetime.fromisoformat(a.until.replace("Z", "+00:00"))
    left = (t - datetime.now(timezone.utc)).total_seconds()
    if left > 0:
        time.sleep(min(left, max(0.0, min(a.max, 590))))
    done = datetime.now(timezone.utc) >= t
    print(f"hold: {'released' if done else 'still before'} {a.until}")
    return 0 if done else 3


if __name__ == "__main__":
    sys.exit(main())
