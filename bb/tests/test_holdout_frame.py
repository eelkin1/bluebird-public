"""Level 3.5 fix F7b: the shoulder-season holdout frame (ops/prereg/holdout-shoulder.md)."""

from __future__ import annotations

from datetime import date

from bb import backtest, config


def test_default_frame_unchanged(monkeypatch):
    monkeypatch.delenv("BB_BT_FRAME", raising=False)
    ds = backtest.night_dates()
    assert ds[0] == date(2021, 1, 8) and ds[-1] == date(2026, 2, 18) and len(ds) == 252
    assert config.load("backtest")["out_dir"] == "data/backtest"


def test_holdout_frame(monkeypatch):
    monkeypatch.setenv("BB_BT_FRAME", "holdout")
    cfg = config.load("backtest")
    ds = backtest.night_dates(cfg)
    assert ds[0] == date(2023, 12, 1) and date(2024, 1, 7) in ds and date(2024, 1, 8) not in ds
    assert date(2024, 2, 18) not in ds and date(2024, 2, 19) in ds and ds[-1] == date(2026, 3, 15)
    assert len(ds) == 3 * (38 + 25) + 1
    assert cfg["out_dir"] == "data/holdout" and cfg["lead"]["out_dir"] == "data/holdout/lead"
    assert cfg["fit"]["out_dir"] == "data/backtest/fit"          # frozen models read from the backtest
    assert backtest.winter_of(date(2023, 12, 1)) == 2024 and backtest.winter_of(date(2024, 3, 15)) == 2024


def test_wn3_archive_holdout_frame(monkeypatch):
    from datetime import timedelta
    from bb import wn3archive
    monkeypatch.delenv("BB_BT_FRAME", raising=False)
    cfg = wn3archive._cfg()
    days = wn3archive.grid_days(2024, cfg)
    assert days[0] == date(2024, 1, 2) and days[-1] == date(2024, 2, 17)          # unchanged frame
    monkeypatch.setenv("BB_BT_FRAME", "holdout")
    cfg = wn3archive._cfg()
    assert cfg["archive"]["dir"] == "data/wn3/holdout" and wn3archive.holdout()
    ns = wn3archive.nights(2024, cfg)
    assert ns[0] == date(2023, 12, 1) and ns[-1] == date(2024, 3, 15) and len(ns) == 64
    gd = wn3archive.grid_days(2024, cfg)
    assert gd[0] == date(2023, 11, 25) and date(2024, 2, 13) in gd and date(2024, 3, 15) not in gd
    assert all(n - timedelta(days=k) in gd for n in ns for k in range(1, 7))


def test_week_label_season_and_holdout():
    from bb.backtest import week_label
    assert week_label({"night": "2025-01-20", "winter": "2025", "week": "3"}) == 3
    assert week_label({"night": "2023-12-01", "winter": "2024", "week": ""}) == 100
    assert week_label({"night": "2023-12-08", "winter": "2024", "week": ""}) == 101
    assert week_label({"night": "2024-03-15", "winter": "2024", "week": None}) == 100 + 105 // 7
