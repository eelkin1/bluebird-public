""""""
import pytest

from bb import btwn3, btwn3owed


def test_pwl_cdf_runs_through_the_three_percentiles_with_flat_tails():
    assert btwn3.pwl_cdf(270.0, 271.0, 273.0, 275.0) == 0.0
    assert btwn3.pwl_cdf(271.0, 271.0, 273.0, 275.0) == pytest.approx(0.1)
    assert btwn3.pwl_cdf(272.0, 271.0, 273.0, 275.0) == pytest.approx(0.3)
    assert btwn3.pwl_cdf(273.0, 271.0, 273.0, 275.0) == pytest.approx(0.5)
    assert btwn3.pwl_cdf(274.5, 271.0, 273.0, 275.0) == pytest.approx(0.8)
    assert btwn3.pwl_cdf(276.0, 271.0, 273.0, 275.0) == 1.0


def test_table_scores_the_common_keys_per_winter():
    y = {"a": 1, "b": 0, "c": 0}
    out = btwn3owed._table({"X": {"a": 1.0, "b": 0.0, "c": 0.5}, "Y": {"a": 0.5, "b": 0.5}},
                           y, {"a": 2024, "b": 2025, "c": 2025})
    assert out["n"] == 2 and out["all"] == {"X": 0.0, "Y": 0.25}
    assert out["by_winter"]["2025"] == {"n": 1, "X": 0.0, "Y": 0.25}
