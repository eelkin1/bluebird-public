"""bb.tripnbm: the NBM day 1-3 replay plan, field matching and the day reduction (level 2.6)."""

from datetime import date, datetime, timezone

from bb import grib, tripnbm

D = date(2025, 1, 20)
C = datetime(2025, 1, 20, 6, tzinfo=timezone.utc)


def test_day_hours_are_06z_blocks_from_the_06z_run():
    assert tripnbm.day_hours(1, C, D) == [6, 12, 18, 24]
    assert tripnbm.day_hours(3, C, D) == [54, 60, 66, 72]
    # the 00Z fallback shifts every hour by 6
    assert tripnbm.day_hours(1, C.replace(hour=0), D) == [12, 18, 24, 30]


CYC = {"core": C, "qmd": C.replace(hour=0)}


def test_plan_labels_match_nbm_idx_wording():
    jobs = tripnbm.plan(D, CYC)
    fore = {(j["key"], j["kind"], j["f"]): j["forecast"] for j in jobs}
    assert fore[((2, "snow_lo"), "core", 36)] == "30-36 hour acc fcst"
    assert fore[((1, "ice_hi"), "core", 6)] == "0-6 hour acc fcst"
    assert fore[((1, "gust"), "qmd", 30)] == "6-30 hour max fcst"            # 06Z-06Z from the 00Z run
    assert fore[((4, "gust"), "qmd", 102)] == "78-102 hour max fcst"
    assert fore[((1, "rain"), "qmd", 18)] == "6-18 hour acc fcst" and fore[((1, "rain"), "qmd", 30)] == "18-30 hour acc fcst"
    assert fore[((2, "cold_det"), "qmd", 42)] == "24-42 hour min fcst"
    assert fore[((2, "cold_sd"), "qmd", 42)] == "24-42 hour StdDev fcst"
    assert not any(j["key"] == (1, "cold_det") for j in jobs)          # day 1's window has begun
    assert max(j["f"] for j in jobs if j["kind"] == "core") <= 54      # core probabilities end at 54 h
    assert max(j["key"][0] for j in jobs) == 10


def test_qmd_comes_from_the_run_usable_at_712():
    first = tripnbm.cycles_for(D)[0]
    assert first["core"].hour == 6 and first["qmd"].hour == 0           # S6: qmd needs 7.6 h


IDX = ("1:0:d=2025012006:ASNOW:surface:30-36 hour acc fcst:prob >0.0254:prob fcst 255/255\n"
       "2:100:d=2025012006:ASNOW:surface:30-36 hour acc fcst:\n"
       "3:200:d=2025012006:TMP:2 m above ground:18-36 hour min fcst:\n"
       "4:300:d=2025012006:TMP:2 m above ground:18-36 hour min fcst:10% level\n")


def test_match_takes_the_exact_threshold_and_the_bare_field():
    ent = grib.parse_idx(IDX)
    j = {"var": "ASNOW", "level": "surface", "forecast": "30-36 hour acc fcst", "extra": "prob >0.0254"}
    assert tripnbm._match(ent, j).num == 1
    j = {"var": "TMP", "level": "2 m above ground", "forecast": "18-36 hour min fcst", "extra": ""}
    assert tripnbm._match(ent, j).num == 3


def test_reduce_takes_the_largest_block_and_drops_partial_days():
    got = []
    for f, v in zip((6, 12, 18, 24), (5.0, 40.0, 10.0, 0.0)):
        got.append(({"key": (1, "snow_lo")}, {"krdu": v}))
    got.append(({"key": (3, "ice")}, {"krdu": 30.0}))                   # one block only: unavailable
    got.append(({"key": (2, "cold_det")}, {"krdu": 263.706}))
    got.append(({"key": (2, "cold_sd")}, {"krdu": 2.0}))
    rows = {(r["day"], r["hazard"]): r["p"] for r in tripnbm.reduce(D, CYC, got)}
    assert rows == {(1, "snow_lo"): 0.4, (2, "cold"): 0.5}


def test_cold_probability_is_normal_and_floored_spread():
    assert abs(tripnbm.p_cold(263.706 - 2.0, 2.0, 263.706) - 0.8413) < 1e-3
    assert tripnbm.p_cold(270.0, 0.0, 263.706) < 1e-6                    # spread floored at 0.5 K


def test_rain_is_the_larger_12h_block():
    got = [({"key": (4, "rain")}, {"krdu": 3.0}), ({"key": (4, "rain")}, {"krdu": 9.0})]
    r = tripnbm.reduce(D, CYC, got)[0]
    assert r["hazard"] == "rain" and r["p"] == 0.09 and r["cycle"] == "core 20250120T06Z qmd 20250120T00Z"


def test_threshold_printed_at_full_precision_still_matches():
    assert tripnbm._same_extra("prob >21.0922:prob fcst 255/255", "prob >21")
    assert tripnbm._same_extra("prob >50.8:prob fcst 255/255", "prob >50.8")
    assert not tripnbm._same_extra("prob >17.4911:prob fcst 255/255", "prob >21")
    assert not tripnbm._same_extra("prob <21:prob fcst 255/255", "prob >21")
