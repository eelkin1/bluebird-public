"""One scan turned into what the alerts and the app need: a `Look` (bb.minute.alerts) and the two-hour strip."""

from __future__ import annotations

import datetime as dt
from collections import Counter

import numpy as np

from bb.minute import motion as M
from bb.minute import nowcast as N
from bb.minute import radar as R
from bb.minute.alerts import Look

STEPS = 71          # 2 hours, and the scans a start or stop there is judged on


def curve(p: float, ab: list[float]) -> float:
    q = min(0.995, max(0.005, p))
    return 1 / (1 + np.exp(-(ab[0] + ab[1] * np.log(q / (1 - q)))))


def kinds(flag: np.ndarray, field: np.ndarray, km: tuple[float, float], near: float = 40.0) -> str:
    """Snow or rain, by most of the wet pixels within `near` km."""
    H, W = flag.shape
    y, x = (np.arange(H) - (H - 1) / 2)[:, None] * km[0], (np.arange(W) - (W - 1) / 2)[None, :] * km[1]
    on = (np.hypot(y, x) <= near) & (np.nan_to_num(field, nan=N.DRY_DB) > 0)
    if not on.any():
        on = np.nan_to_num(field, nan=N.DRY_DB) > 0
    return "snow" if on.any() and (flag[on] == R.SNOW).mean() > 0.5 else "rain"


def refine(kind: str, at: dt.datetime, hrrr: list[dict] | None) -> str:
    """The radar's flag only tells snow from rain. Sleet and freezing rain are the model's word, at its nearest step."""
    if not hrrr:
        return kind
    s = min(hrrr, key=lambda h: abs((h["at"] - at).total_seconds()))
    if abs((s["at"] - at).total_seconds()) > 15 * 60 or s["kind"] not in ("sleet", "freezing rain"):
        return kind
    return s["kind"]


def phase(k: Look, back: list[float]) -> str:
    """dry, wet, or in between: `starting` (wet now, nothing before the last 5 scans), `stopping` (dry now after
    a wet stretch), `on and off`. In between there are no odds, and the strip must say so rather than read them as zero."""
    if k.dry or k.wet:
        return "dry" if k.dry else "wet"
    old, last = [v > 0 for v in back[:-5]], [v > 0 for v in back[-5:]]
    if last[-1]:
        return "starting" if not any(old) else "on and off"
    return "stopping" if sum(old + last) >= 4 else "on and off"


