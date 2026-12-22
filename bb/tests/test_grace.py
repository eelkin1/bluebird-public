"""bb.grace: the grace paths and Number A (K-ville addendum 3.2-3.4; prereg 2.4 sections 4-7)."""

import pytest

from bb import grace

CFG = {
    "ice": {"scale": 1.0, "cap": 0.95},
    "snow": {"storm_warnings": ["WS", "IS", "BZ"], "storm_warning_floor": 0.6,
             "continuation_floor": 0.8, "continuation_high_k": 273.15},
    "other": {"unconfirmed_weight": 0.5},
    "number_b": {"c": 0.4},
}


def test_threshold_mixture():
    assert grace.mixture(0.8, 0.4, 0.9) == pytest.approx(0.76)
    assert grace.mixture(0.8, 0.4, 0.0) == pytest.approx(0.4)
    with pytest.raises(ValueError):
        grace.mixture(0.3, 0.5, 0.9)   # H31 (colder line) can't be likelier than H32


def test_p_cold_logistic():
    assert grace.p_cold(0.5, a=0.0, b=1.0) == pytest.approx(0.5)
    assert grace.p_cold(0.9, a=0.0, b=1.0) == pytest.approx(0.9)
    assert grace.p_cold(1.0, a=0.0, b=1.0) == pytest.approx(0.99)   # L clips to [0.01, 0.99]
    assert grace.p_cold(0.5, a=1.0, b=1.0) > 0.5


def test_p_ice_scales_and_caps():
    assert grace.p_ice(0.3, CFG) == pytest.approx(0.3)
    assert grace.p_ice(1.0, CFG) == pytest.approx(0.95)
    assert grace.p_ice(None, CFG) == 0.0


def test_p_snow_warning_floor_and_continuation():
    assert grace.p_snow(0.2, [], False, None, CFG) == pytest.approx(0.2)
    assert grace.p_snow(0.2, ["WS"], False, None, CFG) == pytest.approx(0.6)
    assert grace.p_snow(0.7, ["WS"], False, None, CFG) == pytest.approx(0.7)
    assert grace.p_snow(0.2, ["WW"], False, None, CFG) == pytest.approx(0.2)   # advisory: no floor
    # continuation holds while the forecast high stays at or below freezing
    assert grace.p_snow(0.0, [], True, 272.0, CFG) == pytest.approx(0.8)
    assert grace.p_snow(0.0, [], True, 275.0, CFG) == pytest.approx(0.0)
    assert grace.p_snow(0.0, [], True, None, CFG) == pytest.approx(0.8)   # unknown high: hold


def test_p_other_reduced_weight():
    assert grace.p_other(0.2, 0.0, CFG) == pytest.approx(0.1)
    assert grace.p_other(0.2, 0.5, CFG) == pytest.approx(0.5 * (1 - 0.8 * 0.5))
    assert grace.p_other(None, None, CFG) == 0.0


def test_number_a_combines_and_splits():
    out = grace.number_a({"cold": 0.5, "ice": 0.2, "snow": 0.0, "other": 0.0}, programmed=False)
    assert out["p_wx"] == pytest.approx(1 - 0.5 * 0.8)
    assert out["number_a"] == pytest.approx(out["p_wx"])
    assert out["dominant"] == "cold"
    prog = grace.number_a({"cold": 0.1, "ice": 0.0, "snow": 0.0, "other": 0.0}, programmed=True)
    assert prog["number_a"] == 1.0 and prog["p_prog"] == 1.0
    assert prog["dominant"] == "programmed"
    ice = grace.number_a({"cold": 0.2, "ice": 0.6, "snow": 0.0, "other": 0.0}, programmed=False)
    assert ice["dominant"] == "ice"
    with pytest.raises(ValueError):
        grace.number_a({"cold": 1.2, "ice": 0, "snow": 0, "other": 0}, programmed=False)


def test_number_b():
    assert grace.number_b(q_s=0.2, q_06=0.7, cfg=CFG) == pytest.approx(0.2)
    assert grace.number_b(q_s=0.7, q_06=0.6, cfg=CFG) == 0.0   # never negative


def test_frequency_line():
    assert grace.frequency_line(0.2) == "about 1 in 5"
    assert grace.frequency_line(0.1) == "about 1 in 10"
    assert grace.frequency_line(0.01) == "less than 1 in 20"


def test_config_has_the_paths():
    from bb import config
    gp = config.load("kville")["grace_paths"]
    for k in ("ice", "snow", "other", "number_b"):
        assert k in gp
    assert gp["snow"]["continuation_floor"] == 0.8 and gp["number_b"]["c"] == 0.4


def test_f_announced_and_p_not_yet():
    cdf = [(0.0, 0.0), (6.0, 0.5), (12.0, 1.0)]
    assert grace.f_announced(3.0, cdf) == pytest.approx(0.25)
    assert grace.f_announced(-1, cdf) == 0.0 and grace.f_announced(20, cdf) == 1.0
    assert grace.p_not_yet(0.6, 0.0) == pytest.approx(0.6)
    assert grace.p_not_yet(0.6, 0.5) == pytest.approx(0.6 * 0.5 / 0.7)
    assert grace.p_not_yet(0.6, 1.0) == 0.0


def test_confidence_bands_and_caps():
    assert grace.confidence(5, 1, 0.8)["label"] == "high"
    assert grace.confidence(12, 1, 0.8)["label"] == "moderate"
    assert grace.confidence(20, 1, 0.5) == {"label": "low", "points": 20, "coin_flip": True, "may_move": True}
    assert grace.confidence(5, 5, 0.8)["label"] == "moderate"
    assert grace.movement_points(0.1, 1.0, 0.1, 0.0) == pytest.approx(10.0)
    assert grace.movement_points(0.03, 1.0, 0.04, 1.0) == pytest.approx(5.0)


def test_ranking_rounds_far_nights_and_ties():
    nights = [{"night": "d1", "lead": 1, "number_a": 0.62}, {"night": "d2", "lead": 2, "number_a": 0.62},
              {"night": "d5", "lead": 5, "number_a": 0.64}, {"night": "d3", "lead": 3, "number_a": 0.10}]
    r = grace.rank_nights(nights)
    assert [(n["night"], n["shown"], n["rank"]) for n in r] == [("d1", 62, 1), ("d2", 62, 1), ("d5", 60, 3), ("d3", 10, 4)]
