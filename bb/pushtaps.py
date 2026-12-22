"""An unreadable listing gives None: the push goes ahead on config's limit. A storm warning lost to a failed listing
would cost more than one push during a pause.
"""

from __future__ import annotations

import json
from pathlib import Path

from bb import config

OUT_DIR = "out/taps"
APPSTATE = "out/appstate.json"
LIST = {"do": "list_taps", "out_dir": OUT_DIR,
        "say": "ArtifactData: action list, url APP, collection taps, out_dir out/taps (repeat with the cursor into the "
               "same out_dir while it says there are more pages). Then call next --taps listed (or --taps failed if "
               "the call failed)."}


def load(result: str | None, root: Path | None = None) -> dict | None:
    """The app state after `--taps RESULT`, rebuilt from the listing; None when it could not be read."""
    root = root or config.ROOT
    (root / APPSTATE).unlink(missing_ok=True)      # never an older answer
    if result != "listed":
        return None
    from bb import dispatchnext
    code, _ = dispatchnext._run("appstate", ["--listing-dir", str(root / OUT_DIR / "taps"), "--out", str(root / APPSTATE)])
    if code:
        return None
    try:
        return json.loads((root / APPSTATE).read_text())
    except (OSError, ValueError):
        return None
