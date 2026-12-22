"""Level 4.4a segment 4 (overfit addendum Y-a, JC-140): every tuned part declares where it is
valid; code refuses to apply it outside that range and the number is labelled per event."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from bb import assemble, baseline as bl, config, events, validity
from bb.tests.test_wn3_vote import PATHS, wn3
from bb.tests.test_assemble_shifts import ev


def _bos(e):
    e["place"] = {"kind": "station", "name": "Boston", "station": "KBOS"}
    return e


def test_check_each_axis():
    v = {"places": ["krdu"], "near_deg": 0.3, "kinds": ["temp_min"], "season": [[12, 1], [3, 15]],
         "leads_h": [0, 168], "tz": "America/New_York"}
    jan = datetime(2027, 1, 15, 5, tzinfo=timezone.utc)
    assert validity.check(v, lat=35.88, lon=-78.79, kind="temp_min", start=jan, lead_h=30) == (True, None)
    assert validity.check(v, lat=36.0, lon=-78.94, kind="temp_min", start=jan, lead_h=30)[0]     # K-ville is near KRDU
    ok, why = validity.check(v, lat=42.36, lon=-71.01, kind="temp_min", start=jan, lead_h=30)
    assert not ok and "place" in why
    assert "kind" in validity.check(v, lat=35.88, lon=-78.79, kind="temp_max", start=jan, lead_h=30)[1]
    jul = datetime(2027, 7, 15, 5, tzinfo=timezone.utc)
    assert "season" in validity.check(v, lat=35.88, lon=-78.79, kind="temp_min", start=jul, lead_h=30)[1]
    assert "lead" in validity.check(v, lat=35.88, lon=-78.79, kind="temp_min", start=jan, lead_h=200)[1]
    assert validity.check({"places": "any"}, lat=0, lon=0, kind="x", start=jan, lead_h=None) == (True, None)


def test_wn3_vote_fenced_to_krdu_now_that_kbos_is_fetched():
    b = bl.event_baseline(_bos(ev()), PATHS, None, wn3_entry=wn3())
    assert b["p_wn3_vote"] is None and any("valid range" in g and "place" in g for g in b["gaps"])
    assert bl.event_baseline(ev(), PATHS, None, wn3_entry=wn3())["p_wn3_vote"] == pytest.approx(0.5)


def test_label_is_per_event():
    b = bl.event_baseline(ev(), PATHS, None, wn3_entry=wn3())
    assert b["label"] == "uncalibrated"
    a = assemble.assemble_event(ev(), PATHS, None, [], wn3_entry=wn3())
    assert a["label"] == "uncalibrated"
    # a calibrated baseline (none is live yet) carries its own label into assembly
    orig = assemble.event_probability
    try:
        assemble.event_probability = lambda *a, **k: orig(*a, **k) | {"label": "calibrated"}
        assert assemble.assemble_event(ev(), PATHS, None, [], wn3_entry=wn3())["label"] == "calibrated"
    finally:
        assemble.event_probability = orig


TUNED = [("events", ("wn3_vote",)), ("calibration", ()), ("tripwires", ()), ("yearround", ())]


@pytest.mark.parametrize("name,path", TUNED)
def test_every_tuned_part_declares_valid(name, path):
    c = config.load(name)
    for k in path:
        c = c[k]
    v = c.get("valid")
    assert isinstance(v, dict) and {"places", "kinds", "season", "leads_h"} <= set(v), f"{name}{path}: no valid range"
    validity.check_spec(v)


def test_two_season_rows_cover_both():
    from bb import validity
    s = [[[12, 1], [3, 31]], [[4, 1], [11, 30]]]
    assert validity.in_season(s, 1, 15) and validity.in_season(s, 7, 4) and validity.in_season(s, 11, 30)
    s2 = [[[12, 1], [3, 31]], [[5, 1], [9, 30]]]
    assert not validity.in_season(s2, 4, 15) and validity.in_season(s2, 3, 31)
    validity.check_spec({"places": "any", "kinds": "any", "season": s, "leads_h": "any"})
