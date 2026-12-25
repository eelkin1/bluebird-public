"""    entries, gaps = snowfamilies.event_entries(ev, now)    # {"ecmwf": {...}, "geps": {...}}
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from bb import cards, config, snowlive, valleysnow

UTC = timezone.utc
OM_SNOW_10TO1 = 10.0 / 7.0          # Open-Meteo snowfall cm (7:1) -> 10:1 depth
FAMILIES = {
    "ecmwf": {"model": "ecmwf_ifs025", "label": "ECMWF ensemble",
              "meta": "https://ensemble-api.open-meteo.com/data/ecmwf_ifs025/static/meta.json",
              "native": [[3, 144], [6, 360]]},
    "geps": {"model": "gem_global_ensemble", "label": "Canadian ensemble (GEPS)",
             "meta": "https://ensemble-api.open-meteo.com/data/cmc_gem_geps/static/meta.json",
             "native": [[3, 192], [6, 384]]},
}
GEFS_OM = {"model": "ncep_gefs025", "label": "American ensemble (GEFS, Open-Meteo copy)",
           "meta": "https://ensemble-api.open-meteo.com/data/ncep_gefs025/static/meta.json",
           "native": [[3, 240]]}
QUICK_FAMILIES = {"gefs": GEFS_OM} | FAMILIES
BESIDE = {"google": {"model": "google_weathernext2_ensemble", "label": "WeatherNext 2 (Google)",
                     "meta": "https://ensemble-api.open-meteo.com/data/google_weathernext2_ensemble/static/meta.json",
                     "native": [[6, 360]], "slack_h": 3.0, "snow": "split"}}
BESIDE_TRY = {"timeout_s": 12, "retries": 0, "throttle_after_429": 1}
URL = "https://ensemble-api.open-meteo.com/v1/ensemble"
GUST_FAMILIES = {"gefs": GEFS_OM, **FAMILIES}
SLACK_H = 1.5
UNREADABLE = "Open-Meteo run metadata unreadable"
OLD_GUSTS = "Open-Meteo's copy of these hours is from an older run"


def _get(url: str) -> bytes:
    from bb import omline
    return omline.get(url)


_BESIDE_NET = None


def beside_get(limit_s: float | None = None):
    """The getter for WeatherNext, on a line of its own"""
    global _BESIDE_NET
    if _BESIDE_NET is None:
        from bb import net
        cfg = config.load("http")
        _BESIDE_NET = net.Session(use_cache=False, cfg=cfg | {"defaults": cfg["defaults"] | BESIDE_TRY})
    end = None if limit_s is None else time.monotonic() + limit_s

    def get(url: str, rng: str | None = None) -> bytes:
        from bb import omline

        def left() -> float:
            s = BESIDE_TRY["timeout_s"] if end is None else min(BESIDE_TRY["timeout_s"], end - time.monotonic())
            if s <= 0:
                raise OSError("no time left for WeatherNext")
            return s
        return omline.through(lambda: _BESIDE_NET.get(url, rng, timeout=left()), url, second=lambda u, _: omline.ask(u, left()))
    return get


def _meta(url: str, get) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(json.loads(get(url).decode())["last_run_initialisation_time"]), UTC)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def block_ends(init: datetime, start: datetime, end: datetime, native: list,
               slack_h: float = SLACK_H) -> list[tuple[datetime, int]] | None:
    """(end, step_h) of the whole native blocks (end - step, end] inside the window (slack at each end), the step
    changing where the model's does (e.g. 3-hourly to 144 h, then 6-hourly); None past the reach."""
    reach_h = native[-1][1]
    if (end - init).total_seconds() / 3600 - slack_h > reach_h:
        return None
    lo, hi = start - timedelta(hours=slack_h), end + timedelta(hours=slack_h)
    out, lead = [], 0
    for step, to_h in native:
        while lead + step <= to_h:
            lead += step
            t = init + timedelta(hours=lead)
            if t - timedelta(hours=step) >= lo and t <= hi:
                out.append((t, int(step)))
    return out


