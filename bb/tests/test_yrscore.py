"""Level 4.4a segment 8: the year-round scoring frame and T1 (synthetic values only)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from bb import yrscore

C = {"bootstrap": {"resamples": 200, "seed": 20261212, "range": 0.9},
     "lines": {"percentiles": [20, 80], "climo_years": [1995, 2023], "window_days": 7}}


def test_pinball_is_zero_on_a_point_mass_and_grows():
    assert yrscore.pinball({"10": 280.0, "50": 280.0, "90": 280.0}, 280.0) == 0
    assert yrscore.pinball({"10": 279.0, "50": 280.0, "90": 281.0}, 285.0) > \
        yrscore.pinball({"10": 279.0, "50": 280.0, "90": 281.0}, 281.0)


def test_wn3_vote_directions():
    hours = [(279.0, 280.0, 281.0)] * 23 + [(269.0, 270.0, 271.0)]       # one cold hour
    assert yrscore.wn3_vote(hours, "temp_min", "<", 272.0) > 0.9         # any hour below
    assert yrscore.wn3_vote(hours, "temp_max", "<", 272.0) < 0.01        # every hour below: no
    assert yrscore.wn3_vote(hours, "temp_max", ">", 278.0) > 0.9         # any hour above
    assert yrscore.wn3_vote(hours, "temp_min", ">", 278.0) < 0.01        # every hour above: no


def test_day_window_is_local_standard_time_all_year():
    assert yrscore.day_window(date(2024, 7, 4))[0] == datetime(2024, 7, 4, 5, tzinfo=timezone.utc)
    assert yrscore.day_window(date(2024, 1, 4))[1] == datetime(2024, 1, 5, 5, tzinfo=timezone.utc)


def test_wn3_hours_slice_the_day():
    rec = {"init": "2024-07-01T12Z", "hours": [1, 65], "p10": list(range(65)), "p50": list(range(65)),
           "p90": list(range(65))}
    hrs = yrscore.wn3_hours(rec, date(2024, 7, 2))
    # day 2 Jul 05Z..3 Jul 05Z = hours 17..41 after 1 Jul 12Z -> indices 16..40
    assert len(hrs) == 25 and hrs[0][1] == 16 and hrs[-1][1] == 40


def test_nbm_entry_picks_the_days_own_window():
    rec = {"by_station": {"KBOS": [
        {"kind": "temp_max", "start_utc": "2024-07-02T12:00:00Z", "end_utc": "2024-07-03T06:00:00Z", "pcts": {"50": 1}},
        {"kind": "temp_min", "start_utc": "2024-07-02T00:00:00Z", "end_utc": "2024-07-02T18:00:00Z", "pcts": {"50": 2}}]}}
    assert yrscore.nbm_entry(rec, "KBOS", date(2024, 7, 2), "temp_max")["pcts"] == {"50": 1}
    assert yrscore.nbm_entry(rec, "KBOS", date(2024, 7, 2), "temp_min")["pcts"] == {"50": 2}
    assert yrscore.nbm_entry(rec, "KBOS", date(2024, 7, 3), "temp_min") is None


def test_lines_from_climo_window_and_leap_day():
    a = {}
    d = date(1995, 1, 1)
    while d <= date(2023, 12, 31):
        a[d] = (280.0 + d.year - 1995, 270.0)
        d += timedelta(days=1)
    lo, hi = yrscore.lines(a, date(2024, 2, 29), "temp_max", C)
    assert lo < hi and 280 <= lo and hi <= 280 + 28


def test_truth_prefers_cli_then_asos():
    d = date(2024, 5, 1)
    assert yrscore.truth({d: (300.0, None)}, {d: (301.0, 290.0)}, d, "temp_max") == (300.0, "cli")
    assert yrscore.truth({d: (300.0, None)}, {d: (301.0, 290.0)}, d, "temp_min") == (290.0, "asos")


def test_member_chance_caps_the_ecmwf_family():
    vals = {"gefs": {"a": 270.0, "b": 290.0}, "ecmwf": {"x": 270.0}}
    assert yrscore.member_chance(vals, "<", 280.0) == pytest.approx(0.75)
    assert yrscore.member_chance(vals, "<", 280.0, wn3=0.0) == pytest.approx(0.5 * 0.5 + 0.5 * 0.5)


def _items(gain):
    out = []
    for k in range(70):
        d = (date(2024, 1, 1) + timedelta(days=k)).isoformat()
        for lead in (1, 2):
            out.append({"day": d, "kind": "temp_max", "line": "cold", "lead": lead,
                        "bs_G": 0.2, "bs_GW": 0.2 - gain + (0.01 if k % 2 else -0.01)})
    return out


def test_boot_gain_sign():
    up = yrscore.boot_gain(_items(0.02), "G", "GW", C)
    assert up["lo"] > 0 and up["n_weeks"] == 10 and up["point"] == pytest.approx(0.04)
    flat = yrscore.boot_gain(_items(0.0), "G", "GW", C)
    assert flat["lo"] <= 0 <= flat["hi"]


def test_t1_items_common_days_only():
    row = {"station": "KBOS", "issue_day": "2024-07-01", "lead": 1, "day": "2024-07-02", "kind": "temp_max",
           "season": "JJA", "not_independent": False, "truth": 300.0, "lines": (295.0, 302.0),
           "members": {"gefs": {"a": 299.0, "b": 303.0}}, "nbm": {"10": 297.0, "25": 298.0, "50": 299.0, "75": 300.0, "90": 301.0},
           "wn3_hours": [(297.0, 299.0, 301.0)] * 24}
    its = yrscore.t1_items([row, row | {"wn3_hours": None}])
    assert len(its) == 2 and {i["line"] for i in its} == {"cold", "warm"}
    warm = next(i for i in its if i["line"] == "warm")
    assert warm["o"] is False and 0 < warm["G"] < 1 and warm["gefs_only"]


def _cfg():
    from bb import config
    return config.load("yearround")


def _synth(n=400, seed=1):
    import numpy as np
    rng = np.random.default_rng(seed)
    rows = []
    for k in range(n):
        truth = 280 + 8 * np.sin(k / 30) + rng.normal(0, 1.5)
        se = ["DJF", "MAM", "JJA", "SON"][(k // 30) % 4]
        x = {"m": truth + rng.normal(0, 1.5), "n": truth + 1.0 + rng.normal(0, 1.2), "w": truth - 1.5 + rng.normal(0, 1.4),
             "s": 1.3 + abs(rng.normal(0, 0.3))}
        rows.append({"x": x, "truth": float(truth), "season": se, "lead": 1 + k % 2})
    return rows


def test_emos_gradient_matches_differences():
    import numpy as np
    c = _cfg()
    data = yrscore._design(_synth(50))
    th = np.array([0.3, -0.2, 0.1, 0.0, 0.3, 0.35, 0.3, 0.2, 0.9, 0.1])
    f, g = yrscore.emos_obj(th, data, c["fit"]["priors"], 0.5)
    for k in range(10):
        tp = th.copy()
        tp[k] += 1e-6
        assert abs((yrscore.emos_obj(tp, data, c["fit"]["priors"], 0.5)[0] - f) / 1e-6 - g[k]) < 1e-2 * max(1, abs(g[k]))


def test_emos_fit_is_sane_and_beats_the_start():
    c = _cfg()
    rows = _synth()
    fit = yrscore.emos_fit(rows, c)
    assert yrscore.sane(fit, c)
    assert 0.9 < sum(fit["b"].values()) < 1.1
    import numpy as np
    start = yrscore.emos_obj(np.array([0, 0, 0, 0, 1 / 3, 1 / 3, 1 / 3, 0, 1, 0.0]), yrscore._design(rows),
                             c["fit"]["priors"], 0.5)[0]
    assert fit["objective"] < start
    nm = yrscore.emos_fit(rows, c, no_members=True)
    assert nm["b"]["members"] == 0.0


def test_t2_end_to_end_on_a_synthetic_frame():
    import numpy as np
    rng = np.random.default_rng(3)
    rows = []
    for st in ("KBOS", "KRDU"):
        for k in range(0, 730, 3):
            D = date(2024, 1, 2) + timedelta(days=k)
            for lead in (1, 2):
                t = 285 + 10 * np.sin(k / 58) + rng.normal(0, 2)
                mem = {"gefs": {f"g{i}": float(t + rng.normal(0, 2)) for i in range(5)},
                       "ecmwf": {f"e{i}": float(t + rng.normal(0, 2)) for i in range(5)}}
                n = {q: float(t + 0.5 + z * 2) for q, z in (("10", -1.28), ("25", -0.67), ("50", 0), ("75", 0.67), ("90", 1.28))}
                rows.append({"station": st, "issue_day": D.isoformat(), "lead": lead, "day": D.isoformat(),
                             "kind": "temp_max", "season": yrscore.yrframe.season(D),
                             "not_independent": yrscore.yrframe.not_independent(st, D), "truth": float(t + rng.normal(0, 1)),
                             "lines": (280.0, 292.0), "members": mem, "nbm": n,
                             "wn3_hours": [(t - 3, t - 1, t + 1)] * 24})
    c = dict(_cfg())
    c["kinds"] = ["temp_max"]
    c["bootstrap"] = {"resamples": 100, "seed": 1, "range": 0.9}
    res = yrscore.t2(rows, c)
    b = res["by"]["KBOS temp_max"]
    assert set(b) >= {"ships", "brier_gain_F_over_C", "seasons", "fits", "reported_never_decides"}
    assert len(b["fits"]) == 2 and b["brier_gain_F_over_C"]["n_items"] > 0


def test_sanity_guard_can_fail_on_the_effective_offset():
    c = _cfg()
    fit = {"a_season": {"DJF": 0.0, "MAM": 0.0, "JJA": 0.0, "SON": 0.0},
           "b": {"members": 0.34, "nbm": 0.34, "wn3": 0.34}, "mean_input_k": 285.0}     # sum 1.02: +5.7 K
    assert not yrscore.sane(fit, c)
    fit["b"] = {"members": 0.333, "nbm": 0.333, "wn3": 0.3365}                         # sum 1.0025: +0.7 K
    assert yrscore.sane(fit, c)
