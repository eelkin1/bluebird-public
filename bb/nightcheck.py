"""The 9:45 pm check (level 4.1 segment 5; Implementation Plan 4.1; JC-102).

Two pieces, both code-only:

1. **The reading that goes into the number.** The 21:34 night-1 model was backtested with x_obs,
   KRDU's lowest report from 18:00 to 21:34 local (config/backtest.yaml `fit.obs_until_local`).
   `obs_low` computes exactly that from live ASOS rows, for every refresh from 21:34 on (later
   refreshes keep the 21:34 window: a later window was never scored). This is the re-anchoring
   on live readings that the scored model carries.

2. **`bb initcheck --apply` (INIT_ERROR_PERSIST), as a shadow.** e_now = KRDU near 21:00 local
   minus the NBM mean at KRDU valid 21:00 from the 21:34 run; the corrected overnight curve is
   mean + e_now * exp(-h / tau), tau = the backtest's fitted 12 h (grace_extras.json `tau`), the
   shift capped at the mechanism's cap_k (1.5 F). It is recorded beside the refresh and shown, but
   NOT put into the number: the scored model already holds x_obs, and adding the shift on top was
   never scored (it would count the same reading twice).

`obs_low`, `e_now` and `corrected` are pure; `fetch_rows` is the network part.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from bb import config

TZ = "America/New_York"


def _utc(s: str) -> datetime:
    s = s.rstrip("Z")
    fmt = "%Y-%m-%dT%H:%M:%S" if s.count(":") == 2 else "%Y-%m-%dT%H:%M"
    return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)


def _local(night: date, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime.combine(night, time(h, m), tzinfo=ZoneInfo(TZ)).astimezone(timezone.utc)


def obs_window(night: date) -> tuple[datetime, datetime]:
    return _local(night, "18:00"), _local(night, config.load("backtest")["fit"]["obs_until_local"])


def obs_low(rows: list[dict], night: date) -> float | None:
    """KRDU's lowest 2 m temperature (K) reported from 18:00 to 21:34 local, as the backtest."""
    a, b = obs_window(night)
    vals = [r["t2m_k"] for r in rows if r.get("t2m_k") is not None and a <= _utc(r["valid_utc"]) <= b]
    return min(vals) if vals else None


def tau_h() -> float:
    d = json.loads((config.ROOT / config.load("backtest")["ecall"]["out_dir"] / "grace_extras.json").read_text())
    return float(d["tau"]["tau_h"])


def e_now(rows: list[dict], nbm_rows: list[dict], night: date, tol_min: int = 15) -> float | None:
    """KRDU near 21:00 local minus the 21:34 run's NBM mean at KRDU valid 21:00 (K), as btextras."""
    return e_now_at(rows, nbm_rows, night, tol_min)[0]


def e_now_at(rows: list[dict], nbm_rows: list[dict], night: date, tol_min: int = 15) -> tuple[float | None, str | None]:
    """e_now and the UTC time of the KRDU reading it used (shown on the ladder card)."""
    t0 = _local(night, "21:00")
    near = [(abs((_utc(r["valid_utc"]) - t0).total_seconds()), r["t2m_k"], r["valid_utc"]) for r in rows
            if r.get("t2m_k") is not None and abs((_utc(r["valid_utc"]) - t0).total_seconds()) <= tol_min * 60]
    k0 = t0.strftime("%Y-%m-%dT%H:%MZ")
    mean = [r["value"] for r in nbm_rows if r.get("field") == "tmp_mean" and r.get("point", "krdu") == "krdu"
            and r.get("issuance") == "21:34" and r.get("valid_utc") == k0]
    if not near or not mean:
        return None, None
    _, t_k, seen = min(near)
    return t_k - mean[0], seen


def corrected(nbm_rows: list[dict], night: date, e: float, tau: float | None = None,
              cap_k: float | None = None) -> dict:
    """INIT_ERROR_PERSIST: the 21:34 run's KRDU mean curve 22:00-06:00 shifted by
    e * exp(-h / tau), the shift capped at cap_k. Native hours only."""
    tau = tau if tau is not None else tau_h()
    cap = cap_k if cap_k is not None else float(config.load("mechanisms")["mechanisms"]["INIT_ERROR_PERSIST"]["cap_k"])
    e_c = max(-cap, min(cap, e))
    t0 = _local(night, "21:00")
    by_t = {r["valid_utc"]: r["value"] for r in nbm_rows if r.get("field") == "tmp_mean"
            and r.get("point", "krdu") == "krdu" and r.get("issuance") == "21:34"}
    curve = []
    for h in range(1, 10):
        k = (t0 + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%MZ")
        if k in by_t:
            curve.append({"valid_utc": k, "nbm_k": by_t[k], "corrected_k": round(by_t[k] + e_c * math.exp(-h / tau), 2)})
    lows = [c["corrected_k"] for c in curve]
    return {"e_now_k": round(e, 2), "applied_k": round(e_c, 2), "capped": e_c != e, "tau_h": tau,
            "curve": curve, "corrected_low_k": min(lows) if lows else None,
            "nbm_low_k": min(c["nbm_k"] for c in curve) if curve else None, "counted": False}


def fetch_rows(night: date, now: datetime, getter=None) -> list[dict]:   # pragma: no cover - network
    """KRDU ASOS reports 18:00 local to now, with the IEM retries `bb grace` uses."""
    from bb import gracerun, grib, obs
    waits = config.load("models")["vtec"].get("live_retry_waits_s", [])
    a = _local(night, "18:00")
    return gracerun.patient(lambda: obs.asos("krdu", a, now, getter or grib.http_get), waits)["rows"]
