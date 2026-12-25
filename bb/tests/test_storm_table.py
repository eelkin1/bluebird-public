"""V7 The Storm Table: the tracker, the ways a storm could go, and the past-storm test. Made-up storms, no network."""

import json

import numpy as np
import pytest

from bb import stormbt, stormcamps, stormland, stormtable, stormtrack

LATS = np.arange(60, 19.9, -0.5)
LONS = np.arange(-100, -39.9, 0.5)
T = stormtrack.cfg()["track"]


def field(*lows):
    p = np.full((len(LATS), len(LONS)), 101500.0)
    for la, lo, deep in lows:
        p -= deep * np.exp(-(stormtrack.km(la, lo, LATS[:, None], LONS[None, :]) / 450.0) ** 2)
    return p.astype(np.float32)


def test_centre_is_found_where_it_is():
    got = stormtrack.centres(field((40.2, -70.3, 3000)), LATS, LONS, T)
    assert len(got) == 1 and abs(got[0][0] - 40.2) < 0.2 and abs(got[0][1] + 70.3) < 0.2


def test_a_dimple_is_not_a_storm():
    assert stormtrack.centres(field((40, -70, 150)), LATS, LONS, T) == []


def test_two_storms_keep_their_own_tracks():
    by = {h: stormtrack.centres(field((34 + h / 6, -76 + h / 6, 3000), (52, -90 + h / 6, 3000)), LATS, LONS, T) for h in range(6, 49, 6)}
    ks = stormtrack.link(by, T, 6)
    assert len(ks) == 2 and all(len(k) == 8 for k in ks)
    assert sorted(round(k[-1][1]) for k in ks) == [42, 52]


def test_a_gap_in_the_steps_ends_a_track():
    one = lambda h: [(40.0, -70.0 + h / 10, 99000.0, 900.0)]
    ks = stormtrack.link({6: one(6), 12: one(12), 18: one(18), 24: one(24), 36: one(36)}, T, 6)
    assert [k[-1][0] for k in ks] == [24]


def line(side_km, hour, lat=40.0, lon=-83.0):
    """A storm heading due north, `side_km` east of the place, abreast of it at `hour`."""
    dx = side_km / 111.2 / np.cos(np.radians(lat))
    return [(h, lat + (h - hour) * 0.5, lon + dx, 98500.0) for h in range(int(hour) - 24, int(hour) + 25, 6)]


def test_side_and_time_of_a_pass():
    p = stormcamps.passing(line(200, 60), 40.0, -83.0)
    assert p["side"] == pytest.approx(200, abs=3) and p["h"] == 60
    assert stormcamps.passing(line(-200, 60), 40.0, -83.0)["side"] == pytest.approx(-200, abs=3)


def pulled(groups, n=20):
    rng = np.random.default_rng(3)
    fams = {}
    for f in ("ecmwf", "gefs"):
        ms, i = {}, 0
        for side, hour, share in groups:
            for _ in range(round(share * n)):
                ms[f"m{i:02d}"] = [line(side + rng.normal(0, 15), hour)] if side is not None else []
                i += 1
        fams[f] = {"init_utc": "2026-12-23T12:00:00Z", "members": ms}
    return {"lat": 40.0, "lon": -83.0, "families": fams}


def test_planted_ways_come_back_with_their_odds():
    (s,) = stormcamps.storms(pulled([(50, 60, 0.5), (500, 60, 0.3), (None, 0, 0.2)]))
    ways = stormcamps.camps(s)["camps"]
    assert [q["pct"] for q in ways] == [50, 30, 20] and ways[-1]["away"]
    assert ways[0]["side_km"] < ways[1]["side_km"]


def test_a_storm_only_one_centre_has_a_say_in_is_an_early_look():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 23, 13, tzinfo=timezone.utc)
    p = pulled([(50, 60, 1.0)])
    assert [s["early"] for s in stormtable.ahead(p, now)] == [False]
    for f in set(p["families"]) - {"gefs"}:                               # their runs stop before it is past
        p["families"][f]["members"] = {m: [[q for q in t if q[0] <= 54] for t in ts] for m, ts in p["families"][f]["members"].items()}
    assert [s["early"] for s in stormtable.ahead(p, now)] == [True]
    assert [s["early"] for s in stormtable.ahead(p | {"families": {"gefs": p["families"]["gefs"]}}, now)] == [True]


