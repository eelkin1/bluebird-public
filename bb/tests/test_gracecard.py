"""bb.gracecard"""

import csv

import pytest

from bb import btecall, btfit, config, gracecard, safety


@pytest.fixture(scope="module")
def inp():
    return btecall.Inputs()


def committed(variant="A", cp="s"):
    p = config.ROOT / "data" / "backtest" / "fit" / "predictions.csv"
    return {(r["night"], r["issuance"]): float(r["p"]) for r in csv.DictReader(open(p))
            if r["variant"] == variant and r["checkpoint"] == cp}


@pytest.mark.parametrize("iss", ["16:22", "21:34"])
def test_stored_rows_through_live_path_reproduce_committed_predictions(inp, iss):
    """F6-1: the fold's model, fed stored raw rows through the live function, gives the
    committed leave-one-winter-out prediction (unspread model A at S), at both issuances.
    21:34 runs on the 12Z GEFS and qmd, as scored (prereg 2.3 section 3)."""
    cfg = config.load("backtest")
    names = btfit.inputs("A", iss)
    train = btfit.usable([r for r in btfit.table(cfg) if r["issuance"] == iss], names, "s")
    models = btfit.lowo_models(train, names, "s", cfg)
    want = committed()
    checked = 0
    for night in ("2021-01-15", "2023-02-02", "2025-01-19", "2026-01-28"):
        w = int(night[:4])
        if (night, iss) not in want:
            continue
        p = gracecard.live_q(models[w], inp.raw.nbm, inp.raw.ens, inp.raw.obs, inp.nights, night, iss, spread=False)
        assert p == pytest.approx(want[(night, iss)], abs=1e-4), night
        checked += 1
    assert checked >= 3


def test_model_b_live_path_reproduces_committed_predictions(inp):
    """"""
    cfg = config.load("backtest")
    names = btfit.inputs("B", "16:22")
    train = btfit.usable([r for r in btfit.table(cfg) if r["issuance"] == "16:22"], names, "s")
    models = btfit.lowo_models(train, names, "s", cfg)
    want = committed("B")
    checked = 0
    for night in ("2021-01-15", "2023-02-02", "2025-01-19", "2026-01-28"):
        if (night, "16:22") not in want:
            continue
        p = gracecard.live_q(models[int(night[:4])], inp.raw.nbm, inp.raw.ens, inp.raw.obs, inp.nights,
                             night, "16:22", spread=False, variant="B")
        assert p == pytest.approx(want[(night, "16:22")], abs=1e-4), night
        checked += 1
    assert checked >= 3


def test_model_b_is_none_without_ecmwf(inp):
    night = "2025-01-19"
    gefs_only = [r for r in inp.raw.ens if r["source"] != "ecmwf"]
    cfg = config.load("backtest")
    names = btfit.inputs("B", "16:22")
    train = btfit.usable([r for r in btfit.table(cfg) if r["issuance"] == "16:22"], names, "s")
    m = btfit.lowo_models(train, names, "s", cfg)[2025]
    assert gracecard.live_q(m, inp.raw.nbm, gefs_only, inp.raw.obs, inp.nights, night, "16:22",
                            spread=False, variant="B") is None


def test_shipped_variants_from_config():
    assert btfit.shipped_variants() == ["S", "B", "A"]
    assert btfit.shipped_variants({"fit": {"shipped": "A"}}) == ["A"]


def test_night_numbers_and_card():
    coef = {"a": 0.46, "b": 1.47, "delta_h": 0}
    nums = gracecard.night_numbers(0.7, 0.9, {"p_ice_001in": 0.2, "warnings": [], "programmed": False}, coef)
    assert nums["dominant"] == "cold" and 0.85 < nums["number_a"] < 0.9
    assert nums["number_b"] == pytest.approx(0.4 * 0.2)
    card = gracecard.card_payload("Tonight", 1, nums, 0.05, 0.34)
    assert card["number_a_pct"] == round(100 * nums["number_a"]) and card["split_pct"]["ice"] == 20
    assert card["number_b_pct"] == 8 and card["number_b_line"] is None      # step 2 L1 0.4: a percent, no "1 in X"
    text = safety.push_text("Tonight", card["number_a_pct"], "Cold path leads.")
    assert text.startswith("FORECAST:")


def test_programmed_night_forces_a():
    nums = gracecard.night_numbers(0.1, 0.1, {"programmed": True}, {"a": 0.46, "b": 1.47})
    assert nums["number_a"] == 1.0 and nums["dominant"] == "programmed"


def test_b_capped_by_one_minus_a_and_running_max():
    coef = {"a": 0.46, "b": 1.47}
    nums = gracecard.night_numbers(0.95, 1.0, {"warnings": []}, coef)
    assert nums["number_a"] + nums["number_b"] <= 1.0 + 1e-12
    dip = gracecard.night_numbers(0.8, 0.7, {"warnings": []}, coef)          # q falls later: no B
    assert dip["number_b"] == 0.0


def test_centred_sensitivity_and_identity():
    assert gracecard.sensitivity_per_k(0.2, 0.4, gracecard.IDENTITY) == pytest.approx(0.1)
    assert gracecard.cold_path(0.003, gracecard.IDENTITY) == 0.003


def test_no_late_call_number_means_no_late_call_label():
    """"""
    coef = {"a": 0.46, "b": 1.47, "delta_h": 0}
    nums = gracecard.night_numbers(0.7, 0.9, {"p_ice_001in": 0.2, "warnings": [], "programmed": False}, coef)
    nums["number_b"] = None
    card = gracecard.card_payload("Thu 7 Jan", 3, nums, 0.05, 0.34)
    assert card["number_b_pct"] is None
    assert card["number_b_title"] is None and card["number_b_note"] is None and card["number_b_line"] is None


def test_a_real_zero_late_call_keeps_its_line():
    coef = {"a": 0.46, "b": 1.47, "delta_h": 0}
    nums = gracecard.night_numbers(0.8, 0.7, {"warnings": []}, coef)
    assert nums["number_b"] == 0.0
    card = gracecard.card_payload("Tonight", 1, nums, 0.05, 0.34)
    assert card["number_b_pct"] == 0 and card["number_b_line"] is None
    assert card["number_b_title"]
