"""WN3 entry test code (segment 8) on synthetic nights: feature, common nights, LOWO, rule."""
import math
from datetime import date, datetime, timedelta, timezone

import numpy as np

from bb import backtest, btfit, btwn3

UTC = timezone.utc


def _phi(z):
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def _station_rec(night: date, mins: float, noise: float, missing_hour=None):
    init = datetime(night.year, night.month, night.day, 12, tzinfo=UTC)
    leads = [h for h in range(11, 25) if h != missing_hour]
    # coldest at lead 20 (03 local); p50 tracks the true min with `noise`
    p50 = [mins + noise + 0.3 * abs(h - 20) for h in leads]
    return {"night": night.isoformat(), "status": "ok", "init": init.strftime("%Y-%m-%dT%HZ"), "lead_h": leads,
            "p10": [v - 2 for v in p50], "p50": p50, "p90": [v + 2 for v in p50]}


class FakeRaw:
    """Nights in 3 winters; B's inputs are noisy, WN3 (if informative) is sharper."""

    def __init__(self, winters=(2024, 2025, 2026), n=40, seed=1):
        rng = np.random.default_rng(seed)
        self.nights = []
        for w in winters:
            for i in range(n):
                d = date(w, 1, 8) + timedelta(days=i)
                m = 271.0 + rng.normal(0, 3.0)
                self.nights.append({"night": d, "winter": w, "min": m, "ens_noise": rng.normal(0, 2.5),
                                    "wn3_noise": rng.normal(0, 0.4), "junk": rng.normal(0, 3.0)})

    def table(self, lines=None, w32=None, cfg=None):
        lines = lines or backtest.lines_k()
        w32 = 0.9 if w32 is None else w32
        rows = []
        for nr in self.nights:
            m, e = nr["min"], nr["ens_noise"]
            for iss in btfit.ISSUANCES:
                r = {"night": nr["night"].isoformat(), "winter": nr["winter"], "week": 1, "issuance": iss}
                for c in backtest.CPS:
                    y = w32 * (m < lines["h32"]) + (1 - w32) * (m < lines["h31"])
                    r[f"y_{c}"], r[f"y_rtma_{c}"], r[f"krdu_min_{c}_k"] = float(y), None, m
                    for name, sd in (("core", 3.0), ("gefs", 3.5), ("ecmwf", 3.0)):
                        p = min(max(_phi((lines["h32"] - (m + e)) / sd), 0.01), 0.99)
                        r[f"raw_{name}_{c}"], r[f"x_{name}_{c}"] = p, btfit.L(p)
                q = min(max(_phi((lines["h32"] - (m + e)) / 3.0), 0.01), 0.99)
                r["raw_qmd"], r["x_qmd"], r["x_obs"] = q, btfit.L(q), 0.0
                rows.append(r)
        return rows


def _station(raw, informative=True, drop_winter=None):
    return {nr["night"].isoformat(): (_station_rec(nr["night"], nr["min"], nr["wn3_noise"]) if informative
                                      else _station_rec(nr["night"], 271.0, nr["junk"]))   # unrelated to the truth
            for nr in raw.nights if nr["winter"] != drop_winter}


def test_wn3_x_hours_and_missing_hour():
    lines = backtest.lines_k()
    night = date(2025, 1, 13)                          # a Monday: S = 01:00
    rec = _station_rec(night, 270.0, 0.0)
    x = btwn3.wn3_x(rec, night, "s", lines, 0.9)
    assert x is not None and x > 0                     # 270 K is well below 32.5 F
    assert btwn3.wn3_x(_station_rec(night, 270.0, 0.0, missing_hour=15), night, "s", lines, 0.9) is None
    # a missing hour after S doesn't matter for S, but does for 06:00
    late = _station_rec(night, 270.0, 0.0, missing_hour=23)
    assert btwn3.wn3_x(late, night, "s", lines, 0.9) is not None
    assert btwn3.wn3_x(late, night, "by_6am", lines, 0.9) is None


def test_need_winters_rounds_up():
    assert [btwn3.need_winters(n) for n in (2, 3, 4, 6)] == [2, 2, 3, 4]


def test_informative_wn3_enters_and_noise_does_not():
    raw = FakeRaw()
    good = btwn3.evaluate(btwn3.WN3Raw(raw, _station(raw, informative=True)))
    r = good["rule"]
    assert r["runnable"] and r["nights"] == 120 and r["c_enters"], r
    assert r["brier_c"] < r["brier_b"] and r["tib_c"] < r["tib_b"] and r["c_wins"] >= 2
    bad = btwn3.evaluate(btwn3.WN3Raw(raw, _station(raw, informative=False)))
    assert not bad["rule"]["c_enters"], bad["rule"]


def test_one_winter_is_not_runnable():
    raw = FakeRaw(winters=(2024,))
    res = btwn3.evaluate(btwn3.WN3Raw(raw, _station(raw)))
    assert res["rule"] == {"runnable": False, "c_enters": False,
                           "why": "fewer than 2 covered winters: WN3 stays at zero weight this season"}


def test_common_nights_only_and_lowo_over_covered_winters():
    raw = FakeRaw()
    res = btwn3.evaluate(btwn3.WN3Raw(raw, _station(raw, drop_winter=2026)))
    cell = res["cells"]["16:22|s"]
    assert cell["winters"] == [2024, 2025] and cell["nights"] == 80
    assert res["rule"]["need_wins"] == 2


def test_btfit_run_never_includes_c():
    assert "C" in btfit.VARIANTS and btfit.columns(["wn3"], "s") == ["x_wn3_s"]
