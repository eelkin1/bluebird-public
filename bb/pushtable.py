"""The one push table (ladder-lessons addendum B14; level 4.5 segment 1).

`config/alerts.yaml: push_table` lists every push kind, its family, its cap, its quiet hours and its
mode, and how it meets the one daily limit (`daily_limit`, step 4 Q2). Values that live elsewhere are named by path ("alerts:kville.daily_cap") and resolved here, so
the table never copies a number. Every kind but K-ville's own decides through `check`; K-ville keeps its
own modules and cap, its pushes count in the day's total, and the test walks the table against them so
the two can't drift.

    python -m bb.pushtable            # print the resolved table
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, settings

BUDGETS = ("in", "over", "out")
LIMIT_KEY = "push.daily_limit"
PERS = ("local_day", "night", "rolling_7d", "week", "request", "case_day")
QUIETS = ("standard", "shift_start", "none")
COUNTED = ("sending", "sent")


def resolve(value, root: Path | None = None):
    """A literal, or "<config file>:<dotted key>" looked up in that config file."""
    if not (isinstance(value, str) and ":" in value and " " not in value.split(":", 1)[0]):
        return value
    name, path = value.split(":", 1)
    cur = config.load(name)
    for k in path.split("."):
        if not isinstance(cur, dict) or k not in cur:
            raise KeyError(f"push table: {value} does not resolve")
        cur = cur[k]
    return cur


def table(cfg: dict | None = None) -> dict:
    """Every row with its references resolved: {kind: {family, cap_n, per, quiet, mode, ...}}."""
    cfg = cfg or config.load("alerts")
    out = {}
    for kind, row in cfg["push_table"].items():
        r = dict(row)
        cap = row.get("cap") or {"n": None, "per": "local_day"}       # no cap of its own: the daily limit is enough
        r["cap_n"] = None if cap["n"] is None else int(resolve(cap["n"]))
        r["per"] = cap["per"]
        r["mode"] = resolve(row.get("mode", "on"))
        if "on_from" in row:
            r["on_from"] = resolve(row["on_from"])
        if "line" in row:
            r["line"] = resolve(row["line"])
        override = settings.get(f"push.{kind}")
        if override in ("on", "shadow"):
            r["mode"] = override
            r["mode_source"] = "settings"
            if override == "shadow":
                r.pop("on_from", None)
        out[kind] = r
    return out


def _tz(cfg: dict) -> ZoneInfo:
    return ZoneInfo(cfg["tz"])


def _hm(text: str) -> tuple[int, int]:
    h, m = text.split(":")
    return int(h), int(m)


def kville_kind(kind: str) -> bool:
    return "kville" in kind or "ladder" in kind


def tz_of(kind: str, now: datetime, cfg: dict, root: Path | None = None) -> ZoneInfo:
    """Whose clock a kind lives on"""
    if kville_kind(kind):
        return _tz(cfg)
    from bb import whereabouts
    try:
        return ZoneInfo(whereabouts.tz(now, root=root))
    except Exception:  # noqa: BLE001 - an unreadable timeline never stops a push decision
        return _tz(cfg)


def quiet(kind: str, now: datetime, cfg: dict | None = None, shift_start: datetime | None = None,
          root: Path | None = None) -> bool:
    """True when `kind` may not push at `now` (UTC-aware)."""
    cfg = cfg or config.load("alerts")
    row = cfg["push_table"][kind]
    local = now.astimezone(tz_of(kind, now, cfg, root))
    s, e = _hm(cfg["quiet_hours"]["start"]), _hm(cfg["quiet_hours"]["end"])
    hm = (local.hour, local.minute)
    in_std = (s <= hm < e) if s <= e else (hm >= s or hm < e)
    if row["quiet"] == "standard":
        return in_std
    if row["quiet"] == "none":
        return False
    if row["quiet"] == "shift_start":
        if shift_start is None:
            raise ValueError(f"{kind}: quiet 'shift_start' needs the night's shift start")
        return now >= shift_start      # the ladder runs to S, even past midnight (level 4.1)
    raise ValueError(f"{kind}: unknown quiet {row['quiet']!r}")


def _when(rec: dict) -> datetime | None:
    t = rec.get("sent_utc") or rec.get("sending_utc")
    if not t:
        return None
    try:
        return datetime.fromisoformat(str(t).replace("Z", "+00:00"))
    except ValueError:
        return None


def in_window(rec: dict, per: str, now: datetime, cfg: dict, key: str | None = None, tz: ZoneInfo | None = None) -> bool:
    """Does a past push record fall in the cap window that `now` (and `key`: night, case, request) is in? `tz`: whose day."""
    tz = tz or _tz(cfg)
    when = _when(rec)
    if per == "rolling_7d":
        return when is not None and now - timedelta(days=7) < when <= now
    if per == "local_day":
        return when is not None and when.astimezone(tz).date() == now.astimezone(tz).date()
    if per == "week":   # local Monday-to-Sunday week
        if when is None:
            return False
        a, b = when.astimezone(tz).date(), now.astimezone(tz).date()
        if rec.get("week_of"):          # sent a day late: it is still that week's
            a = date.fromisoformat(rec["week_of"])
        return a.isocalendar()[:2] == b.isocalendar()[:2]
    if per == "night":
        return key is not None and rec.get("night") == key
    if per == "case_day":
        return key is not None and rec.get("case") == key and when is not None \
            and when.astimezone(tz).date() == now.astimezone(tz).date()
    if per == "request":
        return key is not None and rec.get("request", rec.get("case")) == key
    raise ValueError(f"unknown cap window {per!r}")


def used(kind: str, history: list[dict], now: datetime, cfg: dict | None = None, key: str | None = None,
         root: Path | None = None) -> int:
    """Pushes of the same family already sent (or sending) in this kind's cap window."""
    cfg = cfg or config.load("alerts")
    t = table(cfg)
    fam, per, tz = t[kind]["family"], t[kind]["per"], tz_of(kind, now, cfg, root)
    return sum(1 for h in history if h.get("status") in COUNTED
               and t.get(h.get("kind"), {}).get("family", h.get("family")) == fam
               and in_window(h, per, now, cfg, key, tz))