def window_ends(init: datetime, start: datetime, end: datetime, native: list,
                slack_h: float = SLACK_H) -> list[tuple[datetime, int]] | None:
    """block_ends, plus the blocks of a window that began before the run did (JC-S3-26). A run counts forward from its
    own start, so for a trip under way the snow already down would drop out and the chance would fall to 0%. Those
    earlier hours come from the same members' previous runs (Open-Meteo `past_days`: each run's first hours), in the
    model's own first step. They are the models' short-range estimate of what fell, not a measurement."""
    ahead = block_ends(init, start, end, native, slack_h)
    if ahead is None:
        return None
    step = timedelta(hours=native[0][0])
    lo, hi = start - timedelta(hours=slack_h), end + timedelta(hours=slack_h)
    past, t = [], init
    while t - step >= lo:
        if t <= hi:
            past.append((t, int(native[0][0])))
        t -= step
    return past[::-1] + ahead


def _past_days(first: datetime, now: datetime) -> int:
    """Whole UTC days Open-Meteo must reach back to cover a window's first block (at least 1)."""
    return max(1, (now.date() - first.date()).days)


def begun_gefs_entry(ev, now: datetime, get=None) -> tuple[dict | None, list[str]] | None:
    """The American vote for a window that has already begun: Open-Meteo's GEFS copy, which carries the hours before
    the run (NOAA's member files, bb.snowens, start at the run). None when the window has not begun, or for gusts.
    With the town snow formula on, every snow window: the formula needs the copy's temperatures (NOAA's files stay the backup)."""
    if ev.kind not in ("snow_total", "precip_total") or (ev.start >= now and not (ev.kind == "snow_total" and snowlive.on("gefs", ev.lat, ev.lon))):
        return None
    got, gaps = event_entries(ev, now, get, families={"gefs": GEFS_OM})
    return got.get("gefs"), gaps


def member_totals(hourly: dict, ends: list[tuple[datetime, int]], key: str) -> dict[str, float]:
    times = {datetime.fromisoformat(t).replace(tzinfo=UTC): i for i, t in enumerate(hourly.get("time", []))}
    members = sorted({k[len(key):] for k in hourly if k.startswith(key)})
    out = {}
    for m in members:
        vals = hourly.get(f"{key}{m}") or []
        tot, ok = 0.0, True
        for e, step_h in ends:
            for h in range(step_h):
                i = times.get(e - timedelta(hours=h))
                v = vals[i] if i is not None and i < len(vals) else None
                if v is None:
                    ok = False
                    break
                tot += max(float(v), 0.0)
            if not ok:
                break
        if ok:
            out[m or "_control"] = tot
    return out


ANY_SNOW_CM = 0.1          # Open-Meteo snowfall in one native block that counts as "snow falling" (bb.dots)


def member_timing(hourly: dict, ends: list[tuple[datetime, int]], key: str = "snowfall") -> dict:
    """Step 3 C2 (study A1, times as a band)"""
    times = {datetime.fromisoformat(t).replace(tzinfo=UTC): i for i, t in enumerate(hourly.get("time", []))}
    members = sorted({k[len(key):] for k in hourly if k.startswith(key)})
    blocks = [[cards.utc_text(e - timedelta(hours=st)), cards.utc_text(e)] for e, st in ends]
    falling: dict[str, list[int]] = {}
    mm: dict[str, list[float]] = {}
    for m in members:
        vals = hourly.get(f"{key}{m}") or []
        got, amt, ok = [], [], True
        for j, (e, st) in enumerate(ends):
            tot = 0.0
            for h in range(st):
                i = times.get(e - timedelta(hours=h))
                v = vals[i] if i is not None and i < len(vals) else None
                if v is None:
                    ok = False
                    break
                tot += max(float(v), 0.0)
            if not ok:
                break
            if tot >= ANY_SNOW_CM:
                got.append(j)
                amt.append(round(tot * OM_SNOW_10TO1 * 10.0, 1))
        if ok:
            falling[m or "_control"], mm[m or "_control"] = got, amt
    return {"blocks": blocks, "falling": falling, "mm": mm, "n": len(falling)}


SPLIT_T_C = 0.5            # the temperature split: snow where the block-end 2 m temperature is at or below this (JC-S3-18)


