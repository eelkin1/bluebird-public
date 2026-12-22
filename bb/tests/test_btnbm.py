"""Level 2.3 segment 3: issuance-time NBM cycles, field selection and features (offline)."""

from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from bb import btnbm, config, units

UTC = timezone.utc
FIX = Path(__file__).parent / "fixtures" / "backtest"


def test_cycles_are_the_newest_usable_at_each_issuance():
    # 16:22 EST = 21:22Z: core 20Z (+1.2 h) usable, 21Z not; qmd 12Z (+7.6 h = 19:36Z).
    c = btnbm.cycles(date(2021, 1, 15), "16:22")
    assert c == {"core": datetime(2021, 1, 15, 20, tzinfo=UTC), "qmd": datetime(2021, 1, 15, 12, tzinfo=UTC)}
    # 21:34 EST = 02:34Z: core 01Z; qmd 18Z would need 8.7 h (02:42Z) -> still 12Z.
    c = btnbm.cycles(date(2021, 1, 15), "21:34")
    assert c == {"core": datetime(2021, 1, 16, 1, tzinfo=UTC), "qmd": datetime(2021, 1, 15, 12, tzinfo=UTC)}


def test_core_valid_times_are_hourly_after_the_cycle_only():
    ts = btnbm.core_valid_times(date(2021, 1, 15), datetime(2021, 1, 16, 1, tzinfo=UTC))
    assert ts[0] == datetime(2021, 1, 16, 2, tzinfo=UTC) and ts[-1] == datetime(2021, 1, 16, 11, tzinfo=UTC)
    assert all((b - a).total_seconds() == 3600 for a, b in zip(ts, ts[1:]))
    assert len(btnbm.core_valid_times(date(2021, 1, 15), datetime(2021, 1, 15, 20, tzinfo=UTC))) == 13


def test_qmd_window_covers_the_night():
    assert btnbm.qmd_window_for(datetime(2021, 1, 15, 12, tzinfo=UTC), date(2021, 1, 15)) == "12-30 hour min fcst"
    assert btnbm.qmd_window_for(datetime(2021, 1, 15, 0, tzinfo=UTC), date(2021, 1, 15)) == "24-42 hour min fcst"
    with pytest.raises(ValueError):
        btnbm.qmd_window_for(datetime(2021, 1, 16, 6, tzinfo=UTC), date(2021, 1, 15))


def test_core_jobs_pick_mean_and_sd():
    text = (FIX / "nbm_core_20210115T20Z_f003.idx").read_text()
    jobs = btnbm.core_jobs(date(2021, 1, 15), datetime(2021, 1, 15, 20, tzinfo=UTC), {3: text}, config.load("models"))
    assert sorted(j[2] for j in jobs) == ["tmp_mean", "tmp_sd"]


def test_qmd_jobs_pick_percentiles_prob_and_det():
    text = (FIX / "nbm_qmd_20210115T12Z_f030.idx").read_text()
    jobs = btnbm.qmd_jobs(date(2021, 1, 15), datetime(2021, 1, 15, 12, tzinfo=UTC), text,
                          config.load("models"), config.load("backtest"))
    names = sorted(j[2] for j in jobs)
    assert names == sorted([f"tmin_p{p}" for p in (5, 10, 25, 50, 75, 90, 95)] + ["tmin_prob_lt273", "tmin_det"])
    with pytest.raises(LookupError):
        btnbm.qmd_jobs(date(2021, 1, 15), datetime(2021, 1, 15, 12, tzinfo=UTC), "", config.load("models"), config.load("backtest"))


def _row(iss, prod, cyc, valid, field, value, pt="krdu"):
    return {"night": "2021-01-15", "issuance": iss, "product": prod, "cycle": cyc, "valid_utc": valid,
            "field": field, "point": pt, "value": value}


