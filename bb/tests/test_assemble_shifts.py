"""Level 3.2 segment 4: bb assemble part 1, °F and hours shifts on members and the per-move caps."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import copy

import pytest

from bb import assemble, config, events, units

HOURS_ON = copy.deepcopy(config.load("mechanisms"))
HOURS_ON["rules"]["hours_moves_enabled"] = True

UTC = timezone.utc
INIT = datetime(2027, 1, 14, 0, tzinfo=UTC)
T32 = units.f_to_k(32.0)


def ev(start="2027-01-15T00:00:00Z", end="2027-01-15T12:00:00Z", op="<=", value=T32):
    return {"id": "E1", "variable": "air_temperature", "statistic": "min",
            "threshold": {"op": op, "value": value, "units": "K"},
            "window": {"start_utc": start, "end_utc": end, "tz": "America/New_York"},
            "place": {"kind": "station", "name": "Durham", "station": "KRDU"},
            "verifying_source": "KRDU ASOS", "wording": "t"}


def move(code, form, mag, accepted=True, seat="local-analyst", event="E1"):
    return {"seat": seat, "event": event, "mechanism_code": code, "form": form,
            "target": "t", "magnitude": mag, "accepted": accepted, "reason": "r"}


def mp(src, mem, vals: dict[int, float]):
    return events.MemberPath(src, mem, INIT, 3, {INIT + timedelta(hours=h): v for h, v in vals.items()})


# ---- per-move caps -----------------------------------------------------------------------------

def test_degF_cap_unproven_and_literature():
    m = assemble.check_move(move("CAD_EROSION_LATE", "degF_shift", -4.0))
    assert m["capped"] and m["delta_k"] == pytest.approx(-1.5 * 5 / 9)
    m = assemble.check_move(move("CAD_COLD_BIAS", "degF_shift", -2.5))
    assert not m["capped"] and m["delta_k"] == pytest.approx(-2.5 * 5 / 9)
    m = assemble.check_move(move("RADIATIONAL_DECOUPLING", "degF_shift", -5.0))
    assert m["capped"] and m["delta_k"] == pytest.approx(-3.0 * 5 / 9)


def test_hours_refused_when_off_or_without_feature():
    off = copy.deepcopy(HOURS_ON)
    off["rules"]["hours_moves_enabled"] = False
    m = assemble.check_move(move("CAD_EROSION_LATE", "hours_shift", 3.0), off)
    assert m["status"] == "refused" and "feature-timing" in m["why"]
    nofeat = copy.deepcopy(HOURS_ON)
    del nofeat["mechanisms"]["CAD_EROSION_LATE"]["timing"]
    m = assemble.check_move(move("CAD_EROSION_LATE", "hours_shift", 3.0), nofeat)
    assert m["status"] == "refused" and "timing feature" in m["why"]
    m = assemble.check_move(dict(move("NEW_LATE_FOG", "hours_shift", 1.0), check="bb obs"))
    assert m["status"] == "refused"                     # novel moves name no feature


def test_hours_moves_on_in_config():
    m = assemble.check_move(move("CLOUD_ARRIVAL_TIMING", "hours_shift", 2.0))
    assert m["status"] == "applied" and m["feature"] == "fall_ends"


def test_hours_cap_when_enabled():
    m = assemble.check_move(move("CAD_EROSION_LATE", "hours_shift", 3.0), HOURS_ON)
    assert not m["capped"] and m["shift_s"] == 10800      # the Chief tab's 3-hour example fits
    m = assemble.check_move(move("CLOUD_ARRIVAL_TIMING", "hours_shift", -5.0), HOURS_ON)
    assert m["capped"] and m["shift_s"] == -10800


@pytest.mark.parametrize("m,err", [
    (move("MADE_UP", "degF_shift", 1.0), "not registered"),
    (move("CAD_COLD_BIAS", "hours_shift", 1.0), "form"),
    (move("INIT_ERROR_PERSIST", "degF_shift", 1.0), "code only"),
    (move("WN3_TIMING", "hours_shift", 1.0), "not an active"),
    (move("WN3_SURFACE_COLD", "degF_shift", 1.0), "not an active"),
])
def test_registry_refusals(m, err):
    with pytest.raises(assemble.MoveError, match=err):
        assemble.check_move(m)


def test_statuses():
    assert assemble.check_move(move("CAD_COLD_BIAS", "degF_shift", 1, accepted=False))["status"] == "rejected"
    assert assemble.check_move(dict(move("NEW_FZDZ_WARM_TOP", "degF_shift", 1), check="bb sounding"))["status"] == "novel"
    assert assemble.check_move(move("NEW_FZDZ_WARM_TOP", "degF_shift", 1))["status"] == "refused"
    assert assemble.check_move(move("TRACK_CLUSTER_WEIGHT", "scenario_reweight", 1.5))["status"] == "applied"
    assert assemble.check_move(move("INIT_ERROR_PERSIST", "degF_shift", 1, seat="code"))["status"] == "applied"


# ---- shifts on members -------------------------------------------------------------------------

def test_degF_shift_moves_every_member():
    e = events.parse(ev())
    p = mp("gefs", "a", {24: T32 + 1.0, 27: T32 + 0.5})
    m = assemble.check_move(move("CAD_COLD_BIAS", "degF_shift", -2.0))
    assert assemble.shifted_value(p, e, [m]) == pytest.approx(T32 + 0.5 - 2.0 * 5 / 9)


# Cooling 0.5 K/h until clouds arrive at 30 h (06Z), then flat; window 24-36 h.
CLOUDS = {21: 276.0, 24: 274.5, 27: 273.0, 30: 271.5, 33: 271.5, 36: 271.5}


def test_hours_shift_moves_the_feature_not_the_window():
    """"""
    e = events.parse(ev())
    p = mp("gefs", "a", CLOUDS)
    later = assemble.check_move(move("CLOUD_ARRIVAL_TIMING", "hours_shift", 1.0))
    earlier = assemble.check_move(move("CLOUD_ARRIVAL_TIMING", "hours_shift", -1.0))
    assert assemble.shifted_value(p, e, [later]) == pytest.approx(271.5 - 0.5)
    assert assemble.shifted_value(p, e, [earlier]) == pytest.approx(271.5 + 0.5)
    three = assemble.check_move(move("CLOUD_ARRIVAL_TIMING", "hours_shift", 3.0))
    # 1.5 K of extra cooling, clipped to the 1.5 °F cap (0.833 K)
    assert assemble.shifted_value(p, e, [three]) == pytest.approx(271.5 - 1.5 * 5 / 9)


def test_hours_shift_raises_cold_odds_in_assemble():
    e = ev(value=units.f_to_k(31.5))
    offs = [-0.2 + 0.2 * i for i in range(10)]
    paths = [mp("gefs", f"g{i}", {h: v + o for h, v in CLOUDS.items()}) for i, o in enumerate(offs)]
    base = assemble.assemble_event(e, paths, None, [])["p_team"]
    up = assemble.assemble_event(e, paths, None, [assemble.check_move(
        move("CLOUD_ARRIVAL_TIMING", "hours_shift", 2.0))])
    down = assemble.assemble_event(e, paths, None, [assemble.check_move(
        move("CLOUD_ARRIVAL_TIMING", "hours_shift", -2.0))])
    assert up["p_team"] > base > down["p_team"]
    mv = up["moves"][0]
    assert mv["members_with_feature"] == mv["members_read"] == 10


def test_hours_shift_member_without_feature_unchanged():
    e = events.parse(ev())
    steady = mp("gefs", "a", {h: 280.0 - 0.5 * (h - 21) for h in range(21, 40, 3)})
    m = assemble.check_move(move("CLOUD_ARRIVAL_TIMING", "hours_shift", 2.0))
    assert assemble.shifted_value(steady, e, [m]) == pytest.approx(events.member_value(steady, e))


# ---- the event probability ---------------------------------------------------------------------

def members(vals_by_src):
    out = []
    for src, mins in vals_by_src.items():
        out += [mp(src, f"{src}{i}", {27: v}) for i, v in enumerate(mins)]
    return out


def nbm():
    return {"product": "NBM MinT", "start_utc": "2027-01-15T00:00:00Z",
            "end_utc": "2027-01-15T12:00:00Z", "pcts": {10: T32 - 2, 50: T32, 90: T32 + 2}}


def test_cold_shift_raises_odds_of_cold_event():
    paths = members({"gefs": [T32 + 0.3] * 5 + [T32 - 1] * 5,
                     "ecmwf": [T32 + 0.3] * 10, "geps": [T32 + 0.3] * 10})
    m = assemble.check_move(move("CAD_COLD_BIAS", "degF_shift", -1.0))
    r = assemble.team_before_backstop(ev(), paths, nbm(), [m])
    assert r["p_base"] == pytest.approx(0.5 * (0.5 / 3) + 0.5 * 0.5)
    assert r["p_members"] == pytest.approx(1.0)       # every member now at or below 32 °F
    assert r["p"] > r["p_base"] and r["logodds_change"] > 0


def test_warm_shift_lowers_odds():
    paths = members({"gefs": [T32 - 0.3] * 10})
    m = assemble.check_move(move("CAD_EROSION_LATE", "degF_shift", 1.0))
    r = assemble.team_before_backstop(ev(), paths, nbm(), [m])
    assert r["p"] < r["p_base"]


def test_rejected_and_pending_moves_change_nothing():
    paths = members({"gefs": [T32 - 0.3] * 10})
    ms = [assemble.check_move(move("CAD_COLD_BIAS", "degF_shift", -2.0, accepted=False)),
          assemble.check_move(move("NEW_X", "degF_shift", -2.0))]
    r = assemble.team_before_backstop(ev(), paths, nbm(), ms)
    assert r["p"] == pytest.approx(r["p_base"])


def test_one_move_effect_and_other_event_untouched():
    paths = members({"gefs": [T32 + 0.3] * 10})
    m = assemble.check_move(move("CAD_COLD_BIAS", "degF_shift", -1.0))
    assert assemble.one_move_effect(ev(), paths, nbm(), m) > 0.5
    other = dict(m, event="E2")
    r = assemble.team_before_backstop(ev(), paths, nbm(), [other])
    assert r["p"] == pytest.approx(r["p_base"])
