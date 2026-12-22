"""ECMWF ENS members at KRDU for the K-ville backtest (level 2.3 segment 5; JC-2).

Issuance rule: the newest 00/12Z run past ECMWF's availability time (config/models.yaml
ens.sources.ecmwf.availability_h) at 16:22 local; a missing chunk falls back to the previous run
(which was also available). Valid times: every 6 h inside 18:00-06:00 local. Kelvin throughout.
"""

from __future__ import annotations

import json
import threading
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import numpy as np

from bb import backtest, btens, config, ens, net


def _cfg() -> dict:
    return config.load("backtest")["ecmwf"]


def _get(url: str) -> bytes:
    return net.default().get(url, cache=False)


def blosc_decode(data: bytes) -> bytes:
    import numcodecs  # lazy: only the WB2 path needs it

    return numcodecs.Blosc().decode(data)


def epoch(cfg: dict | None = None) -> datetime:
    return datetime.strptime((cfg or _cfg())["wb2_epoch"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def time_index(init: datetime, cfg: dict | None = None) -> int:
    cfg = cfg or _cfg()
    h = (init - epoch(cfg)).total_seconds() / 3600
    if h < 0 or h % cfg["wb2_init_every_h"]:
        raise ValueError(f"{init} is not a WB2 init time")
    return int(h // cfg["wb2_init_every_h"])


def lead_index(lead_h: int, cfg: dict | None = None) -> int:
    step = (cfg or _cfg())["wb2_lead_step_h"]
    if lead_h % step:
        raise ValueError(f"lead {lead_h} h is not on the {step} h step")
    return lead_h // step


def grid_index(lat: float, lon: float, lats: np.ndarray, lons: np.ndarray) -> tuple[int, int]:
    """Nearest grid indices; longitudes compared on 0-360."""
    lon360 = lon % 360.0
    i = int(np.argmin(np.abs(lats - lat)))
    d = np.abs(((lons - lon360) + 180.0) % 360.0 - 180.0)
    return i, int(np.argmin(d))


def chunk_url(ti: int, li: int, cfg: dict | None = None) -> str:
    cfg = cfg or _cfg()
    return f"{cfg['wb2_url']}/{cfg['wb2_var']}/{ti}.0.{li}.0.0"


def coords(getter=_get, decode=blosc_decode, cfg: dict | None = None) -> tuple[np.ndarray, np.ndarray]:
    cfg = cfg or _cfg()
    out = []
    for name in ("latitude", "longitude"):
        meta = json.loads(getter(f"{cfg['wb2_url']}/{name}/.zarray"))
        raw = getter(f"{cfg['wb2_url']}/{name}/0")
        out.append(np.frombuffer(decode(raw) if meta.get("compressor") else raw, dtype=meta["dtype"]).astype(float))
    return out[0], out[1]


def valid_times(night: date, init: datetime, cfg: dict | None = None) -> list[datetime]:
    """6-hourly valid times inside the night window that the run forecasts (after init)."""
    every = (cfg or _cfg())["valid_every_h"]
    start, end = btens.window(night)
    t = start.replace(minute=0) + timedelta(hours=(-start.hour) % every)
    out = []
    while t <= end:
        if t > init:
            out.append(t)
        t += timedelta(hours=every)
    return out


def wb2_members(night: date, init0: datetime, ij: tuple[int, int], getter=_get, decode=blosc_decode,
                cfg: dict | None = None) -> tuple[datetime | None, dict[str, dict[str, float]]]:
    """{member: {valid_utc: K}} from the newest run with every needed chunk present."""
    cfg = cfg or _cfg()
    for k in range(int(cfg["fallback_runs"]) + 1):
        init = init0 - timedelta(hours=cfg["wb2_init_every_h"] * k)
        vts = valid_times(night, init, cfg)
        try:
            fields = {}
            for t in vts:
                lead = int((t - init).total_seconds() // 3600)
                raw = getter(chunk_url(time_index(init, cfg), lead_index(lead, cfg), cfg))
                arr = np.frombuffer(decode(raw), dtype="<f4").reshape(50, -1)
                nlon = 1440
                fields[ens.utc_text(t)] = arr[:, ij[0] * nlon + ij[1]]
        except OSError:
            continue
        if not vts or any(np.isnan(v).all() for v in fields.values()):
            continue
        mem = {}
        for t, vals in fields.items():
            for n, v in enumerate(vals, start=1):
                if not np.isnan(v):
                    mem.setdefault(f"pf{n:02d}", {})[t] = round(float(v), 2)
        return init, mem
    return None, {}


# Why AWS pulls failed in this process ("HTTPError 503", "OverBudget", ...), so a run whose every
# night is a gap says why instead of nothing (level 2.3 check run r20261130T230219Z).
AWS_ERRORS: Counter = Counter()
MIRRORS: Counter = Counter()   # first mirror tried per successful pull (Google in the build container)
_ERR_LOCK = threading.Lock()


def _why(e: Exception) -> str:
    code = getattr(e, "code", None)
    return f"{type(e).__name__} {code}" if code else type(e).__name__


def aws_members(night: date, init0: datetime, place: dict, pull=ens.pull_grib,
                cfg: dict | None = None) -> tuple[datetime | None, dict[str, dict[str, float]]]:
    """Same content from the AWS mirror: instants at 6-hourly valid times only."""
    cfg = cfg or _cfg()
    start, end = btens.window(night)
    for k in range(int(cfg["fallback_runs"]) + 1):
        init = init0 - timedelta(hours=cfg["wb2_init_every_h"] * k)
        keep = {ens.utc_text(t) for t in valid_times(night, init, cfg)}
        try:
            raw = pull("ecmwf", init, start, end, place, only_valid=keep)
        except (OSError, LookupError, KeyError, ens.OverBudget) as e:
            with _ERR_LOCK:
                AWS_ERRORS[_why(e)] += 1
            continue
        with _ERR_LOCK:
            MIRRORS[raw.get("mirror", "?")] += 1
        # perturbed members only (pf01-pf50), as in WB2 2021-24 and the prereg's "50 members"
        mem = {m: {t: v for t, v in s.items() if t in keep} for m, s in raw["inst"].items() if m.startswith("pf")}
        mem = {m: s for m, s in mem.items() if s}
        if mem:
            return init, mem
    return None, {}


def night_rows(night: date, ij: tuple[int, int] | None = None, getter=_get, decode=blosc_decode,
               pull=ens.pull_grib, cfg: dict | None = None, aws: bool = False) -> list[dict]:
    """Rows in the btens raw format (source "ecmwf", kind "inst") for the 16:22 issuance."""
    cfg = cfg or _cfg()
    bcfg = config.load("backtest")["ens"]
    iss = bcfg["issuances"][0]
    init0 = btens.cycle_at("ecmwf", night, iss)
    winter = backtest.winter_of(night)
    if winter in cfg["wb2_winters"] and not aws:
        init, mem = wb2_members(night, init0, ij, getter, decode, cfg)
    elif winter in cfg["aws_winters"] or aws:
        init, mem = aws_members(night, init0, config.place(bcfg["point"]), pull, cfg)
    else:
        raise ValueError(f"no ECMWF source configured for winter {winter}")
    base = {"night": night.isoformat(), "issuance": iss, "source": "ecmwf"}
    if init is None:
        return [base | {"cycle": init0.strftime("%Y%m%dT%HZ") if init0 else "", "member": "", "kind": "gap",
                        "valid_utc": "", "value": ""}]
    return [base | {"cycle": init.strftime("%Y%m%dT%HZ"), "member": m, "kind": "inst", "valid_utc": t, "value": v}
            for m, s in sorted(mem.items()) for t, v in sorted(s.items())]


def xcheck(aws_rows: list[dict], wb2_rows: list[dict]) -> dict:
    """WB2 (2021-24 source) against the AWS mirror on the same nights, cycles, members and
    valid times: how far apart the member values are, and the effect on the frac feature."""
    import numpy as np
    key = lambda r: (r["night"], r["cycle"], r["member"], r["valid_utc"])
    a = {key(r): float(r["value"]) for r in aws_rows if r["kind"] == "inst"}
    b = {key(r): float(r["value"]) for r in wb2_rows if r["kind"] == "inst"}
    both = sorted(set(a) & set(b))
    d = np.array([a[k] - b[k] for k in both])
    fa = {f["night"]: f for f in btens.features(aws_rows)}
    fb = {f["night"]: f for f in btens.features(wb2_rows)}
    nights = sorted(set(fa) & set(fb))
    df = [fa[n]["ecmwf_frac_s"] - fb[n]["ecmwf_frac_s"] for n in nights
          if fa[n].get("ecmwf_frac_s") is not None and fb[n].get("ecmwf_frac_s") is not None]
    return {"values_matched": len(both), "aws_only": len(set(a) - set(b)), "wb2_only": len(set(b) - set(a)),
            "mean_diff_k": round(float(d.mean()), 3) if len(d) else None,
            "mean_abs_diff_k": round(float(np.abs(d).mean()), 3) if len(d) else None,
            "max_abs_diff_k": round(float(np.abs(d).max()), 3) if len(d) else None,
            "nights": len(nights), "frac_s_mean_abs_diff": round(float(np.mean(np.abs(df))), 4) if df else None}