def member_split_totals(hourly: dict, ends: list[tuple[datetime, int]]) -> dict[str, float]:
    """The other way to make snow from the same run (reports/snowfield.md's `temp` route, logged beside the live one):
    each member's window total, in metres at 10:1, of the precipitation in the model's own blocks whose end is at or
    below SPLIT_T_C. A member missing any block's water or end temperature is left out."""
    times = {datetime.fromisoformat(t).replace(tzinfo=UTC): i for i, t in enumerate(hourly.get("time", []))}
    temps = {k[len("temperature_2m"):] or "_control": v for k, v in hourly.items() if k.startswith("temperature_2m")}
    out: dict[str, float] = {}
    for j, (e, st) in enumerate(ends):
        water = member_totals(hourly, [(e, st)], "precipitation")
        i = times.get(e)
        got = {}
        for m, mm in water.items():
            t = temps.get(m) or []
            if i is not None and i < len(t) and t[i] is not None:
                got[m] = mm / 1000.0 * 10.0 if float(t[i]) <= SPLIT_T_C else 0.0
        out = got if j == 0 else {m: out[m] + got[m] for m in out if m in got}
    return out


def member_max(hourly: dict, ends: list[tuple[datetime, int]], key: str) -> dict[str, float]:
    """Each member's largest value at the native step ends inside the window (gusts: the model's own step maximum;
    in-between hours Open-Meteo fills are never read)."""
    times = {datetime.fromisoformat(t).replace(tzinfo=UTC): i for i, t in enumerate(hourly.get("time", []))}
    members = sorted({k[len(key):] for k in hourly if k.startswith(key)})
    out = {}
    for m in members:
        vals = hourly.get(f"{key}{m}") or []
        got = [vals[times[e]] for e, _ in ends if e in times and times[e] < len(vals) and vals[times[e]] is not None]
        if len(got) == len(ends):
            out[m or "_control"] = max(float(v) for v in got)
    return out


def _old_gusts(fam: str, init: datetime, ends: list) -> bool:
    """The window has European gust hours that Open-Meteo never refreshes"""
    if fam != "ecmwf":
        return False
    lo, hi = config.load("natens")["ecmwf"]["om_old_gust_h"]
    return any(lo <= (e - init).total_seconds() / 3600 <= hi for e, _ in ends)


def one(fam: str, ev, now: datetime, get=None, families: dict | None = None) -> tuple[dict | None, list[str]]:
    get = get or _get
    f = (families or (GUST_FAMILIES if ev.kind == "gust_max" else FAMILIES))[fam]
    liquid = ev.kind == "precip_total"
    gust = ev.kind == "gust_max"
    what = "gusts" if gust else "precipitation" if liquid else "snow"
    before = _meta(f["meta"], get)
    if before is None:
        return None, [f"{fam} {what}: {UNREADABLE}"]
    ends = window_ends(before, ev.start, ev.end, f["native"])
    if ends is None:
        return None, [f"{fam} {what}: the window ends past the run's {f['native'][-1][1]} h reach"]
    if not ends:
        return None, [f"{fam} {what}: no whole native block fits the window"]
    if gust and _old_gusts(fam, before, ends):
        return None, [f"{fam} gusts: {OLD_GUSTS}"]
    days = max(1, min(16, (ends[-1][0].date() - now.date()).days + 1))
    key = "wind_gusts_10m" if gust else "precipitation" if liquid else "snowfall"
    q = {"latitude": f"{ev.lat:.4f}", "longitude": f"{ev.lon:.4f}", "models": f["model"], "hourly": key,
         "timezone": "UTC", "past_days": _past_days(ends[0][0] - timedelta(hours=ends[0][1]), now),
         "forecast_days": days}
    if gust:
        q["wind_speed_unit"] = "ms"
    body = json.loads(get(f"{URL}?{urlencode(q)}").decode())
    hourly, ways = (body.get("hourly") or {}), {}
    if key == "snowfall":
        hourly, ways = valleysnow.recut(fam, body, q, get, init=before)
    after = _meta(f["meta"], get)
    if after is None:                    # refused half way: nobody can say it is one run, so the same backup as a refusal
        return None, [f"{fam} {what}: {UNREADABLE}"]
    if after != before:
        return None, [f"{fam} {what}: Open-Meteo's run changed during the pull; next pull"]
    if gust:
        tot = member_max(hourly, ends, key)
    else:
        raw = member_totals(hourly, ends, key)
        tot = {m: (v / 1000.0 if liquid else v / 100.0 * OM_SNOW_10TO1) for m, v in raw.items()}
    if not tot:
        if gust and fam == "geps" and all(v is None for k, col in hourly.items() if k != "time" for v in col):
            return None, ["geps gusts: no Canadian vote, because the free copy of that model carries no gusts"]
        return None, [f"{fam} {what}: no complete member"]
    vals = sorted(tot.values())

    def qn(x: float) -> float:          # nearest rank, as bb.snowens
        return round(vals[min(len(vals) - 1, max(0, round(x * (len(vals) - 1))))], 5)
    hit = sum(1 for v in tot.values() if ev.hit(v))
    town = "town" in ways
    p = snowlive.event_chance(vals, ev) if town else hit / len(tot)
    if town:
        qn = lambda x: snowlive.amount(vals, x)       # noqa: E731 - the amounts that go with that chance
    return {"family": fam, "label": f["label"], "p": p, "n": len(tot), "members_hit": hit,
            "liquid": liquid, "init_utc": cards.utc_text(before),
            "used_start_utc": cards.utc_text(ends[0][0] - timedelta(hours=ends[0][1])),
            "used_end_utc": cards.utc_text(ends[-1][0]),
            "total_p10_m": qn(0.1), "total_p50_m": qn(0.5), "total_p90_m": qn(0.9),
            "max_member_m": round(vals[-1], 4),
            "product": f"{f['label']} members via Open-Meteo, whole native blocks ({ends[0][1]}-{ends[-1][1]} h)"
                       + (", peak gust at the model's own steps (untested)" if gust else
                          "" if liquid else ", snow by the town formula (how cold the air is, and the town's height)" if town
                          else ", snow at 10:1 (Open-Meteo snowfall x 10/7)")
                       + (f", none counted in hours at {valleysnow.cfg()['line_c']:g} C or warmer at the town's height" if ways and not town else "")}, []


