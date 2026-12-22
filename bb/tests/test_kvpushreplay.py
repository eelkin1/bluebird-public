"""bb.kvpushreplay: tonight's number and the swap rule against grace labels (level 2.6)."""

from bb import kvpushreplay as k


def test_score_counts_right_and_wrong_swaps_and_tonight_bands():
    lab = {"2025-01-10": 0, "2025-01-11": 0, "2025-01-12": 1, "2025-01-13": 1}
    t = {"2025-01-10": 0.1, "2025-01-11": 0.9}
    ld = {("2025-01-11", 2): 0.10, ("2025-01-12", 3): 0.60, ("2025-01-13", 4): 0.65}
    r = k.score(lab, t, ld, 0.20, 2, 4)
    assert r["under_20"] == {"nights": 1, "graced": 0} and r["over_80"] == {"nights": 1, "graced": 0}
    assert r["tonight_brier"] == round((0.01 + 0.81) / 2, 4)
    assert r["swap"]["right"] == 2 and r["swap"]["wrong"] == 0
    assert r["swap"]["no_difference"] == 0
    assert r["swap"]["distinct_pairs"] == {"right": 2, "wrong": 0, "same": 0}
