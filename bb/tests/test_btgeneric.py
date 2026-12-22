"""Level 3.2 segment 12: the generic baseline check's own pieces (bb/btgeneric.py)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from bb import baseline as bl
from bb import btgeneric, events, units


def test_event_windows_local_to_utc():
    e = btgeneric.event_json("2027-01-15", "2am", "02:30")
    assert e["window"] == {"start_utc": "2027-01-15T23:00:00Z", "end_utc": "2027-01-16T07:00:00Z",
                           "tz": "America/New_York"}
    assert btgeneric.event_json("2027-01-15", "S", "02:30")["window"]["end_utc"] == "2027-01-16T07:30:00Z"
    assert btgeneric.event_json("2027-03-13", "6am", "02:30")["window"]["end_utc"] == "2027-03-14T10:00:00Z"


def test_score_brier_and_bias():
    rows = [{"p": 1.0, "y": 1.0}, {"p": 0.5, "y": 0.0}, {"p": None, "y": 1.0}]
    assert btgeneric.score(rows, "p") == {"n": 2, "brier": 0.125, "bias_points": 25.0}
    assert btgeneric.score([], "p") == {"n": 0}


def test_candidates_long_nbm_window_only_counts_when_window_ignored():
    ev = btgeneric.event_json("2027-01-15", "2am", "02:30")
    init = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
    paths = [events.MemberPath("gefs", f"m{i}", init, 3,
                               {init + timedelta(hours=15): units.f_to_k(30.0 + i)}) for i in range(4)]
    nbm = {"product": "NBM", "start_utc": "2027-01-16T00:00:00Z", "end_utc": "2027-01-16T18:00:00Z",
           "pcts": {10: units.f_to_k(25.0), 50: units.f_to_k(28.0), 90: units.f_to_k(31.0)}}
    c = btgeneric.candidates(ev, paths, nbm, bl._cfg())
    assert c["A_slack_3h"] == c["B_members"] == pytest.approx(0.5)     # 2 of 4 below 31.5 °F
    assert c["C_nbm_any_window"] > 0.9
    assert c["D_blend_any_window"] == pytest.approx(0.5 * 0.5 + 0.5 * c["C_nbm_any_window"])
