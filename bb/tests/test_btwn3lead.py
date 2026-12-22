"""WN3 nights 2-7 entry test code (segment 9) on synthetic (night, lead) rows."""
import math
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

from bb import backtest, btfit, btwn3lead

UTC = timezone.utc
ET = ZoneInfo("America/New_York")


def _phi(z):
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


class World:
    def __init__(self, winters=(2024, 2025, 2026), n=30, seed=3):
        rng = np.random.default_rng(seed)
        self.mins, self.winter = {}, {}
        self.noise = {}
        for w in winters:
            for i in range(-6, n):
                d = date(w, 1, 8) + timedelta(days=i)
                self.mins[d] = 271 + rng.normal(0, 3)
                self.winter[d] = w
        self.nights = [d for d in self.mins if d >= date(self.winter[d], 1, 8)]
        self.rng = rng
        self.ens_noise = {(d, k): rng.normal(0, 1.5 + 0.5 * k) for d in self.nights for k in range(2, 8)}
        self.wn3_noise = {(d, k): rng.normal(0, 0.5) for d in self.nights for k in range(2, 8)}
        self.junk = {(d, k): rng.normal(0, 3) for d in self.nights for k in range(2, 8)}

    def table(self, lines):
        lines = lines or backtest.lines_k()
        rows = []
        for d in self.nights:
            m = self.mins[d]
            for k in range(2, 8):
                e = self.ens_noise[(d, k)]
                r = {"night": d.isoformat(), "lead": k, "winter": self.winter[d], "week": 1}
                for name, sd in (("core", 3.0), ("qmd", 3.0), ("gefs", 3.5)):
                    p = min(max(_phi((lines["h32"] - (m + e)) / sd), 0.01), 0.99)
                    r[f"x_{name}"] = btfit.L(p)
                for c in ("s", "by_2am"):
                    r[f"y_{c}"] = float(0.9 * (m < lines["h32"]) + 0.1 * (m < lines["h31"]))
                    r[f"krdu_min_{c}_k"] = m
                rows.append(r)
        return rows

    def grid(self, informative=True):
        out = {}
        issue_days = sorted({d - timedelta(days=k - 1) for d in self.nights for k in range(2, 8)})
        for i in issue_days:
            init = datetime(i.year, i.month, i.day, 12, tzinfo=UTC)
            p50 = []
            for h in range(1, 181):
                t = (init + timedelta(hours=h)).astimezone(ET)
                n = t.date() if t.hour >= 18 else t.date() - timedelta(days=1)
                k = (n - i).days + 1
                if (n, k) in self.wn3_noise and (t.hour >= 18 or t.hour < 7):
                    base = self.mins[n] + (self.wn3_noise[(n, k)] if informative else 0) if informative \
                        else 271 + self.junk[(n, k)]
                    p50.append(base + 0.2 * abs(t.hour - 3 if t.hour < 7 else t.hour - 27))
                else:
                    p50.append(285.0)
            out[i.isoformat()] = {"status": "ok", "init": init.strftime("%Y-%m-%dT%HZ"), "hours": [1, 180],
                                  "p10": [v - 2 for v in p50], "p50": p50, "p90": [v + 2 for v in p50]}
        return out


def test_grid_x_uses_issuance_day_run_and_needs_every_hour():
    w = World(winters=(2025,), n=3)
    g = w.grid()
    night = date(2025, 1, 10)
    rec = g[(night - timedelta(days=2)).isoformat()]       # lead 3: issued two days earlier
    x = btwn3lead.grid_x(rec, night, "s", backtest.lines_k(), 0.9)
    assert x is not None
    short = dict(rec, hours=[1, 40])                       # night 3 hours are past hour 40
    assert btwn3lead.grid_x(short, night, "s", backtest.lines_k(), 0.9) is None


def test_informative_wn3_enters_nights_2_7_and_junk_does_not():
    w = World()
    good = btwn3lead.evaluate(w.table, w.grid(True))
    r = good["rule"]
    assert r["runnable"] and r["c_enters"] and r["pairs"] == 3 * 30 * 6, r
    assert set(good["cells"]["s"]["per_lead"]) == {"2", "3", "4", "5", "6", "7"}
    bad = btwn3lead.evaluate(w.table, w.grid(False))
    assert not bad["rule"]["c_enters"], bad["rule"]


def test_one_winter_not_runnable():
    w = World(winters=(2024,))
    res = btwn3lead.evaluate(w.table, w.grid())
    assert not res["rule"]["runnable"] and not res["rule"]["c_enters"]
