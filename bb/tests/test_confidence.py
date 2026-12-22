"""bb/confidence.py: desk-event confidence in code (JC-92), offline."""
import pytest

from bb import confidence as c

CFG = {"sigma_upd_k": {1: 0.337, 2: 0.645, 3: 0.984, 4: 1.349, 5: 1.697, 6: 2.307, 7: 2.827},
       "moderate_cap_lead_days": 3, "past_reach_low_share": 0.5}
ASKED = "2026-12-09T13:00:00Z"


def ev(start, end):
    return {"id": "E1", "window": {"start_utc": start, "end_utc": end, "tz": "America/New_York"}}


@pytest.mark.parametrize("pts,label", [(0, "high"), (7.9, "high"), (8, "moderate"), (15, "moderate"),
                                       (15.1, "low")])
def test_labels_follow_section_17(pts, label):
    assert c.label_for(pts) == label


def test_temperature_sensitivity_times_update_and_source_spread():
    e = ev("2026-12-10T00:00:00Z", "2026-12-10T12:00:00Z")          # middle 17 h ahead: day 1
    base = {"basis": "members+nbm", "p_raw": 0.30, "p_nbm": 0.20}
    r = c.event_confidence(e, base, ASKED, 0.10, CFG)
    # temp 100*0.10*0.337 = 3.37; spread 5.0 -> hypot 6.0
    assert r["points"] == pytest.approx(6.0, abs=0.05) and r["label"] == "high"


def test_three_days_out_never_high_and_past_reach_is_low():
    far = ev("2026-12-13T00:00:00Z", "2026-12-13T12:00:00Z")
    assert c.event_confidence(far, {"basis": "members", "p_raw": 0.1}, ASKED, 0.001, CFG)["label"] == "moderate"
    month = ev("2026-12-16T05:00:00Z", "2027-01-01T05:00:00Z")
    r = c.event_confidence(month, {"basis": "snow_members+history", "p_snow_members_part": 0.0,
                                   "snow_split_end_utc": "2026-12-19T05:00:00Z"}, ASKED, None, CFG)
    assert r["label"] == "low" and r["points"] is None and "nobody knows" in r["why"]
    assert c.event_confidence(month, {"basis": "history"}, ASKED, None, CFG)["label"] == "low"


def test_one_source_no_lever_falls_back_to_lead_and_says_so():
    week = ev("2026-12-09T13:00:00Z", "2026-12-16T05:00:00Z")
    r = c.event_confidence(week, {"basis": "snow_members", "p_snow_members": 0.03}, ASKED, None, CFG)
    assert r["label"] == "moderate" and r["points"] is None and "one model source" in r["why"]


def test_three_family_snow_blend_counts_each_vote_as_a_source():
    """"""
    week = ev("2026-12-13T23:00:00Z", "2026-12-16T05:00:00Z")
    base = {"basis": "snow_members", "p_snow_members": 0.311,
            "snow_blend": {"p_gefs": 0.065, "votes": {"noaa": 0.065, "ecmwf": 0.392, "canada": 0.476}}}
    r = c.event_confidence(week, base, ASKED, None, CFG)
    # spread (47.6 - 6.5) / 2 = 20.55 points -> low
    assert r["points"] == pytest.approx(20.55, abs=0.1) and r["label"] == "low"
    assert "one model source" not in r["why"]


def test_single_family_blend_still_falls_back():
    week = ev("2026-12-09T13:00:00Z", "2026-12-16T05:00:00Z")
    base = {"basis": "snow_members", "p_snow_members": 0.03, "snow_blend": {"votes": {"noaa": 0.03}}}
    r = c.event_confidence(week, base, ASKED, None, CFG)
    assert r["points"] is None and "one model source" in r["why"]


# ----- step 1 F2 1.9: a rounded typical shift, not "could still move 9 points" ------------------
@pytest.mark.parametrize("points,shift", [(0.4, 5), (2.4, 5), (7.4, 5), (7.5, 10), (9.0, 10), (12.4, 10), (13.1, 15), (31.0, 30)])
def test_typical_shift_rounds_to_five_and_never_below_five(points, shift):
    assert c.typical_shift(points) == shift
