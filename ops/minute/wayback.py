"""The way back from a bad code update. Runs on the minute-alert server every 30 seconds, outside the code it guards,
as the same user, with the system's own Python. A code update never replaces this file.

`trial.json` (written by service.install) names the new copy and the last good one. The new copy has WAIT_S to report itself
healthy in health.json; if it crashes, hangs or never gets that far, the last good copy is made current and restarted.

    wayback.py /opt/minute /var/lib/minute
"""

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

WAIT_S = 420


def restart() -> None:
    subprocess.run(["pkill", "-f", "bb.minute.service --home"], check=False)      # systemd starts it again, from `current`


def step(root: Path, home: Path, now: float, kick=restart) -> str:
    trial = root / "trial.json"
    try:
        t = json.loads(trial.read_text())
    except OSError:
        return "none"
    new, old, since = t["release"], t["previous"], float(t["at"])
    if (root / "current").resolve().name != new:
        if now - since > 60:                    # never made current: nothing to undo
            trial.unlink()
        return "not current"
    try:
        h = json.loads((home / "health.json").read_text())
        at = datetime.fromisoformat(str(h["at"]).replace("Z", "+00:00")).timestamp()
        good = h.get("release") == new and h.get("healthy") is True and at > since
    except (OSError, ValueError, KeyError):
        good = False
    if good:
        trial.unlink()
        (home / "rolled_back.json").unlink(missing_ok=True)       # the last word is that an update worked
        return "good"
    if now - since < WAIT_S:
        return "waiting"
    back = root / "releases" / old
    if not re.fullmatch(r"first|[0-9a-f]{12}", old) or not back.is_dir():
        return "no way back"
    link = root / "back"
    link.unlink(missing_ok=True)
    link.symlink_to(back)
    os.replace(link, root / "current")
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    (home / "rolled_back.json").write_text(json.dumps({"release": new, "at": stamp}))
    trial.unlink()
    kick()
    return "undone"


if __name__ == "__main__":
    said = step(Path(sys.argv[1]), Path(sys.argv[2]), time.time())
    if said not in ("none", "waiting"):
        print(said)
