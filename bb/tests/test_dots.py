"""bb.dots: 20 futures and the timing band (step 1 F4 preview). Offline."""

import pytest
from datetime import datetime, timezone

from bb import dots

T0 = int(datetime(2026, 12, 21, 0, tzinfo=timezone.utc).timestamp())


def _d(n=40):
    h = {"time": [T0 + 3600 * i for i in range(1, 13)]}
    for m in range(n):
        key = "snowfall" if m == 0 else f"snowfall_member{m:02d}"
        h[key] = [0.0] * 12
        h[key][3] = m * 0.1          # member m: m mm... m*0.1 cm in the hour ending 04Z
        h[key][10] = None            # a missing step is skipped, never filled
    return {"hourly": h}


def test_dots_are_real_member_totals():
    c = dots.build(_d(), datetime(2026, 12, 21, 0, tzinfo=timezone.utc), datetime(2026, 12, 21, 12, tzinfo=timezone.utc), "tp-x")
    p = c["payload"]
    assert p["members"] == 40 and len(p["dots_m"]) == 20
    totals = {round(m * 0.1 / 100, 4) for m in range(40)}
    assert set(p["dots_m"]) <= totals                       # each dot is a member, never a blend
    assert p["dots_m"] == sorted(p["dots_m"])
    assert p["members_at_or_above"] == 14                   # members 26..39 reach 2.6 cm or more (line 2.54 cm)
    assert p["at_or_above"] == sum(1 for x in p["dots_m"] if x >= 0.0254) == 7


def test_band_shares_by_three_hour_window():
    p = dots.build(_d(), datetime(2026, 12, 21, 0, tzinfo=timezone.utc), datetime(2026, 12, 21, 12, tzinfo=timezone.utc), "tp-x")["payload"]
    assert p["band"] == [{"start_utc": "2026-12-21T03:00Z", "end_utc": "2026-12-21T06:00Z", "share": 0.975}]


def test_window_edges():
    p = dots.build(_d(), datetime(2026, 12, 21, 4, tzinfo=timezone.utc), datetime(2026, 12, 21, 12, tzinfo=timezone.utc), "tp-x")["payload"]
    assert p["band"] == [] and max(p["dots_m"]) == 0.0     # the hour ending 04Z is outside a window starting 04Z


def test_pooled_dots_give_each_ensemble_an_equal_share():
    """Step 3 C2: the trip card's 20 dots come from the three ensembles the trip number counts, 7/7/6."""
    mem = {"ecmwf": [i * 0.001 for i in range(51)], "canada": [0.03] * 21, "noaa": [0.0] * 31}
    d = dots.pooled(mem, 0.0254)
    assert len(d["dots_m"]) == 20 and d["families"] == ["noaa", "ecmwf", "canada"]
    assert d["dots_m"].count(0.0) >= 7                        # the American 7 are all zero
    assert d["dots_m"].count(0.03) == 6                       # the Canadian 6
    assert set(d["dots_m"]) <= {round(i * 0.001, 4) for i in range(51)} | {0.03}
    assert d["at_or_above"] == 6 + sum(1 for x in d["dots_m"] if 0.0254 <= x < 0.03 or (x > 0.03))
    assert dots.pooled({}, 0.0254) is None
    two = dots.pooled({"ecmwf": [0.01] * 51, "canada": [0.05] * 21}, 0.0254)
    assert two["at_or_above"] == 10 and two["families"] == ["ecmwf", "canada"]


def test_band_pooled_three_ensembles_equal_shares_and_earliest_start():
    """Step 3 C2: the start-time band counts the three ensembles one equal share each; the earliest reasonable start
    is when 1 future in 10 has snow falling; a 6-hour block covers both its 3-hour slots, never split."""
    b3 = [["2026-12-22T00:00Z", "2026-12-22T03:00Z"], ["2026-12-22T03:00Z", "2026-12-22T06:00Z"],
          ["2026-12-22T06:00Z", "2026-12-22T09:00Z"]]
    timing = {
        "noaa": {"blocks": b3, "n": 2, "falling": {"a": [], "b": []}},               # no snow
        "ecmwf": {"blocks": b3, "n": 2, "falling": {"a": [0, 1], "b": [2]}},          # snow starts 00Z and 06Z
        "canada": {"blocks": [["2026-12-22T00:00Z", "2026-12-22T06:00Z"], ["2026-12-22T06:00Z", "2026-12-22T12:00Z"]],
                   "n": 1, "falling": {"c": [1]}},                                    # a 6-hour block from 06Z
    }
    d = dots.band_pooled(timing)
    assert d["families"] == ["noaa", "ecmwf", "canada"]
    assert d["snow_share"] == pytest.approx(1 / 6 + 1 / 6 + 1 / 3, abs=1e-3)
    sh = {x["start_utc"][11:16]: x["share"] for x in d["band"]}
    assert sh == {"00:00": pytest.approx(1 / 6, abs=1e-3), "03:00": pytest.approx(1 / 6, abs=1e-3),
                  "06:00": pytest.approx(1 / 2, abs=1e-3), "09:00": pytest.approx(1 / 3, abs=1e-3)}
    assert d["earliest_utc"] == "2026-12-22T00:00Z"            # 1/6 of futures start at 00Z (>= 10%)
    assert d["likely_utc"] == "2026-12-22T06:00Z"              # half of all futures have started by 06Z
    assert dots.band_pooled({"noaa": {"blocks": b3, "n": 0, "falling": {}}}) is None


def _timing(falling, mm, n):
    blocks = [[f"2026-12-20T{h:02d}:00:00Z", f"2026-12-20T{h + 6:02d}:00:00Z"] for h in (0, 6, 12)]
    return {"blocks": blocks, "falling": falling, "mm": mm, "n": n}


def test_the_inch_is_timed_by_the_snow_that_makes_it_not_the_first_flurry():
    """Review N1: the first flurry came a median of 6 hours before the inch."""
    t = {"ecmwf": _timing({"a": [0, 2], "b": [0, 1]}, {"a": [2.0, 30.0], "b": [2.0, 26.0]}, 2)}
    assert dots.band_pooled(t)["likely_utc"] == "2026-12-20T00:00Z"                   # the flurry
    got = dots.inch_pooled(t, datetime(2026, 12, 19, tzinfo=timezone.utc))
    assert got["likely_utc"] == "2026-12-20T12:00Z" and got["fallen"] == 0.0 and got["ahead"]["snow"] == 1.0
    later = dots.inch_pooled(t, datetime(2026, 12, 20, 13, tzinfo=timezone.utc))               # b's inch is down, a's block still runs
    assert later["fallen"] == 0.5 and later["ahead"]["snow"] == 0.5
    half = {"ecmwf": _timing({"a": [0], "b": [], "c": []}, {"a": [30.0], "b": [], "c": []}, 3)}
    assert dots.inch_pooled(half, datetime(2026, 12, 19, tzinfo=timezone.utc))["likely_utc"] is None
    old = {"ecmwf": {k: v for k, v in t["ecmwf"].items() if k != "mm"}}               # a record from before the amounts
    assert dots.inch_pooled(old, datetime(2026, 12, 19, tzinfo=timezone.utc)) is None
