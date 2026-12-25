"""- the hourly refresh asks for a run's numbers once, and reuses them until the next run is out;
- when the service refuses, the last run's numbers stand, for up to config enskeep max_age_h hours
  after that run began, and the gap is still written down.

A pull is stored in the screen or refresh record that made it (`ens_pull`, newest last); records are run-unique, so
nothing is overwritten. Keyed by point, family and exact window: another window is another pull.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import config

def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def key(lat: float, lon: float, fam: str, start: datetime, end: datetime, var: str = "snowfall") -> str:
    """Snow keeps the short key older records have; rain over the same window is another pull."""
    return f"{lat:.3f},{lon:.3f}|{fam}|{_utc(start)}|{_utc(end)}" + ("" if var == "snowfall" else f"|{var}")


class Keep:
    """`old`: entries by key from earlier records. `new`: what this run pulled (saved with `dump`)."""

    def __init__(self, old: dict | None = None, now: datetime | None = None, max_age_h: float = 0.0):
        self.old = old or {}
        self.now = now or datetime.now(timezone.utc)
        self.max_age_h = float(max_age_h)
        self.new: dict[str, dict] = {}
        self.used: dict[str, dict] = {}

    def find(self, k: str, init: datetime | None = None, need_timing: bool = False) -> dict | None:
        """The kept entry: of exactly run `init`, or (init None) of any run young enough."""
        e = self.new.get(k) or self.old.get(k)
        if not e or (need_timing and not e.get("timing")):
            return None
        t = datetime.fromisoformat(e["init_utc"].replace("Z", "+00:00"))
        if init is not None:
            ok = t == init
        else:
            ok = self.now - t <= timedelta(hours=self.max_age_h)
        if not ok:
            return None
        self.used[k] = e
        return e

    def add(self, k: str, entry: dict) -> None:
        self.new[k] = entry

    def dump(self) -> dict:
        """What the next run needs: this run's pulls plus the kept entries it used. Empty when nothing was pulled."""
        if not self.new:
            return {}
        def small(e: dict) -> dict:
            return dict(e, members={m: round(v, 4) for m, v in (e.get("members") or {}).items()})
        return {k: small(e) for k, e in {**self.used, **self.new}.items()}


def load(dirs: list[Path], now: datetime) -> Keep:
    """The newest record with an `ens_pull` in `dirs` (screens and hourly refreshes; names sort by time)."""
    c = config.load("enskeep")
    names = sorted((p for d in dirs if d.exists() for p in d.glob("*.json")), key=lambda p: p.stem[1:])
    for p in reversed(names[-int(c["look_back_records"]):]):
        try:
            got = json.loads(p.read_text()).get("ens_pull")
        except (OSError, ValueError, AttributeError):
            continue
        if got:
            return Keep(got, now, c["max_age_h"])
    return Keep({}, now, c["max_age_h"])
