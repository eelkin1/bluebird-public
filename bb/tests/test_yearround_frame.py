"""Level 4.4a segment 1: the year-round test frame matches ops/prereg/4.4a-yearround.md."""

from __future__ import annotations

from datetime import date

from bb import config, yrframe


def test_config_matches_prereg():
    c = config.load("yearround")
    assert c["stations"] == ["KBOS", "KRDU"] and c["kinds"] == ["temp_max", "temp_min"]
    assert c["years"] == [2024, 2025] and c["leads_days"] == [1, 2]
    assert c["issue_local"] == "15:00"
    assert c["lines"]["percentiles"] == [20, 80] and c["lines"]["climo_years"] == [1995, 2023]
    assert c["lines"]["window_days"] == 7
    assert c["bootstrap"] == {"resamples": 2000, "seed": 20261212, "block": "local_week", "range": 0.90}
    p = c["fit"]["priors"]
    assert p["b"] == {"mean": 1 / 3, "sd": 0.25} and p["b_sum_sd"] == 0.1
    assert p["a_season"]["sd"] == 1.0 and p["c"] == {"mean": 0.0, "sd": 1.0}
    assert p["d"] == {"mean": 1.0, "sd": 0.5} and p["e"] == {"mean": 0.0, "sd": 0.5}
    assert c["fit"]["sigma_floor_k"] == 0.5
    assert {k: c["sanity"][k] for k in ("max_abs_a_k", "b_sum")} == {"max_abs_a_k": 3.0, "b_sum": [0.8, 1.2]}
    assert c["sanity"]["effective_offset_max_k"] == 3.0 and c["sanity"]["b_sum_tight"] == [0.95, 1.05]
    assert c["crps_levels"] == [10, 25, 50, 75, 90]


def test_season():
    assert yrframe.season(date(2024, 12, 1)) == "DJF" and yrframe.season(date(2025, 2, 28)) == "DJF"
    assert yrframe.season(date(2025, 3, 1)) == "MAM" and yrframe.season(date(2025, 8, 31)) == "JJA"
    assert yrframe.season(date(2025, 11, 30)) == "SON"


def test_not_independent_window_is_krdu_winter_only():
    ni = yrframe.not_independent
    assert ni("KRDU", date(2024, 12, 1)) and ni("KRDU", date(2025, 3, 15)) and ni("KRDU", date(2024, 1, 2))
    assert not ni("KRDU", date(2025, 3, 16)) and not ni("KRDU", date(2025, 11, 30))
    assert not ni("KBOS", date(2025, 1, 15))


def test_days_full_and_thinned():
    full = yrframe.days()
    assert full[0] == date(2024, 1, 1) and full[-1] == date(2025, 12, 31) and len(full) == 366 + 365
    thin = yrframe.days(thin=True)
    assert all(d.timetuple().tm_yday % 3 == 0 for d in thin) and len(thin) == 122 + 121


def test_folds_hold_one_year_out():
    f = yrframe.folds()
    assert f == [{"fit": 2024, "score": 2025}, {"fit": 2025, "score": 2024}]


def test_fit_and_decision_days_drop_krdu_winter():
    ds = [date(2024, 1, 15), date(2024, 7, 15)]
    assert yrframe.decision_days("KRDU", ds) == [date(2024, 7, 15)]
    assert yrframe.decision_days("KBOS", ds) == ds
