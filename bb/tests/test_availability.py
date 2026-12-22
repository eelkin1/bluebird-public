"""Level 1.6 S6: availability delays from LastModified, and the burst-rate check. Offline."""

from __future__ import annotations

import urllib.error
from datetime import datetime, timezone

from bb import availability, config
from bb.tests.test_s5b_sources import s3_page

UTC = timezone.utc
NOW = datetime(2026, 11, 29, 17, tzinfo=UTC)


def test_jobs_cover_every_product_cycle_and_hour():
    cfg = config.load("models")
    j = availability.jobs(NOW, 2, cfg)
    expect = sum(len(s["cycles"]) * len(s["fhours"]) * 2 for s in cfg["availability_files"].values())
    assert len(j) == expect
    q = [x for x in j if x["product"] == "nbm_qmd" and x["fhour"] == 36]
    assert q[0]["key"] == "blend.20261128/00/qmd/blend.t00z.qmd.f036.co.grib2"
    assert q[0]["cycle"] == datetime(2026, 11, 28, 0, tzinfo=UTC)
    h = next(x for x in j if x["product"] == "hrrr" and x["fhour"] == 48)
    assert h["key"].endswith("wrfsfcf48.grib2")


def test_delays_and_summary():
    jobs = [{"product": "p", "cycle": datetime(2026, 11, 28, 13, tzinfo=UTC), "fhour": 1,
             "bucket": "https://b", "key": k} for k in ("a", "b", "gone")]

    def getter(url, rng):
        if "prefix=gone" in url:
            return s3_page([])
        key = "a" if "prefix=a" in url else "b"
        # s3_page stamps LastModified 13:2N with N = position; one key -> 13:20 -> 20 min.
        return s3_page([key])

    rows = availability.delays(jobs, workers=2, getter=getter)
    assert [r["delay_min"] for r in rows] == [20.0, 20.0, None]
    assert rows[2]["error"] == "missing"
    (t,) = availability.summarize(rows)
    assert t == {"product": "p", "cycle": "13Z", "fhour": 1, "n": 3, "missing": 1,
                 "median_min": 20.0, "p90_min": 20.0, "max_min": 20.0}


def test_delays_ignore_longer_keys_with_same_prefix():
    jobs = [{"product": "p", "cycle": datetime(2026, 11, 28, 13, tzinfo=UTC), "fhour": 1,
             "bucket": "https://b", "key": "x.grib2"}]
    rows = availability.delays(jobs, workers=1, getter=lambda u, r: s3_page(["x.grib2.idx"]))
    assert rows[0]["delay_min"] is None


def test_burst_counts_throttling():
    def getter(url, rng):
        if url.endswith("slow"):
            raise urllib.error.HTTPError(url, 503, "Slow Down", {}, None)
        if url.endswith("deny"):
            raise urllib.error.HTTPError(url, 429, "Too Many", {}, None)
        return b"x"

    r = availability.burst(["a", "b", "slow", "deny", "slow"], workers=3, getter=getter)
    assert r["outcomes"] == {"ok": 2, "http_503": 2, "http_429": 1}
    assert r["throttled"] == 3 and r["requests"] == 5


def test_measured_latencies_in_config():
    lat = config.load("models")["availability_guess_h"]
    assert lat["nbm_qmd"]["18"] > lat["nbm_qmd"]["default"] > 7
    assert lat["nbm_core"] < 2 and lat["rtma"] < 1 and lat["urma"] > 6
