"""bb.vsapp2: shift picking and stability helpers (prereg 2.4 amendment 3)."""

from bb import vsapp2


def test_flips():
    assert vsapp2.flips([True, True, False, True]) == 2
    assert vsapp2.flips([False] * 5) == 0


def test_shift_picking_scores_hits_regret_and_totals():
    wk = [{"night": f"2025-01-{d:02d}", "season": "2025", "y": y, "bb": b, "app_cold": a}
          for d, y, b, a in ((8, 1, 0.9, -30), (9, 0, 0.8, -31), (10, 1, 0.7, -40), (11, 0, 0.1, -29))]
    out = vsapp2.shift_picking({"w": wk})
    w = out["detail"][0]
    assert w["bb"] == 1 and w["app_cold"] == 1 and w["best"] == 2   # bb picks 8, 9; app the coldest lows, 11 then 8
    assert out["regret_bb"] == 1.0
    assert out["season_totals"]["2025"]["random_cold"] == 1.0
