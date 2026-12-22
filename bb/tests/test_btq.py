"""bb.btq and the shift_start+Nh checkpoint (level 2.4 segment 5, JC-16, JC-17)."""

import math
from datetime import date, datetime, timezone

import pytest

from bb import backtest, btq

UTC = timezone.utc


def test_shift_start_plus_hours():
    cfg = {"checkpoints": {"s": "shift_start+2h", "by_6am": "06:00"}}
    thu = backtest.checkpoints(date(2026, 1, 22), cfg)        # Thu night: S 01:00 EST
    assert thu["s"] == datetime(2026, 1, 23, 8, tzinfo=UTC)    # 03:00 EST
    fri = backtest.checkpoints(date(2026, 1, 23), cfg)         # Fri night: S 02:30 EST
    assert fri["s"] == datetime(2026, 1, 24, 9, 30, tzinfo=UTC)
    plain = backtest.checkpoints(date(2026, 1, 22), {"checkpoints": {"s": "shift_start"}})
    assert plain["s"] == datetime(2026, 1, 23, 6, tzinfo=UTC)
    with pytest.raises(ValueError):
        backtest.checkpoints(date(2026, 1, 22), {"checkpoints": {"s": "shift_start-2h"}})


def test_cfg_at_moves_only_s():
    base = {"checkpoints": {"s": "shift_start", "by_2am": "02:00", "by_6am": "06:00"}, "x": 1}
    c = btq.cfg_at("shift_start+4h", base)
    assert c["checkpoints"] == {"s": "shift_start+4h", "by_2am": "02:00", "by_6am": "06:00"}
    assert base["checkpoints"]["s"] == "shift_start"


def test_spread_adds_jitter_in_quadrature():
    assert btq.spread_sd_k() == pytest.approx(math.sqrt(1.111 ** 2 + 0.278 ** 2), abs=0.01)
    assert 1.14 < btq.spread_sd_k() < 1.15     # 2.06 °F


def test_cal_large():
    rows = [{"night": "a", "y_s": 1.0}, {"night": "b", "y_s": 0.0}, {"night": "c", "y_s": None}]
    out = btq.cal_large({"a": 0.8, "b": 0.4, "c": 0.5}, rows)
    assert out == {"nights": 2, "mean_p": 0.6, "mean_y": 0.5, "cal_large": 0.1}
