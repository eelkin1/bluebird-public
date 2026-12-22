"""The evening ladder's rules (level 4.1 segment 3): slots, shift start, "nothing announced yet",
the flip with hysteresis, the within-the-hour estimate, the stop after a grace tap, the cap and
quiet hours from the shift start."""

import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from bb import appstate, ladder
from bb.ladder import Ref

ET = ZoneInfo("America/New_York")
THU = date(2027, 1, 14)          # a Sun-Thu night: S = Fri 01:00
FRI = date(2027, 1, 15)          # S = Sat 02:30
FLAT = [(0.0, 0.0), (24.0, 0.0)]  # no conditioning, to test the flip on its own


def at(night, hhmm, next_day=False):
    h, m = map(int, hhmm.split(":"))
    d = night + timedelta(days=1) if next_day else night
    return datetime(d.year, d.month, d.day, h, m, tzinfo=ET).astimezone(timezone.utc)


def st(night=THU, **kw):
    return {"shifts": {night.isoformat(): "night"}, "pushes_paused": False, "grace_nights": [], **kw}


def dec(p, ref=Ref(20), night=THU, hhmm="20:34", cdf=FLAT, pushes=1, state=None, **kw):
    return ladder.decide(night=night, now=at(night, hhmm), p_raw=p, ref=ref, pushes_tonight=pushes,
                         appstate=state or st(night), cdf=cdf, **kw)


def test_slots_and_pre_shift_by_weeknight():
    s = ladder.slots(THU)
    assert [i for i, _ in s] == ["ld-20270114-1934", "ld-20270114-2034", "ld-20270114-2134",
                                 "ld-20270114-2234", "ld-20270114-2334", "ld-20270114-0034"]
    assert s[-1][1] == datetime(2027, 1, 15, 0, 34, tzinfo=ET)
    assert ladder.slots(FRI)[-1][1] == datetime(2027, 1, 16, 1, 34, tzinfo=ET)
    assert ladder.shift_start(THU) == datetime(2027, 1, 15, 1, 0, tzinfo=ET)
    assert ladder.shift_start(FRI) == datetime(2027, 1, 16, 2, 30, tzinfo=ET)
    assert ladder.night_of(at(THU, "00:34", next_day=True)) == THU
    assert ladder.night_of(at(THU, "19:34")) == THU


def test_slots_keep_wall_time_across_dst():
    sat = date(2027, 3, 13)
    s = ladder.slots(sat)
    assert s[0][1].astimezone(timezone.utc).hour == 0         # 19:34 EST = 00:07Z
    assert s[-1][1] == datetime(2027, 3, 14, 1, 34, tzinfo=ET)
    sun = date(2027, 3, 14)
    assert ladder.slots(sun)[0][1].astimezone(timezone.utc).hour == 23    # 19:34 EDT = 23:07Z


def test_shown_odds_fall_as_the_evening_passes_unannounced():
    cdf = ladder.load_cdf()
    early = ladder.shown(0.5, THU, at(THU, "19:34"), cdf)
    late = ladder.shown(0.5, THU, at(THU, "23:34"), cdf)
    assert 0 < late < early < 0.5
    assert ladder.shown(0.5, THU, at(THU, "00:34", True), cdf) < 0.1   # F about 0.96 by then


def test_flip_needs_a_crossing_and_ten_points():
    assert dec(0.31, Ref(25)).push is False                    # crossed 30 but moved 6
    assert dec(0.29, Ref(15)).push is False                    # moved 14 but no line
    d = dec(0.35, Ref(20))
    assert d.push and d.kind == "flip" and d.pct == 35 and d.crossed == [(30, "up")]
    d = dec(0.72, Ref(55))
    assert d.push and d.crossed == [(70, "up")]
    d = dec(0.18, Ref(40))
    assert d.push and d.crossed == [(30, "down")]


def test_hysteresis_after_a_pushed_crossing():
    ref = Ref(35, {30: "up"})                                   # pushed 35 after crossing 30
    assert ladder.crossings(ref, 27) == []                      # back under 30 but not under 25
    assert ladder.crossings(ref, 24) == [(30, "down")]
    ref2 = Ref(22, {30: "down"})
    assert ladder.crossings(ref2, 32) == []
    assert ladder.crossings(ref2, 35) == [(30, "up")]
    assert ladder.crossings(Ref(20), 75) == [(30, "up"), (70, "up")]


