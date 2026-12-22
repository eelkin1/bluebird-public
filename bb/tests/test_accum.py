"""bb.accum golden tests: every source's accumulation shape -> native-step amounts."""

import pytest

from bb.accum import AccumError, Interval, deaccumulate, from_preceding, total

MM = 0.001


def amounts(ivs):
    return [(i.start_h, i.end_h, round(i.amount_m / MM, 3)) for i in ivs]


def test_running_total_from_start_hrrr():
    w = [(0, 1, 0.5 * MM), (0, 2, 1.7 * MM), (0, 3, 1.7 * MM), (0, 4, 4.0 * MM)]
    assert amounts(deaccumulate(w)) == [(0, 1, 0.5), (1, 2, 1.2), (2, 3, 0.0), (3, 4, 2.3)]


def test_six_hour_reset_gfs_gefs():
    w = [(0, 3, 2 * MM), (0, 6, 5 * MM), (6, 9, 1 * MM), (6, 12, 1 * MM), (12, 15, 3 * MM)]
    assert amounts(deaccumulate(w)) == [(0, 3, 2.0), (3, 6, 3.0), (6, 9, 1.0), (9, 12, 0.0), (12, 15, 3.0)]


def test_native_three_hour_step_is_never_split():
    ivs = deaccumulate([(0, 3, 2 * MM), (0, 6, 5 * MM)])
    assert all(i.step_h == 3 for i in ivs)
    with pytest.raises(AccumError, match="cuts the native interval"):
        total(ivs, 0, 4)
    assert total(ivs, 0, 6) == pytest.approx(5 * MM)


def test_nbm_mixed_one_and_six_hour_windows_keep_finest():
    hourly = [(h, h + 1, 1 * MM) for h in range(6, 12)]
    w = hourly + [(6, 12, 6 * MM)]
    out = deaccumulate(w)
    assert [i.step_h for i in out] == [1] * 6
    assert total(out, 6, 12) == pytest.approx(6 * MM)


def test_coarse_window_disagreeing_with_parts_is_an_error():
    w = [(h, h + 1, 1 * MM) for h in range(6, 12)] + [(6, 12, 9 * MM)]
    with pytest.raises(AccumError, match="parts sum"):
        deaccumulate(w)


def test_coarse_window_only_partly_covered_is_an_error():
    with pytest.raises(AccumError, match="partly"):
        deaccumulate([(6, 7, 1 * MM), (6, 12, 3 * MM)][:1] + [(7, 8, 1 * MM), (6, 12, 3 * MM)])


def test_packing_rounding_clamps_to_zero():
    out = deaccumulate([(0, 1, 1.0 * MM), (0, 2, 0.95 * MM)])
    assert amounts(out) == [(0, 1, 1.0), (1, 2, 0.0)]


def test_real_drop_in_running_total_is_an_error():
    with pytest.raises(AccumError, match="falls"):
        deaccumulate([(0, 1, 3 * MM), (0, 2, 1 * MM)])


def test_duplicate_window_must_agree():
    assert len(deaccumulate([(0, 1, 1 * MM), (0, 1, 1 * MM)])) == 1
    with pytest.raises(AccumError, match="twice"):
        deaccumulate([(0, 1, 1 * MM), (0, 1, 2 * MM)])


def test_missing_values_are_skipped_and_zero_length_rejected():
    assert amounts(deaccumulate([(0, 1, None), (0, 2, 1 * MM)])) == [(0, 2, 1.0)]
    with pytest.raises(AccumError):
        deaccumulate([(3, 3, 0.0)])


def test_preceding_hour_open_meteo():
    out = from_preceding([(2, 0.4 * MM), (1, 0.0), (3, None)], 1)
    assert out == [Interval(0, 1, 0.0), Interval(1, 2, 0.4 * MM)]
