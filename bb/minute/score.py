"""Every forecast scored against the radar two hours later. One JSON line per forecast, kept on the server and read
from there; the same start and stop rules as the backtest."""

from __future__ import annotations

import numpy as np

from bb.minute import nowcast as N


def settle(rows: list[dict], seen: dict[int, bool], now_s: int, c: dict) -> tuple[list[dict], list[dict]]:
    """rows: forecasts waiting {t, what: S|E, p: {30:..}, q: [lo, mid, hi]}; seen: {scan time (s): wet at the spot}.
    Returns (scored, still waiting). A forecast with more than 10% of its scans missing is closed as unverified."""
    done, wait = [], []
    for r in rows:
        if now_s < r["t"] + 120 * 70:
            wait.append(r)
            continue
        got = [seen.get(r["t"] + 120 * i) for i in range(1, 71)]
        if sum(g is None for g in got) > 7:
            done.append({**r, "y": None, "unverified": True})
            continue
        last, wet = True if r["what"] == "E" else False, []
        for g in got:
            last = last if g is None else g
            wet.append(last)
        w = np.array(wet)
        i = int(N.first_start(w, c["start"]) if r["what"] == "S" else N.first_stop(w, c["stop"]))
        done.append({**r, "y": 2 * (i + 1) if 0 <= i < 60 else None})
    return done, wait


def summary(done: list[dict]) -> dict:
    """Counts, Brier scores and how often the range held, for the scorecard."""
    out: dict = {"unverified": sum(1 for d in done if d.get("unverified"))}
    ok = [d for d in done if not d.get("unverified")]
    for what in ("S", "E"):
        rs = [d for d in ok if d["what"] == what]
        if not rs:
            continue
        s = {"n": len(rs)}
        for h in rs[0]["p"]:
            y = [d["y"] is not None and d["y"] <= int(h) for d in rs]
            s[f"brier{h}"] = round(float(np.mean([(d["p"][h] - v) ** 2 for d, v in zip(rs, y)])), 4)
            s[f"rate{h}"] = round(float(np.mean(y)), 3)
        rg = [d for d in rs if d["y"] is not None and d.get("q") and max(d["p"].values()) >= 0.5]
        s["range_n"], s["range_inside"] = len(rg), sum(d["q"][0] - 1 <= d["y"] <= d["q"][2] + 1 for d in rg)
        out[what] = s
    return out
