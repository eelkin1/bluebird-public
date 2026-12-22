"""Level 2.3 backtest: night list, checkpoints and the E_phys truth labels (stored data, offline)."""

import csv
from datetime import date, datetime, timedelta, timezone

import pytest

from bb import backtest, baserate, climo, config, units

UTC = timezone.utc


def test_night_dates_cover_six_winters_of_42_nights():
    ds = backtest.night_dates()
    assert len(ds) == 252
    assert ds[0] == date(2021, 1, 8) and ds[-1] == date(2026, 2, 18)


@pytest.mark.parametrize("d,s", [(date(2027, 1, 10), "01:00"),   # Sun
                                 (date(2027, 1, 14), "01:00"),   # Thu
                                 (date(2027, 1, 15), "02:30"),   # Fri
                                 (date(2027, 1, 16), "02:30")])  # Sat
def test_shift_start_by_weekday_the_night_begins(d, s):
    assert backtest.shift_start(d) == s


def test_checkpoint_after_midnight_is_next_day_and_dst_aware():
    tz = "America/New_York"
    assert backtest.checkpoint_utc(date(2027, 1, 15), "02:30", tz) == datetime(2027, 1, 16, 7, 30, tzinfo=UTC)
    assert backtest.checkpoint_utc(date(2027, 1, 15), "18:00", tz) == datetime(2027, 1, 15, 23, 0, tzinfo=UTC)
    assert backtest.checkpoint_utc(date(2027, 3, 13), "06:00", tz) == datetime(2027, 3, 14, 10, 0, tzinfo=UTC)
    assert backtest.checkpoint_utc(date(2027, 3, 13), "01:00", tz) == datetime(2027, 3, 14, 6, 0, tzinfo=UTC)


def test_label_is_the_threshold_mixture():
    L = backtest.lines_k()
    f = lambda x: units.to_si(x, "degF", "temperature")
    assert backtest.label(f(32.0), 0.9, L) == 0.9    # below 32.5, not below 31.5
    assert backtest.label(f(31.0), 0.9, L) == 1.0
    assert backtest.label(f(32.5), 0.9, L) == 0.0    # "below" is strict
    assert backtest.label(None, 0.9, L) is None


def test_min_to_is_inclusive_of_checkpoint():
    t0 = datetime(2026, 1, 20, 23, tzinfo=UTC)
    ser = [(t0 + timedelta(hours=h), 280.0 - h) for h in range(8)]
    assert backtest.min_to(ser, t0, t0 + timedelta(hours=3)) == 277.0
    assert backtest.min_to(ser, t0 + timedelta(hours=9), t0 + timedelta(hours=10)) is None


def test_stored_nights_match_the_base_rate_crossings():
    """The KRDU label at S agrees with bb.baserate's first-crossing times on all 252 nights."""
    ccfg = config.load("climo")
    w32 = config.load("kville")["threshold"]["w32"]
    rows = {r["night"]: r for r in csv.DictReader(open(config.ROOT / "data/backtest/nights.csv"))}
    assert len(rows) == 252
    for w in range(2021, 2027):
        ns = climo.nights(climo.load_winter(w, ccfg), ccfg)
        for d in [x for x in backtest.night_dates() if x.year == w]:
            rec = baserate.night_record(d, ns[d], ccfg)
            s = backtest.shift_start(d)
            want = w32 * baserate.crossed_by(rec, "h32", s, ccfg) + (1 - w32) * baserate.crossed_by(rec, "h31", s, ccfg)
            assert float(rows[d.isoformat()]["y_krdu_s"]) == pytest.approx(want), d


def test_stored_csv_rebuilds_identically():
    assert backtest.to_csv(backtest.build()) == (config.ROOT / "data/backtest/nights.csv").read_text()


def test_coverage_table_matches_committed_file():
    c = backtest.coverage()
    assert c["winters"] == [2021, 2022, 2023, 2024, 2025, 2026]
    assert all(v == 42 for v in c["features"]["gefs 16:22"].values())
    assert backtest.coverage_md(c) == (config.ROOT / "data/backtest/coverage.md").read_text()
