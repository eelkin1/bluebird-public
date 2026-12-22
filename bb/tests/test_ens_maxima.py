""""""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import ens, events, grib, yrlive

UTC = timezone.utc
FIX = Path(__file__).parent / "fixtures" / "ens"
INIT = datetime(2026, 11, 29, 12, tzinfo=UTC)
START, END = datetime(2026, 11, 29, 23, tzinfo=UTC), datetime(2026, 11, 30, 12, tzinfo=UTC)
GEFS = {"members": ["gep01"], "instant": {"var": "TMP", "level": "2 m above ground"},
        "period_min": {"var": "TMIN", "level": "2 m above ground"},
        "period_max": {"var": "TMAX", "level": "2 m above ground"}, "bucket": "https://x", "path": "{mem}{f3}"}


def _late():
    text = (FIX / "gefs_gep01_sp25_t12z_f012.idx").read_text()
    return (text.replace("12 hour fcst", "18 hour fcst").replace("6-12 hour min", "12-18 hour min")
            .replace("6-12 hour max", "12-18 hour max"))


def test_gefs_tmax_only_when_asked():
    cfg = {"sources": {"gefs": GEFS}}
    jobs = ens.gefs_jobs(INIT, [18], START, END, {("gep01", 18): _late()}, cfg)
    assert [j[1] for j in jobs] == ["instant", "min12-18"]                 # default: unchanged (K-ville)
    jobs = ens.gefs_jobs(INIT, [18], START, END, {("gep01", 18): _late()}, cfg, maxima=True)
    assert sorted(j[1] for j in jobs) == ["instant", "max12-18", "min12-18"]
    only = ens.gefs_jobs(INIT, [18], START, END, {("gep01", 18): _late()}, cfg, maxima=True,
                         instants=False, minima=False)
    assert [(j[1], j[4].var) for j in only] == [("max12-18", "TMAX")]


def test_ecmwf_mx2t3_only_when_asked():
    text = (FIX / "ecmwf_enfo_t12z_12h.index").read_text().replace('"step": "12"', '"step": "15"')
    text += text.replace('"mn2t3"', '"mx2t3"')
    assert not [j for j in ens.ecmwf_jobs(INIT, [15], START, END, {15: text}) if j[1].startswith("max")]
    jobs = ens.ecmwf_jobs(INIT, [15], START, END, {15: text}, maxima=True)
    assert len([j for j in jobs if j[1] == "max12-15"]) == 50
    assert len([j for j in jobs if j[1] == "min12-15"]) == 50


def test_collect_keeps_maxima_apart():
    e = grib.IdxEntry(0, 0, 1, "", "TMAX", "", "", "")
    jobs = [("m1", "instant", 6, "u", e), ("m1", "min0-6", 6, "u", e), ("m1", "max0-6", 6, "u", e)]
    vals = iter([280.0, 275.0, 284.0])

    class PV:
        def __init__(self, v):
            self.value, self.valid = v, "202611291800"

    wmin, wmax = {}, {}
    inst, pmin = ens.collect(jobs, [b"a", b"b", b"c"], {"lat": 0, "lon": 0}, lambda *_: PV(next(vals)), wmin, wmax)
    assert pmin == {"m1": [275.0]} and wmin == {"m1": {"2026-11-29T18:00:00Z": 275.0}}
    assert wmax == {"m1": {"2026-11-29T18:00:00Z": 284.0}}


def _raw():
    inst = {"m1": {f"2027-01-15T{h:02d}:00:00Z": 280.0 for h in range(0, 24, 3)}}
    return {"source": "gefs", "init_utc": "2027-01-15T00:00:00Z", "native_step_h": 3, "inst": inst,
            "period_min_end": {}, "period_max_end": {"m1": {"2027-01-15T18:00:00Z": 282.5}}}


def test_g_highs_read_period_maxima():
    p = events.from_ens(_raw())[0]
    s = datetime(2027, 1, 15, 5, tzinfo=UTC)
    hi = events.Event("x", "temp_max", ">", 281.0, s, s + timedelta(hours=19), 0, 0, "")
    lo = dataclasses.replace(hi, kind="temp_min", op="<")
    assert events.member_value(p, hi) == 282.5                            # the 12-18Z max, not 280 at 15Z
    assert events.member_value(p, lo) == 280.0                            # minima never read maxima


def test_f_reads_highs_as_fitted():
    """F was fitted on highs from instants (the archive had no maxima): live F strips them."""
    from bb.tests.test_yrlive import FIT, KBOS, NBM_DAY, NOW, WN3, DAY, _ev, _paths
    plain = _paths()
    with_max = [dataclasses.replace(p, periods=[events.Period(DAY + timedelta(hours=7), DAY + timedelta(hours=13),
                                                              300.0, "max")]) for p in plain]
    ev = _ev(KBOS, DAY, DAY + timedelta(days=1))
    a, _ = yrlive.f_entry(ev, plain, NBM_DAY, WN3, FIT, NOW)
    b, _ = yrlive.f_entry(ev, with_max, NBM_DAY, WN3, FIT, NOW)
    assert a["mu_k"] == b["mu_k"]


def test_before_after_summary():
    from bb import yrmaxcheck
    r = {"station": "KRDU", "issue_day": "2025-01-01", "lead": 1, "day": "2025-01-02", "season": "DJF",
         "truth": 283.0, "maxima_from": ["gefs"], "err_before": -2.0, "err_after": -0.5,
         "gefs_before": -2.0, "gefs_after": -0.5, "nbm": {"10": 280.0, "50": 282.0, "90": 284.0},
         "vals_before": {"gefs": {"a": 281.0}}, "vals_after": {"gefs": {"a": 282.5}}, "lines": (275.0, 282.0)}
    res = yrmaxcheck.summarise([r])
    x = res["by"]["KRDU"]["DJF"]
    assert x["bias_before_k"] == -2.0 and x["bias_after_k"] == -0.5
    assert x["brier_G_after"] < x["brier_G_before"]                  # the warm line verified; after says so
    assert "KRDU" in yrmaxcheck.render(res)
    assert yrmaxcheck.centre_mean({"gefs": {"a": 280.0, "b": 282.0}, "ecmwf": {"c": 285.0}}) == 283.0