def test_crossing_within_the_hour_from_the_trend():
    prev = (at(THU, "19:34"), 0.20)
    d = dec(0.28, Ref(18), hhmm="20:34", prev=prev)             # +8 points an hour: 36 by 21:07
    assert d.push and d.kind == "soon" and d.pct == 28 and d.soon_pct == 36
    assert dec(0.28, Ref(18), hhmm="20:34").push is False       # no trend, flat F: nothing soon


def test_the_evening_fall_alone_never_pushes():
    cdf = ladder.load_cdf()
    p = 0.70                                                     # 34% at 21:34, 20% by 22:34
    told = Ref(70, {}, 0.70)                                     # the outlook said 70% (raw 0.70)
    for hhmm in ("19:34", "21:34", "22:34", "23:34"):
        d = dec(p, told, hhmm=hhmm, cdf=cdf)
        assert d.push is False, hhmm
    # new weather does push: raw falls to 0.25 by 22:34 (shown 4% vs the outlook's 20% now)
    d = dec(0.25, told, hhmm="22:34", cdf=cdf)
    assert d.pct < d.ref_now - 10                                # a real fall against the conditioned outlook
    assert d.ref_now < 30 and d.crossed == [] and d.push is False   # but both are already under 30: no line


def test_same_direction_is_never_pushed_twice():
    assert ladder.crossings(Ref(25, {30: "up"}), 36) == []      # warned "rising fast" at 25
    assert ladder.crossings(Ref(25, {30: "up"}), 26) == []
    assert ladder.crossings(Ref(25, {30: "up"}), 20) == [(30, "down")]   # warned up, now under 30 - 5
    assert ladder.crossings(Ref(36, {30: "up"}), 24) == [(30, "down")]


def test_ladder_stops_after_grace_tap_and_off_shift_nights():
    assert "grace tapped" in dec(0.9, state=st(grace_nights=[THU.isoformat()])).reason
    assert "not a shift night" in dec(0.9, state={"shifts": {}}).reason


def test_cap_pause_quiet_hours_and_gap():
    assert "cap" in dec(0.9, pushes=3).reason
    assert "paused" in dec(0.9, state=st(pushes_paused=True)).reason
    assert "paused" in dec(0.9, paused=True).reason
    late = ladder.decide(night=THU, now=at(THU, "01:05", True), p_raw=0.9, ref=Ref(20), pushes_tonight=0,
                         appstate=st(), cdf=FLAT)
    assert "quiet hours" in late.reason
    fri_pre = ladder.decide(night=FRI, now=at(FRI, "01:34", True), p_raw=0.9, ref=Ref(20), pushes_tonight=0,
                            appstate=st(FRI), cdf=FLAT)
    assert fri_pre.push                                          # before the 02:30 Friday start
    assert "no number" in dec(None).reason


def test_appstate_carries_grace_taps():
    taps = [{"tap_id": "grace-1", "kind": "grace", "value": True, "tapped_utc": "2027-01-15T04:40:00Z",
             "called_utc": "2027-01-15T04:15:00Z", "nights": ["2027-01-14"], "until_utc": "2027-01-15T12:00:00Z"},
            {"tap_id": "grace-2", "kind": "grace", "value": False, "tapped_utc": "2027-01-15T04:41:00Z",
             "nights": ["2027-01-13"]}]
    s = appstate.state(taps, now=datetime(2027, 1, 15, 5, tzinfo=timezone.utc))
    assert s["grace_nights"] == ["2027-01-14"] and s["grace"]["2027-01-14"]["until_utc"] == "2027-01-15T12:00:00Z"
    undo = taps + [{"tap_id": "grace-3", "kind": "grace", "value": False, "tapped_utc": "2027-01-15T04:50:00Z",
                    "nights": ["2027-01-14"]}]
    assert appstate.state(undo, now=datetime(2027, 1, 15, 5, tzinfo=timezone.utc))["grace_nights"] == []
