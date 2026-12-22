"""Run metadata: who made a number, when, and with which code (Product Document sections 23, 24).

A run id is unique per run and sorts by time: one letter for the kind of run, then the UTC
start, e.g. `r20261129T171227Z` (scheduled run) or `i20261129T202014Z` (intake). Records go
to run-unique paths built from it, so no file is ever written by two runs.
"""

from __future__ import annotations

import os
import re
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from bb import __version__, cards

KINDS = {"r": "scheduled run", "i": "intake", "d": "desk", "b": "build", "t": "test",
         "h": "morning dispatcher (7:12 heartbeat)", "a": "afternoon dispatcher (4:22)",
         "m": "morning run (7:12 Standing Watch, level 4.5)"}
RUN_ID = re.compile(r"^[ridbtham]\d{8}T\d{6}Z(-[0-9a-f]{4})?$")


def new_run_id(kind: str = "r", now: datetime | None = None, suffix: bool = False) -> str:
    if kind not in KINDS:
        raise ValueError(f"run kind must be one of {sorted(KINDS)}")
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    rid = kind + now.strftime("%Y%m%dT%H%M%SZ")
    return rid + "-" + secrets.token_hex(2) if suffix else rid


def valid_run_id(run_id: str) -> bool:
    return bool(RUN_ID.match(run_id))


@dataclass
class RunMeta:
    run_id: str
    started_utc: str
    desk_version: str
    bb_version: str = __version__
    environment: str = field(default_factory=lambda: os.environ.get("BLUEBIRD_ENV", "unknown"))

    def to_dict(self) -> dict:
        return asdict(self)


def current(run_id: str | None = None, now: datetime | None = None,
            desk_version: str | None = None) -> RunMeta:
    """The metadata for this process. A run passes its id down in BLUEBIRD_RUN_ID so every
    bb command it calls stamps the same run."""
    now = now or datetime.now(timezone.utc)
    rid = run_id or os.environ.get("BLUEBIRD_RUN_ID") or new_run_id("b", now)
    if not valid_run_id(rid):
        raise ValueError(f"bad run id {rid!r}")
    return RunMeta(rid, cards.utc_text(now), desk_version or cards.desk_version())
