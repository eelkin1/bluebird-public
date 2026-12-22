"""Level 2.3 segment 11: E_call replay, ranking skill (offline, toy labels)."""

from datetime import date

import pytest

from bb import btecall

CFG = {"ecall": {"week_first_mmdd": "01-08", "min_week_nights": 3, "top_k": 2},
       "score": {"n_boot": 200, "seed": 23, "level": 0.90}}


def test_weeks_extend_past_the_backtest_window():
    assert btecall.week_of(date(2026, 1, 8), CFG) == 0
    assert btecall.week_of(date(2026, 2, 19), CFG) == 6
    assert btecall.week_of(date(2026, 2, 27), CFG) == 7
    assert btecall.week_start(date(2026, 2, 21), CFG) == date(2026, 2, 19)


def _lab(night, y, spell="", d1622="0"):
    return {"night_ET": night, "label_weather_shift": y, "spell_id": spell, "decided_by_1622": d1622}


LABS = [_lab("2026-01-15", "1", "1"), _lab("2026-01-16", "1", "1"), _lab("2026-01-17", "0"),
        _lab("2026-01-18", "0"), _lab("2026-01-19", "NA"), _lab("2026-01-22", "1", "", "1"),
        _lab("2026-01-23", "0"), _lab("2026-01-24", "0")]


def test_blocks_are_spells_or_single_nights():
    b = btecall.blocks(LABS)
    assert b["2026-01-15"] == b["2026-01-16"] == "spell1" and b["2026-01-17"] == "2026-01-17"


def test_replay_skips_decided_and_unobservable_nights():
    p = {r["night_ET"]: 0.5 for r in LABS}
    clim = {r["night_ET"]: 0.3 for r in LABS}
    r = btecall.replay(p, LABS, "decided_by_1622", clim, CFG)
    assert r["observable"] == 7 and r["decided"] == 1 and r["scored"] == 6
    assert r["brier"] == pytest.approx(0.25)


def test_ranking_rewards_putting_graced_nights_on_top():
    good = {"2026-01-15": 0.9, "2026-01-16": 0.8, "2026-01-17": 0.2, "2026-01-18": 0.1,
            "2026-01-22": 0.1, "2026-01-23": 0.2, "2026-01-24": 0.3}
    r = btecall.ranking(good, LABS, CFG)
    wk = {w["week"]: w for w in r["weeks"]}
    assert wk["2026-01-15"]["top"] == ["2026-01-15", "2026-01-16"] and wk["2026-01-15"]["top_graced"] == 2
    # week 1: top-2 rate 1.0 - mean 0.5 = 0.5; week 2: top-2 (01-24, 01-23) rate 0 - mean 1/3
    assert r["skill"] == pytest.approx((0.5 - 1 / 3) / 2, abs=1e-3)


def test_non_temperature_graces_include_the_reviewed_nights():
    nt = btecall.non_temperature_nights()
    assert {"2026-01-23", "2026-02-04"} <= set(nt)
    assert "2026-01-28" not in nt           # a temperature grace
