"""Level 4.4a segment 7: GEFS members' joint odds of any rain and the dry-window finder."""

from __future__ import annotations

from datetime import datetime, timezone

from bb import drywin, raincli

INIT = datetime(2026, 12, 14, 0, tzinfo=timezone.utc)
WET = 0.000254
# three members, buckets ending f012..f030 (6-hour); m3 is dry throughout
BB = {"12": {"m1": 0.0, "m2": 0.0, "m3": 0.0},
      "18": {"m1": 0.002, "m2": 0.0, "m3": 0.0},
      "24": {"m1": 0.001, "m2": 0.003, "m3": 0.0},
      "30": {"m1": 0.0, "m2": 0.0001, "m3": 0.0}}


def test_any_rain_is_joint_not_per_bucket():
    assert drywin.any_rain(BB, [12, 18, 24, 30], WET) == (2, 3)
    assert drywin.any_rain(BB, [30], WET) == (0, 3)          # 0.1 mm in m2 is not measurable


def test_find_ranks_dry_runs_and_keeps_native_buckets():
    nbm = [{"start_utc": "2026-12-14T06:00:00Z", "end_utc": "2026-12-14T12:00:00Z", "pop": 0.05},
           {"start_utc": "2026-12-14T12:00:00Z", "end_utc": "2026-12-14T18:00:00Z", "pop": 0.6}]
    rows = drywin.find(BB, INIT, 6, WET, nbm=nbm)
    assert [r["start_utc"] for r in rows[:2]] == ["2026-12-14T06:00:00Z", "2026-12-15T00:00:00Z"]
    assert rows[0]["p_dry"] == 1.0 and rows[0]["nbm_rain_floor"] == 0.05
    two = drywin.find(BB, INIT, 7, WET)                     # 7 h needs two whole buckets
    assert two[0]["end_utc"] != two[0]["start_utc"] and two[0]["members"] == 3
    assert all(r["p_dry"] <= two[0]["p_dry"] for r in two)


def test_find_skips_holes():
    holed = {k: v for k, v in BB.items() if k != "18"}
    assert all(not (r["start_utc"] == "2026-12-14T06:00:00Z" and r["end_utc"] == "2026-12-14T18:00:00Z")
               for r in drywin.find(holed, INIT, 12, WET, show=10))


def test_members_in_bb_rain():
    def pull(lat, lon, start, end, now, liquid=False):
        assert liquid
        return {"init_utc": "2026-12-14T00:00:00Z", "used_start_utc": "2026-12-14T06:00:00Z",
                "used_end_utc": "2026-12-15T06:00:00Z", "by_bucket_m": BB, "totals_m": {}}, []
    pl = {"lat": 42.36, "lon": -71.0, "tz": "America/New_York"}
    m, gaps = raincli.members(pl, INIT, INIT, INIT, 6, [], pull)
    assert (m["members_wet"], m["members"], gaps) == (2, 3, [])
    text = "\n".join(raincli.member_lines({"members": m, "tz": "America/New_York"}))
    assert "2 of 3 get measurable precipitation" in text and "3 of 3" in text      # top dry block: all dry