def test_features_checkpoints_and_shared_qmd():
    k = lambda f: units.to_si(f, "degF", "temperature")
    rows = [
        _row("16:22", "core", "20210115T20Z", "2021-01-16T05:00Z", "tmp_mean", k(34)),
        _row("16:22", "core", "20210115T20Z", "2021-01-16T05:00Z", "tmp_sd", 0.1),
        _row("16:22", "core", "20210115T20Z", "2021-01-16T09:00Z", "tmp_mean", k(30)),
        _row("16:22", "core", "20210115T20Z", "2021-01-16T09:00Z", "tmp_sd", 1.0),
        _row("16:22", "qmd", "20210115T12Z", "2021-01-16T18:00Z", "tmin_prob_lt273", 30.0),
        _row("16:22", "qmd", "20210115T12Z", "2021-01-16T18:00Z", "tmin_p50", 272.0),
        _row("21:34", "core", "20210116T01Z", "2021-01-16T09:00Z", "tmp_mean", k(31)),
        _row("21:34", "core", "20210116T01Z", "2021-01-16T09:00Z", "tmp_sd", 1.0),
    ]
    f = {r["issuance"]: r for r in btnbm.features(rows)}
    a = f["16:22"]
    assert a["core_minmean_s_k"] == pytest.approx(k(34), abs=0.01)   # 09Z is after S
    assert a["core_minmean_by_6am_k"] == pytest.approx(k(30), abs=0.01)
    assert 0.03 < a["core_pmax_s"] < 0.06   # 34 F: 1.7 floored SDs above the H32 line
    assert a["core_pmax_by_6am"] > 0.8
    assert a["qmd_tmin_prob_lt273"] == 0.3
    assert f["21:34"]["qmd_tmin_p50"] == 272.0 and f["21:34"]["qmd_cycle"] == "20210115T12Z"
    assert f["21:34"]["core_minmean_s_k"] is None   # no hour before S from the 01Z run


def test_missing_run_falls_back_to_an_earlier_one():
    asked = []

    def getter(u, _r):
        asked.append(u)
        if "/20/core/" in u:
            raise OSError("404")
        return b"1:0:d=x:TMP:2 m above ground:3 hour fcst:\n"
    c, texts = btnbm._idx_with_fallback("core", datetime(2021, 1, 15, 20, tzinfo=UTC), 1,
                                        lambda c: [3], config.load("models"), 1, getter, 2)
    assert c == datetime(2021, 1, 15, 19, tzinfo=UTC) and list(texts) == [3]
    c, _ = btnbm._idx_with_fallback("core", datetime(2021, 1, 15, 20, tzinfo=UTC), 1, lambda c: [3],
                                    config.load("models"), 1, lambda u, r: (_ for _ in ()).throw(OSError()), 2)
    assert c is None


def test_qmd_jobs_keep_the_first_of_repeated_fields():
    text = (FIX / "nbm_qmd_20210115T12Z_f030.idx").read_text()
    # Append a second copy of the window's fields after the file's end, as in Jan 2023.
    last = int(text.strip().splitlines()[-1].split(":")[1])
    extra = [f"{500 + i}:{last + 1000 * (i + 1)}:" + l.split(":", 2)[2]
             for i, l in enumerate(x for x in text.splitlines() if "12-30 hour min fcst" in x)]
    jobs = btnbm.qmd_jobs(date(2021, 1, 15), datetime(2021, 1, 15, 12, tzinfo=UTC), text + "\n".join(extra) + "\n",
                          config.load("models"), config.load("backtest"))
    assert len(jobs) == 9


def test_nbm_v5_threshold_is_moved_to_273k():
    """JC-22: NBM v5 labels the qmd threshold 273.15 K; the input stays P(min < 273 K)."""
    pct = {"tmin_p5": 268.0, "tmin_p10": 269.0, "tmin_p25": 271.0, "tmin_p50": 273.0,
           "tmin_p75": 275.0, "tmin_p90": 277.0, "tmin_p95": 278.0}
    v5 = dict(pct, tmin_prob_lt273p15=52.0)
    p = btnbm.qmd_prob_moved(v5, 0.0)
    assert 0.49 < p < 0.52                                   # a little below 52%
    v4 = dict(pct, tmin_prob_lt273=round(100 * p, 6))
    assert btnbm.qmd_prob_moved(v4, -1.0) == pytest.approx(btnbm.qmd_prob_moved(v5, -1.0), abs=1e-6)
    rows = [{"night": "2026-12-01", "issuance": "16:22", "point": "krdu", "product": "qmd",
             "cycle": "20261201T12Z", "valid_utc": "", "field": k, "value": v} for k, v in v5.items()]
    feat = btnbm.features(rows)[0]
    assert feat["qmd_tmin_prob_lt273"] == round(p, 3) and "qmd_tmin_prob_lt273p15" not in feat


def test_qmd_jobs_accept_the_v5_label():
    from datetime import date, datetime, timezone
    c = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    w = btnbm.qmd_window_for(c, date(2026, 11, 30))
    lines = [f"{i + 1}:{i * 100}:d=2026113012:TMP:2 m above ground:{w}:{x}" for i, x in enumerate(
        ["prob <273.15:prob fcst 255/255"] + [f"{k}% level" for k in (5, 10, 25, 50, 75, 90, 95)] + [""])]
    jobs = btnbm.qmd_jobs(date(2026, 11, 30), c, "\n".join(lines) + "\n", config.load("models"), config.load("backtest"))
    assert "tmin_prob_lt273p15" in [j[2] for j in jobs] and len(jobs) == 9