def test_same_path_at_two_times_is_two_ways():
    (s,) = stormcamps.storms(pulled([(100, 54, 0.5), (100, 72, 0.5)]))
    assert sorted(round(q["hour"]) for q in stormcamps.camps(s)["camps"]) == [54, 72]


def test_each_centre_has_one_vote():
    p = pulled([(50, 60, 1.0)])
    p["families"]["gefs"]["members"] = {f"g{i}": [line(600, 60)] for i in range(5)}
    (s,) = stormcamps.storms(p)
    assert [q["pct"] for q in stormcamps.camps(s)["camps"]] == [50, 50]


def test_quiet_weather_has_no_storm():
    assert stormcamps.storms(pulled([(None, 0, 1.0)])) == []


def test_runs_that_began_at_different_times_share_a_clock():
    p = pulled([(50, 60, 1.0)])
    p["families"]["gefs"]["init_utc"] = "2026-12-23T18:00:00Z"          # its hour 60 is six hours later
    (s,) = stormcamps.storms(p)
    assert {round(q["h"]) for q in s["members"].values()} == {60, 66}


def test_percents_add_to_100():
    assert stormcamps.whole([1, 1, 1]) == [34, 33, 33] and sum(stormcamps.whole([0.123, 0.456, 0.421])) == 100


def test_the_flat_map_keeps_distance_and_comes_back():
    x, y = stormland.project(40.02, -71.06, 40.9, -69.3)
    assert np.hypot(x, y) == pytest.approx(float(stormtrack.km(40.02, -71.06, 40.9, -69.3)), rel=1e-3)
    la, lo = stormland.unproject(x, y, 40.9, -69.3)
    assert (la, lo) == pytest.approx((40.02, -71.06))


def test_what_happened_goes_to_the_nearest_way():
    (s,) = stormcamps.storms(pulled([(50, 60, 0.5), (500, 60, 0.3), (None, 0, 0.2)]))
    ways = stormcamps.camps(s)["camps"]
    see = lambda side: [stormcamps.passing(line(side, 60), 40.0, -83.0)]
    assert stormbt.happened(s, ways, see(90))[0] == 0 and stormbt.happened(s, ways, see(450))[0] == 1
    assert stormbt.happened(s, ways, [])[0] == 2                         # no storm: the way that says so
    assert stormbt.happened(s, ways[:2], [])[0] is None                  # or a miss of them all