def look(scans: list[dict], box: R.Box, c: dict, fit: dict, hrrr: list[dict] | None = None, members: int | None = None,
         extra: dict | None = None) -> tuple[Look, dict]:
    """scans: [{"t": time, "z": dBZ crop, "f": flag crop}], oldest first, the newest is now. `extra` fills the
    lightning and warning fields of the Look."""
    now, km = scans[-1]["t"], box.km
    ec = [R.echo(s["z"], s["f"]) for s in scans]
    H, W = ec[-1].shape
    cy, cx = (H - 1) // 2, (W - 1) // 2
    r = 6
    back = [N.near_max(N.margin(e[cy - r:cy + r + 1, cx - r:cx + r + 1], s["f"][cy - r:cy + r + 1, cx - r:cx + r + 1], c["wet"]),
                       km, c["wet"]["near_km"])[r, r] for e, s in zip(ec, scans)]
    recent = [(s["t"], v) for s, v in zip(scans, back) if (now - s["t"]).total_seconds() < 60 * c["start"]["dry_min"]]
    last5 = [v > 0 for _, v in recent[-5:]]
    extra = extra or {}
    if np.isnan(back[-1]):
        return Look(at=now, seen=False, **extra), {"at": now, "seen": False, "minutes": []}
    pics = [(0, M.picture(ec[-1]))]
    for lag in c["motion"]["lags_min"]:
        j = min(range(len(scans)), key=lambda i: abs((now - scans[i]["t"]).total_seconds() / 60 - lag))
        got = (now - scans[j]["t"]).total_seconds() / 60
        if abs(got - lag) <= 4 and got > pics[-1][0]:
            pics.append((got, M.picture(ec[j])))
    mo = M.estimate(pics, km, c["motion"])
    f = scans[-1]["f"]
    field = N.near_max(N.margin(ec[-1], f, c["wet"]), km, c["wet"]["near_km"])
    v = N.members(field, km, np.zeros((1, 2)), mo, STEPS, N.Spread(**fit["spread"]), members or c["members"],
                  np.random.default_rng(int(now.timestamp()) // 120))[0]
    wet = v > 0
    kind = kinds(f, field, km)
    line = c["wet"]["rate_mm_h"]["snow" if kind == "snow" else "rain"]
    k = Look(at=now, dry=not any(x > 0 for _, x in recent), wet=len(last5) >= 4 and sum(last5) >= 4 and back[-1] > 0, **extra)
    share = np.nanmean(np.where(np.isnan(v), np.nan, wet), axis=0) if len(v) else np.zeros(STEPS)
    if k.dry:
        s = N.first_start(wet[:, 1:], c["start"]) + 1
        k.p_start, k.start = _odds(s, "S", fit)
        k.radar_kind = kind
        k.kind = refine(kind, now + dt.timedelta(minutes=k.start[1]) if k.start else now, hrrr)
        if k.start:
            on = [i for i in range(len(s)) if 0 < s[i] <= 60]
            run = np.array([[np.nanmax(np.append(v[i, s[i] + a:min(STEPS, s[i] + a + 5)], N.DRY_DB)) for a in range(0, 30, 5)] for i in on])
            mm = line * 10 ** (np.median(run, 0) / 10)
            k.rates, k.peak_min = (float(mm[0]), float(mm.max())), k.start[1] + 10.0 * int(mm.argmax())
    elif k.wet:
        here = Counter("snow" if s["f"][cy, cx] == R.SNOW else "rain" for s in scans[-5:] if s["f"][cy, cx] > 0)
        k.radar_kind = here.most_common(1)[0][0] if here else kind
        k.kind = refine(k.radar_kind, now, hrrr)
        e = N.first_stop(wet[:, 1:], c["stop"]) + 1
        k.p_stop, k.stop = _odds(e, "E", fit)
        after = [N.first_start(wet[i, e[i]:][None], c["start"])[0] * 2.0 for i in range(len(e)) if e[i] > 0]
        if after:
            left = [2.0 * (60 - x) for x in e if x > 0]
            k.dry_after_min = float(np.quantile([a if a >= 0 else b for a, b in zip(after, left)], 0.2, method="lower"))
    strip = [{"min": 2 * i, "p": round(float(share[i] if i == 0 else curve(float(share[i]), _band(fit["wet"], 2 * i))), 2),
              "mm_h": round(float(line * 10 ** (np.median(v[wet[:, i], i]) / 10)), 2) if wet[:, i].any() else 0.0}
             for i in range(0, 61) if np.isfinite(share[i])]
    speed = mo.at(np.zeros((1, 2)))[0]
    return k, {"at": now, "seen": True, "phase": phase(k, back), "kind": k.kind if k.dry or k.wet else kind, "minutes": strip, "motion_known": mo.known,
               "moving_km_h": [round(float(x), 1) for x in speed]}


def _band(wet: dict, minute: int) -> list[float]:
    """The strip's own curve for that lead: fit["wet"] is keyed "0-30", "30-60" and so on."""
    return next(ab for k, ab in wet.items() if minute <= int(k.split("-")[1]))


def _odds(idx: np.ndarray, what: str, fit: dict) -> tuple[dict[int, float], tuple[float, float, float] | None]:
    """Calibrated odds by horizon and the 10-50-90 minutes of the members that get there within 2 hours. idx 0 = never."""
    t = np.where(idx > 0, 2.0 * idx, np.inf)
    hs = [h for h in (30, 60, 120) if f"{what}{h}" in fit["curves"]]
    p, top = {}, 0.0
    for h in hs:
        top = max(top, curve(float((t <= h).mean()), fit["curves"][f"{what}{h}"]))
        p[h] = round(float(top), 3)
    in2 = t[t <= 120]
    lo, hi = fit.get("range", {}).get(what, (0.1, 0.9))
    q = tuple(float(x) for x in np.quantile(in2, [lo, .5, hi], method="nearest")) if len(in2) else None
    return p, q