def event_entries(ev, now: datetime | None = None, get=None, families: dict | None = None,
                  keep_going=None, own_get=None) -> tuple[dict, list[str]]:
    """{family: entry} for each family (default ECMWF and GEPS); `keep_going()` false stops early (a time budget)."""
    now = now or datetime.now(UTC)
    out, gaps = {}, []
    backup = keep_going is None and (families is None or families is FAMILIES)      # a full briefing has the minutes for it
    families = families or (GUST_FAMILIES if ev.kind == "gust_max" else FAMILIES)
    for fam in families:
        if keep_going is not None and not keep_going():
            gaps.append(f"{fam}: skipped, out of time")
            continue
        unread = False
        try:
            e, g = one(fam, ev, now, get, families)
            unread = e is None and any(UNREADABLE in x or OLD_GUSTS in x for x in g)
        except Exception as x:  # noqa: BLE001 - one family failing is a gap
            e, g, unread = None, [f"{fam}: {type(x).__name__}: {x}"[:140]], True
        if unread and backup:                # Open-Meteo refused or is down: the centre's own files (JC-AT-8)
            from bb import natens
            e, more = natens.entry(fam, ev, now, families[fam]["label"], own_get)
            g = [] if e else g + more
        gaps += g
        if e:
            out[fam] = e
    return out, gaps


def beside_entries(ev, now: datetime | None = None, get=None, limit_s: float | None = None) -> tuple[dict, list[str]]:
    """{"google": {label, p, n, members_hit, init_utc}}: WeatherNext's share of futures meeting a snow or precipitation
    event, named beside the three ensembles in a briefing and counted in nothing (JC-WN-1)."""
    if ev.kind not in ("snow_total", "precip_total"):
        return {}, []
    got, gaps = windows(ev.lat, ev.lon, [("ev", ev.start, ev.end)], {}, now, get or beside_get(limit_s), fams=BESIDE,
                        var="precipitation" if ev.kind == "precip_total" else "snowfall")
    out = {}
    for fam, e in (got.get("ev") or {}).items():
        hit = sum(1 for v in e["members"].values() if ev.hit(v))
        out[fam] = {"label": BESIDE[fam]["label"], "p": hit / e["n"], "n": e["n"], "members_hit": hit, "init_utc": e["init_utc"]}
    if not out and not gaps:
        gaps = ["WeatherNext: its run doesn't reach the whole window, or no 6-hour block fits it"]
    return out, gaps