def limit(appstate: dict | None = None, cfg: dict | None = None, root: Path | None = None) -> int:
    """The day's limit"""
    cfg = cfg or config.load("alerts")
    dl = cfg["daily_limit"]
    picks = []
    tap = (appstate or {}).get("push_limit") or {}
    picks.append((str(tap.get("tapped_utc") or ""), tap.get("n")))
    said = settings.effective(root).get(LIMIT_KEY) or {}
    picks.append((str(said.get("since") or ""), said.get("value")))
    for at, n in sorted(picks, reverse=True, key=lambda x: x[0]):
        if at and str(n).isdigit() and int(n) in dl["options"]:
            return int(n)
    return int(dl["n"])


def spent(history: list[dict], now: datetime, cfg: dict | None = None, root: Path | None = None) -> int:
    """"""
    cfg = cfg or config.load("alerts")
    rows, tz = cfg["push_table"], tz_of("", now, cfg, root)
    today = now.astimezone(tz).date()
    return sum(1 for h in history if h.get("status") in COUNTED and (_when(h) is not None)
               and _when(h).astimezone(tz).date() == today
               and (rows.get(h.get("kind")) or {}).get("budget", "in") != "out")


def check(kind: str, history: list[dict], now: datetime, root: Path | None = None, cfg: dict | None = None,
          key: str | None = None, shift_start: datetime | None = None, appstate: dict | None = None,
          group: str | None = None, awaited: bool = False, warning: bool = False) -> tuple[bool, str]:
    """(may push, reason)."""
    cfg = cfg or config.load("alerts")
    root = root or config.ROOT
    if (root / "ops" / "PAUSE").exists():
        return False, "ops/PAUSE exists"
    if appstate and appstate.get("pushes_paused"):
        return False, f"pushes paused until {appstate.get('paused_until_utc')}"
    if not awaited and quiet(kind, now, cfg, shift_start, root):
        return False, "quiet hours"
    t = table(cfg)[kind]
    n = used(kind, history, now, cfg, key, root)
    if t["cap_n"] is not None and n >= t["cap_n"] and not warning:
        return False, f"{t['family']} cap reached ({n} of {t['cap_n']} per {t['per']})"
    of, day = limit(appstate, cfg, root), spent(history, now, cfg, root)
    if t["budget"] == "in" and not warning:
        if day >= of:
            return False, f"daily limit reached ({day} of {of} today)"
        res = cfg["daily_limit"].get("reserve") or {}
        if res and group not in res["for"] and day >= of - int(res["n"]):
            return False, f"kept for storms: {day} of {of} used today, the last {res['n']} waits for a dangerous one"
    return True, f"{day} of {of} used today"


def main(argv: list[str] | None = None) -> int:
    for kind, r in table().items():
        print(f"{kind:16} family={r['family']:14} cap={r['cap_n'] or '-'}/{r['per']:10} quiet={r['quiet']:11} "
              f"budget={r['budget']:5}mode={r['mode']}" + (f" (built in {r['built_in']})" if r.get("built_in") else ""))
    print(f"daily limit: {limit()} (options {', '.join(map(str, config.load('alerts')['daily_limit']['options']))})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
