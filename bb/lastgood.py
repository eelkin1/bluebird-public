"""What the drills found: with the National Blend down, a trip under a High Wind Warning turned to "No weather trouble in sight";
with the Weather Service down, warnings read 15 minutes earlier vanished from the cards;
with the American ensemble down, a snow watch closed as if the snow had gone. So a source that fails is answered from
its last good reply, with the time it was read, and the card says so. The gap is still written down.

A reply is stored in the screen or refresh record that used it (`last_good`: {source|point: {at_utc, got}}). A kept reply keeps the
time it was really read, so it ages out after config `max_age_h` even when the outage goes on for days.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from bb import config

ODDS_KEYS = ("place", "date", "day", "hazard", "p", "partial", "cycle", "totals")


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _at(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


class Missing(OSError):
    """A source answered with nothing usable."""


class LastGood:
    """`old`: replies from earlier records. `new`: what this run read. `used`: the kept ones it had to fall back on."""

    def __init__(self, old: dict | None = None, now: datetime | None = None):
        self.old, self.now = old or {}, now or datetime.now(timezone.utc)
        self.new: dict[str, dict] = {}
        self.used: dict[str, dict] = {}
        self.errors: list[str] = []

    def read(self, source: str, point: str, fetch):
        """The source's answer now, or its last good one. With neither, the source's own error goes up."""
        k = f"{source}|{point}"
        try:
            got = fetch()
        except Exception as e:  # noqa: BLE001 - whatever went wrong, the last answer is better than none
            old = self.old.get(k)
            if not old or self.now - _at(old["at_utc"]) > timedelta(hours=float(config.load("lastgood")["max_age_h"][source])):
                raise
            self.used[k] = old
            self.errors.append(f"{source} {point}: {type(e).__name__}; used the answer from {old['at_utc']}"[:160])
            return old["got"]
        self.new[k] = {"at_utc": _utc(self.now), "got": got}
        return got

    def dump(self) -> dict:
        return {**self.old_enough(), **self.new}

    def old_enough(self) -> dict:
        """Kept replies still young enough to be needed next time (a second bad hour in a row)."""
        top = config.load("lastgood")["max_age_h"]
        return {k: v for k, v in self.old.items() if self.now - _at(v["at_utc"]) <= timedelta(hours=float(top.get(k.split("|")[0], 0)))}

    def kept(self) -> list[dict]:
        """What this run took from an earlier reading: one line per source, its oldest reading."""
        out: dict[str, str] = {}
        for k, v in self.used.items():
            s = k.split("|")[0]
            out[s] = min(out.get(s, v["at_utc"]), v["at_utc"])
        return [{"source": s, "at_utc": at} for s, at in sorted(out.items())]


def words(kept: list[dict], tz) -> str:
    """One plain sentence for a card: "Not answering right now, so this uses the last reading: Weather Service warnings from Thu 9:27 am."."""
    names = config.load("lastgood")["names"]
    bits = [f"{names[k['source']]} from {_at(k['at_utc']).astimezone(tz):%a %-I:%M %p}".replace("AM", "am").replace("PM", "pm") for k in kept]
    return f" Not answering right now, so this uses the last reading: {'; '.join(bits)}." if bits else ""


def blind(rec: dict) -> bool:
    """The odds or the warnings a calm rests on have nothing to show: no card may call the weather clear."""
    return any(str(g).startswith(("nbm", "nws alerts")) and "; used the answer from" not in g for g in rec.get("gaps") or [])


def missing_words(gaps: list[str]) -> str:
    """What has nothing to show at all, by name: "Didn't come in: Weather Service warnings; the tide gauge."."""
    left = [g for g in gaps if "; kept the" not in g and "; used the answer from" not in g]
    names = config.load("lastgood")["missing"]
    said = list(dict.fromkeys(next((v for k, v in names.items() if g.startswith(k)), "some model data") for g in left))
    return f" Didn't come in: {'; '.join(said)}." if said else ""


def wrap(src, keep: LastGood):
    """`src` (bb.watch.Sources) with the sources a card leans on answered from their last good reply when they fail."""
    rivers0 = src.rivers
    nbm0, gefs0, alerts0, gusts0, spc0 = src.nbm, src.gefs, src.alerts, src.gusts, src.spc

    def odds(name: str, fetch, d: date, pts: dict) -> list[dict]:
        def go():
            rows = fetch(d, pts)
            if rows and rows[0].get("hazard") == "gap":
                raise Missing("no run had every file")
            return [{k: r[k] for k in ODDS_KEYS if k in r} for r in rows]
        return [r for r in keep.read(name, "all", go) if r.get("place") in pts]

    def nbm(d: date, pts: dict) -> list[dict]:
        return odds("nbm", nbm0, d, pts)

    def gefs(d: date, pts: dict) -> list[dict]:
        return odds("gefs", gefs0, d, pts)

    def alerts(lat: float, lon: float) -> list[dict]:
        got = keep.read("alerts", f"{lat:.3f},{lon:.3f}", lambda: alerts0(lat, lon))
        return [a for a in got if not a.get("ends") or _at(a["ends"]) > keep.now]

    def rivers(lat: float, lon: float) -> list[dict]:
        got = keep.read("alerts", f"rivers {lat:.3f},{lon:.3f}", lambda: rivers0(lat, lon))
        return [r for r in got if not r.get("ends") or _at(r["ends"]) > keep.now]

    def gusts(lat: float, lon: float) -> dict[str, float]:
        return keep.read("gusts", f"{lat:.3f},{lon:.3f}", lambda: gusts0(lat, lon))

    def spc(lat: float, lon: float, today: date) -> list[dict]:
        return keep.read("spc", f"{lat:.3f},{lon:.3f}", lambda: spc0(lat, lon, today))

    src.nbm, src.gefs, src.alerts, src.gusts, src.spc, src.rivers, src.last = nbm, gefs, alerts, gusts, spc, rivers, keep
    return src


def load(dirs: list[Path], now: datetime) -> LastGood:
    """The newest record with a `last_good` in `dirs` (screens and hourly refreshes; names sort by time)."""
    names = sorted((p for d in dirs if d.exists() for p in d.glob("*.json")), key=lambda p: p.stem[1:])
    for p in reversed(names[-int(config.load("lastgood")["look_back_records"]):]):
        try:
            got = json.loads(p.read_text()).get("last_good")
        except (OSError, ValueError, AttributeError):
            continue
        if got:
            return LastGood(got, now)
    return LastGood({}, now)