def windows(lat: float, lon: float, wins: list[tuple[str, datetime, datetime]], thresholds: dict[str, float],
            now: datetime | None = None, get=None, fams: dict | None = None,
            timing_keys: tuple[str, ...] = (), var: str = "snowfall", split: bool = False,
            keep=None) -> tuple[dict, list[str]]:
    """"""
    from bb import enskeep
    get = get or _get
    now = now or datetime.now(UTC)
    out: dict = {}
    gaps: list[str] = []
    if not wins:
        return out, gaps
    last = max(w[2] for w in wins)

    def kept(fam: str, init: datetime | None) -> dict:
        got = {} if keep is None else {k: keep.find(enskeep.key(lat, lon, fam, a, b, var), init, k in timing_keys)
                                       for k, a, b in wins}
        return {k: e for k, e in got.items() if e}

    def refused(fam: str, why: str) -> None:
        old = kept(fam, None)
        for k, e in old.items():
            out.setdefault(k, {})[fam] = e
        runs = sorted({e["init_utc"][:13] + "Z" for e in old.values()})
        gaps.append((why + (f"; kept the {', '.join(runs)} run" if runs else ""))[:180])

    for fam, f in (fams if fams is not None else FAMILIES).items():
        try:
            before = _meta(f["meta"], get)
            if before is None:
                refused(fam, f"{fam} snow: Open-Meteo run metadata unreadable")
                continue
            by_win = {k: window_ends(before, a, b, f["native"], f.get("slack_h", SLACK_H)) for k, a, b in wins}
            reach = [k for k, e in by_win.items() if e]
            same = kept(fam, before)
            if reach and all(k in same for k in reach):          # this run is already in hand
                for k in reach:
                    out.setdefault(k, {})[fam] = same[k]
                continue
            days = max(1, min(16, (last.date() - now.date()).days + 2))
            both, own_split = split and fam in FAMILIES, f.get("snow") == "split" and var == "snowfall"
            q = {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "models": f["model"],
                 "hourly": "precipitation,temperature_2m" if own_split else f"{var},precipitation,temperature_2m" if both else var,
                 "timezone": "UTC", "forecast_days": days,
                 "past_days": _past_days(min([e[0][0] - timedelta(hours=e[0][1]) for e in by_win.values() if e],
                                             default=now), now)}
            body = json.loads(get(f"{URL}?{urlencode(q)}").decode())
            hourly, ways = (body.get("hourly") or {}), {}
            if var == "snowfall" and not own_split:
                hourly, ways = valleysnow.recut(fam, body, q, get, ways=split, init=before)
            after = _meta(f["meta"], get)
            if after != before:
                refused(fam, f"{fam} snow: {UNREADABLE}" if after is None else
                        f"{fam} snow: Open-Meteo's run changed during the pull; next pull")
                continue
        except Exception as x:  # noqa: BLE001 - one family failing is a gap
            refused(fam, f"{fam}: {type(x).__name__}: {x}"[:140])
            continue
        for key, start, end in wins:
            ends = by_win[key]
            if not ends:
                continue
            scale = 1 / 1000.0 if var == "precipitation" else OM_SNOW_10TO1 / 100.0
            mt = member_split_totals(hourly, ends) if own_split else {m: v * scale for m, v in member_totals(hourly, ends, var).items()}
            tot = list(mt.values())
            if tot:
                town = "town" in ways
                out.setdefault(key, {})[fam] = {hz: snowlive.chance(tot, thr) if town else sum(1 for v in tot if v >= thr - 1e-9) / len(tot)
                                                for hz, thr in thresholds.items()} | {"n": len(tot), "members": mt,
                                                                                    "init_utc": cards.utc_text(before)} | ({"town": True} if town else {})
                if both:
                    sp = list(member_split_totals(hourly, ends).values())
                    if sp:
                        out[key][fam]["split"] = {hz: sum(1 for v in sp if v >= thr - 1e-9) / len(sp)
                                                  for hz, thr in thresholds.items()}
                if split and ways:
                    each = {w: [v * scale for v in member_totals(h, ends, var).values()] for w, h in ways.items()}
                    out[key][fam]["ways"] = {w: {hz: sum(1 for v in vs if v >= thr - 1e-9) / len(vs) for hz, thr in thresholds.items()}
                                             for w, vs in each.items() if vs}
                if key in timing_keys:
                    out[key][fam]["timing"] = member_timing(hourly, ends, "snowfall")
                if keep is not None:
                    keep.add(enskeep.key(lat, lon, fam, start, end, var), out[key][fam])
    return out, gaps
