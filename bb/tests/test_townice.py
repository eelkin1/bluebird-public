"""bb.townice: freezing rain at a place (level D2). Offline; made-up fields."""
import numpy as np
import pytest

from bb import townice as ti


def test_a_day_runs_from_7_to_7_and_the_sensors_hour_counts_once():
    text = "\n".join(["AVL,2026-01-24 11:54,-FZRA,0.05", "AVL,2026-01-24 12:10,-SN,", "AVL,2026-01-25 02:25,-FZRA BR,0.01", "AVL,2026-01-25 02:54,-FZRAPL,0.02",
                      "AVL,2026-01-25 03:54,-RA,0.01", "AVL,2026-01-25 04:54,,T"])
    got = ti.summarize(text)
    assert got[("AVL", "2026-01-24")] == [1, 1, 0, 0, 0, 0.05]
    assert got[("AVL", "2026-01-25")] == [5, 1, 1, 1, 1, 0.03]


def _fields(ptype, t_c, td_c, n=9):
    enc = lambda c: np.full((n, 1, 1), round((c + 273.15 - 180) * 100), "u2")
    tp = (np.arange(n) * 100).reshape(n, 1, 1).astype("u2")             # 1 mm a step
    return {"ec_tp_1": tp, "ec_2t_1": enc(t_c), "ec_2d_1": enc(td_c), "ec_ptype_1": np.full((n, 1, 1), ptype, "u1")}


def test_rain_on_a_freezing_town_is_ice_even_where_the_model_says_rain():
    warm_model = _fields(1, 1.0, 1.0)                                  # plain rain, 1 C at the model's ground
    low, high = (ti.member_ice(warm_model, "ec", 1, np.array([200.0]), np.array([el]), 0) for el in (200.0, 600.0))
    assert low["own"][0, 0] == 0
    assert low[(0.0, 0.3)][0, 0] < 0.5 < 7 < high[(0.0, 0.3)][0, 0]     # 400 m up it is about -1 C
    snow = ti.member_ice(_fields(5, -4, -5), "ec", 1, np.array([200.0]), np.array([200.0]), 0)
    assert snow["own"][0, 0] == 0 and snow[(0.0, 0.3)][0, 0] == 0       # snow is never ice
    ice = ti.member_ice(_fields(3, -2, -2), "ec", 1, np.array([200.0]), np.array([200.0]), 0)
    assert ice["own"][0, 0] == pytest.approx(8)


def test_the_curve_makes_a_stated_chance_come_true():
    rng = np.random.default_rng(5)
    true = rng.beta(0.3, 3, 40000)
    lead = rng.choice([1, 3, 5], 40000)
    y = (rng.random(40000) < true).astype(float)
    raw = np.clip(true * 0.5, 0, 1)                                    # the members say half of what happens
    q = ti.curved(ti.curve(raw, lead, y), raw, lead)
    for lo, hi in ((.05, .15), (.3, .5)):
        m = (q >= lo) & (q < hi)
        assert q[m].mean() == pytest.approx(y[m].mean(), abs=0.03)


def test_the_base_rate_never_uses_its_own_winter():
    seen = {f"AAA 2025-01-{d:02d}": [24, 1, 0, 0, 0, 0.0] for d in range(1, 11)} | {f"AAA 2026-01-{d:02d}": [24, 0, 0, 0, 0, 0.0] for d in range(1, 11)}
    from datetime import date
    r = {"id": np.array(["AAA", "AAA"]), "run": np.array([date(2025, 1, 3).toordinal(), date(2026, 1, 3).toordinal()]), "month": np.array([1, 1])}
    got, _ = ti.base_rate(r, seen, {"AAA": (40.0, -80.0)}, {"AAA"})
    assert got.tolist() == [0.0, 1.0]


def test_a_frosted_sensor_with_no_freezing_rain_is_not_ice():
    assert ti.events([24, 0, 0, 0, 0, 0.4]) == (False, False)
    assert ti.events([24, 1, 0, 0, 0, 0.04]) == (True, False)
    assert ti.events([24, 1, 0, 0, 1, 0.12]) == (True, True)
