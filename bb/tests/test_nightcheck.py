"""The 9:45 pm check (level 4.1 segment 5, JC-102): x_obs exactly as the backtest, and the
INIT_ERROR_PERSIST shadow with the fitted tau and the 1.5 F cap."""

import math
from datetime import date

import pytest

from bb import btecall, btfit, nightcheck

DAY = date(2026, 1, 23)


def row(t, k):
    return {"valid_utc": t, "t2m_k": k}


def test_obs_low_window_is_1800_to_2134_local():
    rows = [row("2026-01-23T22:51:00Z", 276.0),      # 17:51 EST: before the window
            row("2026-01-23T23:51:00Z", 275.0),      # 18:51
            row("2026-01-24T02:34:00Z", 274.5),      # 21:34: inside (inclusive)
            row("2026-01-24T02:51:00Z", 270.0),      # 21:51: after
            row("2026-01-24T01:00:00Z", None)]
    assert nightcheck.obs_low(rows, DAY) == 274.5
    assert nightcheck.obs_low([], DAY) is None


def test_obs_low_matches_the_backtest_feature():
    inp = btecall.Inputs()
    # the backtest's own x_obs source for the golden night, from the climo rows
    want = btfit.obs_so_far(dates=[DAY])[DAY.isoformat()]
    assert want == inp.raw.obs[DAY.isoformat()]
    from bb import climo
    ccfg = climo.config.load("climo")
    n = climo.nights(climo.load_winter(2026, ccfg), ccfg)[DAY]
    rows = [{"valid_utc": climo._t(r).strftime("%Y-%m-%dT%H:%M:%SZ"), "t2m_k": r["t2m_k"]} for r in n["rows"]]
    assert nightcheck.obs_low(rows, DAY) == pytest.approx(want)


def test_tau_is_the_fitted_12_hours():
    assert nightcheck.tau_h() == 12.0


NBM = [{"field": "tmp_mean", "point": "krdu", "issuance": "21:34", "valid_utc": f"2026-01-24T{h:02d}:00Z",
        "value": 276.0 - 0.5 * (h - 2)} for h in range(2, 12)]   # 21:00 EST = 02Z


def test_e_now_and_corrected_curve():
    e = nightcheck.e_now([row("2026-01-24T02:05:00Z", 275.0)], NBM, DAY)
    assert e == pytest.approx(-1.0)
    c = nightcheck.corrected(NBM, DAY, e, tau=12.0, cap_k=0.833333)
    assert c["applied_k"] == pytest.approx(-0.83) and c["capped"] and c["counted"] is False
    first = c["curve"][0]
    assert first["corrected_k"] == pytest.approx(round(first["nbm_k"] - 0.833333 * math.exp(-1 / 12), 2))
    assert len(c["curve"]) == 9 and c["corrected_low_k"] < c["nbm_low_k"]


def test_e_now_needs_a_report_near_2100_and_the_2134_run():
    assert nightcheck.e_now([row("2026-01-24T02:40:00Z", 275.0)], NBM, DAY) is None
    assert nightcheck.e_now([row("2026-01-24T02:05:00Z", 275.0)], [dict(r, issuance="16:22") for r in NBM], DAY) is None