def test_the_score_knows_honest_odds_from_overconfident_ones():
    rng = np.random.default_rng(5)
    honest = [{"run": str(i // 2), "shares": [0.7, 0.3], "way": int(rng.random() > 0.7), "outside": False} for i in range(400)]
    bold = [r | {"way": int(rng.random() > 0.4)} for r in honest]
    a, b = stormbt.score(honest), stormbt.score(bold)
    assert a["gain_range"][1] < 0 and a["bands"][3]["happened"] == pytest.approx(0.7, abs=0.07)
    assert b["gain_vs_equal"] > 0 and b["bands"][3]["happened"] == pytest.approx(0.4, abs=0.07)


def test_a_many_range_answer_is_cut_by_what_each_part_says():
    from bb import stormtrack as K
    msg = lambda n: b"GRIB" + bytes([n]) * 6 + b"\r\n7777"
    part = lambda a, n: b"\r\n--X\r\nContent-Type: application/grib\r\nContent-Range: bytes %d-%d/999\r\n\r\n" % (a, a + 15) + msg(n)
    body = part(100, 1) + part(300, 2) + part(500, 3)[:-4] + b"\r\n--X--\r\n"
    assert K.parts(body, {100: ("a", 6), 300: ("b", 6), 500: ("c", 6), 700: ("d", 6)}) == {("a", 6): msg(1), ("b", 6): msg(2)}, "a cut-off part is asked for again"


def test_many_ranges_go_only_to_the_host_that_answers_them():
    from bb import grib, stormtrack as K
    asked = []
    job = lambda host, i: (f"pf{i:02d}", 6, host + "x.grib2", grib.IdxEntry(0, i * 100, i * 100 + 9, "", "msl", "sfc", "6", ""))
    c = {"sources": {"ecmwf": {"together": {"host": "https://data.ecmwf.int/", "ranges": 2, "at_once": 2}}}}
    K.together([job("https://data.ecmwf.int/", i) for i in range(5)] + [job("https://elsewhere/", 9)], c, lambda u, r: asked.append((u, r)) or b"", bytes)
    assert sorted(r.count(",") + 1 for _, r in asked) == [1, 2, 2] and {u for u, _ in asked} == {"https://data.ecmwf.int/x.grib2"}


def test_the_page_is_told_what_the_test_on_past_storms_found(tmp_path):
    assert stormtable.tested(tmp_path) is None
    (tmp_path / "reports").mkdir()
    b = [{"band": [0, 0.2], "n": 100, "said": 0.102, "happened": 0.072}, {"band": [0.2, 0.35], "n": 100, "said": 0.27, "happened": 0.36},
         {"band": [0.35, 0.5], "n": 100, "said": 0.43, "happened": 0.34}, {"band": [0.5, 1.01], "n": 100, "said": 0.677, "happened": 0.713}]
    (tmp_path / "reports/stormcamps.json").write_text(json.dumps({"all": {"storms": 192, "bands": b}}))
    got = stormtable.tested(tmp_path)
    assert got["likely"] == {"said": 68, "happened": 71} and got["unlikely"] == {"said": 10, "happened": 7} and got["storms"] == 192
    assert got["middle"] == {"from": 20, "to": 50, "happened": 35, "flat": True}, "the half that went badly is told too (review B1)"


def _storm(sides, hours, away=0):
    ms = {("gefs", f"m{i:02d}"): {"side": a, "km": abs(a), "h": h, "pa": 990.0, "track": [(t, 40.0, -70.0, 990.0) for t in range(36, 109, 6)]} for i, (a, h) in enumerate(zip(sides, hours))}
    gone = [("gefs", f"a{i}") for i in range(away)]
    return {"members": ms, "away": gone, "w": {m: 1 / (len(ms) + away) for m in [*ms, *gone]}}


def test_never_more_than_four_ways_counting_the_one_that_stays_away():
    side = [(-900, -300, 300, 900)[i % 4] + i for i in range(40)]
    hour = [60.0 + i % 4 * 12 for i in range(40)]
    assert len(stormcamps.camps(_storm(side, hour))["camps"]) == 4
    got = stormcamps.camps(_storm(side, hour, away=8))
    assert len(got["camps"]) == 4 and got["camps"][-1]["away"] and got["far"] is None


def test_a_few_runs_that_never_come_near_are_a_line_not_a_way():
    """Review B2: it was a way of its own at 1%."""
    side, hour = [(-300, 300)[i % 2] + i for i in range(40)], [60.0] * 40
    got = stormcamps.camps(_storm(side, hour, away=3))
    assert len(got["camps"]) == 2 and not any(q.get("away") for q in got["camps"]) and len(got["far"]["members"]) == 3
    said = [q["pct"] for q in got["camps"]] + [got["far"]["pct"]]
    assert sum(said) == 100 and all(p % 5 == 0 for p in said)


def test_the_number_of_ways_stays_while_it_is_nearly_as_good():
    """Review B2: from one update to the next the number changed in 10 of 15 storms."""
    rng = np.random.default_rng(3)
    side, hour = list(rng.normal(0, 300, 60)), list(60 + rng.normal(0, 9, 60))       # one smooth cloud: every number is about as good
    s, c = _storm(side, hour), stormtrack.cfg()["camps"]
    free = stormcamps.camps(s)
    near = [k for k, v in free["tried"].items() if v >= max(free["tried"].values()) - c["keep_within"]]
    assert len(near) > 1, free["tried"]
    for k in near:
        x = np.quantile(side, (np.arange(k) + 0.5) / k)
        got = stormcamps.camps(s, [[a, 60.0] for a in x])
        assert len(got["camps"]) in near and (len(got["camps"]) == k or k not in got["tried"] or got["tried"][k] < max(got["tried"].values()) - c["keep_within"])
    clear = _storm([(-600, 0, 600)[i % 3] + i / 10 for i in range(60)], [60.0] * 60)
    assert len(stormcamps.camps(clear, [[-300.0, 60.0], [300.0, 60.0]])["camps"]) == 3, "a clear change is still made"


def test_today_points_only_to_a_storm_that_matters_here():
    w = {("gefs", f"gep{i:02d}"): 0.1 for i in range(1, 11)}
    k = [stormtable.same(*m) for m in w]
    dry = {"rain": {m: 0.0 for m in k}, "gust": {m: 5.0 for m in k}}
    assert stormtable.matters(w, dry) is False and stormtable.matters(w, None) is None
    assert stormtable.matters(w, dry | {"rain": {m: 0.01 * (i < 2) for i, m in enumerate(k)}}) is True
    assert stormtable.matters(w, dry | {"gust": {m: 20.0 if i < 1 else 5.0 for i, m in enumerate(k)}}) is False

def _members(rows):
    """{member: tracks} of one centre: rows of [(side km, hour of the pass), ...]."""
    return {"lat": 40.0, "lon": -83.0, "gaps": [], "families": {"gefs": {"init_utc": "2027-01-01T00:00:00Z", "members": {f"gep{i:02d}": [line(*q) for q in r] for i, r in enumerate(rows)}}}}


def test_one_low_belongs_to_one_storm():
    both = stormcamps.storms(_members([[(100, 60), (150, 120)]] * 6 + [[(100, 60)]] * 4))
    assert [round(s["hour"]) for s in both] == [60, 120] and [round(s["share"], 1) for s in both] == [1.0, 0.6]
    ids = [{id(p["track"]) for p in s["members"].values()} for s in both]
    assert not ids[0] & ids[1] and len(both[1]["away"]) == 4
    # half the runs bring one storm 36 hours later than the rest: still one storm each, never the same low twice
    for s in (got := stormcamps.storms(_members([[(100, 60)]] * 5 + [[(100, 96)]] * 5))):
        assert s["share"] >= 0.4
    held = [id(p["track"]) for s in got for p in s["members"].values()]
    assert len(held) == len(set(held))


def test_a_storm_kept_as_one_group_has_no_ways():
    (s,) = stormcamps.storms(pulled([(50, 60, 0.5), (500, 60, 0.3), (None, 0, 0.2)]))
    got = stormcamps.camps(s, most=1)
    assert len(got["camps"]) == 1 and got["far"]["members"] and "middle" in got["camps"][0]


def test_the_run_drawn_keeps_to_the_middle_all_along_not_only_as_it_passes():
    """"""
    line = lambda lean, start=0: {"h": 24, "track": [(h, 40 + h * 0.1, -70.0 + lean * (h - 24) / 24, 98000.0) for h in range(start, 49, 6)]}       # noqa: E731
    runs = [line(0.2), line(3.0), line(-0.4), line(0.6), line(-1.0)]
    off = stormcamps.from_middle(runs, [1.0] * 5, 24)
    assert off.index(min(off)) == 0 and max(off) == off[1] > 100
    late = stormcamps.from_middle([line(0.2, start=24), *runs[2:]], [1.0] * 4, 24)          # it isn't there when the others already are
    assert late[0] > min(late)
    born = [line(k, start=18) for k in (0.2, 1.5, -1.5)] + [line(1.0)]                       # most begin here: beginning here is what this way does
    off = stormcamps.from_middle(born, [1.0] * 4, 24)
    assert off.index(min(off)) == 0
