"""Issuance-time inputs for the non-cold grace paths on the labelled nights (level 2.4 seg 4).

For each observable labelled night (`kville_nights_labels_v2.csv`) at the 16:22 issuance:

- the newest NBM 6-hourly core run usable then (the qmd cycle rule, `btnbm.cycles`), and its
  6-hour probability windows overlapping 18:00 local to S: FICEAC P(> 0.254 mm) (ice at least
  0.01 in.) and ASNOW P(> 0.0508 m) (snow over 2 in.), at the 27708 point. The path input is
  the largest window (a lower bound on the whole night; 6-hour windows are NBM's native step,
  nothing is summed or interpolated). Prereg 2.4 section 5, amendment 1.
- storm warnings (Winter Storm, Ice Storm, Blizzard) for Durham's zone from the IEM VTEC
  archive that had begun by the issuance and had not expired by 18:00 local.

Writes `data/backtest/ecall/grace_inputs.csv`. Nothing here is fitted.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone

from bb import archive, backtest, btecall, btnbm, config, grib, rtmahist, vtec

COLS = ["night", "issuance", "cycle", "s_local", "windows", "p_ice_001in", "p_snow_2in",
        "storm_warnings", "nws_products", "status"]
ICE = ("FICEAC", "prob >0.254")
SNOW = ("ASNOW", "prob >0.0508")


def _tz() -> str:
    return config.load("climo")["night"]["tz"]


def window_hours(cycle: datetime, start: datetime, end: datetime) -> list[int]:
    """Forecast hours f (multiples of 6) whose window (f-6, f] overlaps [start, end]."""
    out, f = [], 6
    while cycle + timedelta(hours=f - 6) < end:
        if cycle + timedelta(hours=f) > start:
            out.append(f)
        f += 6
    return out


def jobs_for(cycle: datetime, idx_texts: dict[int, str], mcfg: dict) -> list[tuple[str, int, str, grib.IdxEntry]]:
    out = []
    for f, text in idx_texts.items():
        want = f"{f - 6}-{f} hour acc fcst"
        for name, (var, prob) in (("ice", ICE), ("snow", SNOW)):
            hit = [e for e in grib.parse_idx(text)
                   if e.var == var and e.level == "surface" and e.forecast == want and e.extra.startswith(prob + ":")]
            if not hit:
                raise LookupError(f"{cycle:%Y%m%dT%HZ} f{f:03d}: no {var} {prob} for {want}")
            out.append((name, f, btnbm._url(mcfg, "core", cycle, f), hit[0]))
    return out


def warnings_for(evts: list[dict], issuance: datetime, start: datetime, storm: list[str],
                 end: datetime | None = None) -> list[str]:
    """Storm warnings issued (product time) by the issuance and in effect during the night's
    window [start, end]. Review JC-20-1: IEM's `issue_utc` is the event's start, not when the
    warning was issued; `product_utc` is the issue time (falls back to the start if missing)."""
    keep = set()
    for e in evts:
        if e["phenomena"] not in storm or e["significance"] != "W":
            continue
        known = e.get("product_utc") or e["issue_utc"]
        begins = e["issue_utc"] or known
        if known is None or known > issuance:
            continue
        if e["expire_utc"] is not None and e["expire_utc"] <= start:
            continue
        if end is not None and begins is not None and begins >= end:
            continue
        keep.add(e["phenomena"])
    return sorted(keep)


def nws_products(evts: list[dict], issuance: datetime, start: datetime, s: datetime,
                 cfg: dict | None = None) -> list[str]:
    """Winter watches, warnings and advisories issued (product time) by the issuance and in
    effect tonight (18:00 to S) or within horizon_h after S: ["WS.A:tomorrow", ...]."""
    c = (cfg or config.load("kville")["grace_paths"])["nws"]
    want = set(c["products"])
    horizon = s + timedelta(hours=c["horizon_h"])
    out = set()
    for e in evts:
        key = f"{e['phenomena']}.{e['significance']}"
        if key not in want:
            continue
        known = e.get("product_utc") or e["issue_utc"]
        begins = e["issue_utc"] or known
        ends = e["expire_utc"]
        if known is None or known > issuance:
            continue
        if begins < s and (ends is None or ends > start):
            out.add(f"{key}:tonight")
        elif begins < horizon and (ends is None or ends > s):
            out.add(f"{key}:tomorrow")
    return sorted(out)


def night_row(night: date, issuance: str = "16:22", *, idx_getter=grib.http_get,
              msg_getter=btnbm._nocache_get, decode=rtmahist.values_at, evts: list[dict] | None = None,
              mcfg: dict | None = None) -> dict:
    mcfg = mcfg or config.load("models")
    tz = _tz()
    pt = config.place("zip27708")
    storm = config.load("kville")["grace_paths"]["snow"]["storm_warnings"]
    s_local = backtest.shift_start(night)
    start = archive.night_window_utc(night, tz, 18, 6)[0]
    end = backtest.checkpoint_utc(night, s_local, tz)
    iss = archive.issuance_utc(night, issuance, tz)
    cycle = btnbm.cycles(night, issuance, mcfg)["qmd"]
    row = {"night": night.isoformat(), "issuance": issuance, "cycle": cycle.strftime("%Y%m%dT%HZ"),
           "s_local": s_local, "windows": "", "p_ice_001in": "", "p_snow_2in": "", "status": "ok",
           "storm_warnings": " ".join(warnings_for(evts or [], iss, start, storm, end)),
           "nws_products": " ".join(nws_products(evts or [], iss, start, end))}
    fh = window_hours(cycle, start, end)
    row["windows"] = " ".join(f"f{f - 6:03d}-f{f:03d}" for f in fh)
    try:
        texts = grib.fetch_text_many([btnbm._url(mcfg, "core", cycle, f) + ".idx" for f in fh], 4, idx_getter)
        jobs = jobs_for(cycle, dict(zip(fh, texts)), mcfg)
    except (OSError, LookupError) as e:
        row["status"] = f"gap: {str(e)[:120]}"
        return row
    msgs = grib.fetch_messages([(u, e) for *_, u, e in jobs], workers=4, getter=msg_getter)
    best = {"ice": 0.0, "snow": 0.0}
    for (name, *_), msg in zip(jobs, msgs):
        _, vals = decode(msg, [(pt["lat"], pt["lon"])])
        best[name] = max(best[name], float(vals[0][0]) / 100.0)   # NBM probabilities are percent
    row["p_ice_001in"], row["p_snow_2in"] = round(best["ice"], 4), round(best["snow"], 4)
    return row


def path() -> str:
    return str(config.ROOT / "data" / "backtest" / "ecall" / "grace_inputs.csv")


def to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def run(evt_getter=vtec.events, **kw) -> list[dict]:
    nights = [date.fromisoformat(r["night_ET"]) for r in btecall.observable(btecall.labels())]
    zone = config.load("models")["vtec"]["zone"]
    evts = []
    for season_first in sorted({n.year if n.month > 6 else n.year - 1 for n in nights}):
        evts += evt_getter(zone, date(season_first, 12, 1), date(season_first + 1, 3, 31))
    rows = [night_row(n, evts=evts, **kw) for n in nights]
    with open(path(), "w", encoding="utf-8") as f:
        f.write(to_csv(rows))
    return rows
