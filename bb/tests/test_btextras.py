"""bb.btextras: F(t), the tau fit (synthetic data)."""

import math
from datetime import date

import pytest

from bb import btextras


def test_hours_after_noon_and_table():
    assert btextras.hours_after_noon(date(2025, 1, 19), "2025-01-19 23:04") == pytest.approx(11 + 4 / 60)
    assert btextras.hours_after_noon(date(2025, 1, 19), "2025-01-18 20:00") < 0
    tab = btextras.f_table([-5.0, 3.0, 6.0, 11.0])
    d = dict(tab)
    assert d[0.0] == 0.25 and d[3.0] == 0.5 and d[6.0] == 0.75
    assert d[11.0] == d[18.0] == round(1 - 1 / 6, 4)


def test_tau_fit_recovers_decay():
    pairs = []
    for i in range(30):
        e = 2.0 if i % 2 else -1.5
        pts = [(float(h), 270.0, 270.0 + e * math.exp(-h / 3.0)) for h in range(1, 10)]
        pairs.append({"night": f"n{i}", "winter": 2021 + i % 3, "e_now": e, "pts": pts})
    out = btextras.fit_tau(pairs)
    assert "24" in out["rmse_by_tau_k"] and "no_decay" in out["rmse_by_tau_k"]
    assert out["tau_h"] == "3" and out["rmse_by_tau_k"]["3"] == 0.0
    assert out["rmse_uncorrected_k"] > 0.5
