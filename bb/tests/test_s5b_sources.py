"""Level 1.6 S5b: S3 listing and native steps, RTMA/URMA point, BUFKIT parse. Offline."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from bb import analysis, bufkit, buckets, config
from bb.tests.test_nbm_grib import make_grib

FIX = Path(__file__).parent / "fixtures"


def s3_page(keys, truncated=False, token=None):
    items = "".join(f"<Contents><Key>{k}</Key><LastModified>2026-11-28T13:2{i % 10}:00.000Z</LastModified>"
                    f"<Size>{100 + i}</Size></Contents>" for i, k in enumerate(keys))
    more = f"<IsTruncated>{'true' if truncated else 'false'}</IsTruncated>"
    if token:
        more += f"<NextContinuationToken>{token}</NextContinuationToken>"
    return (f'<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            f"{items}{more}</ListBucketResult>").encode()


def test_list_objects_follows_continuation_token():
    urls = []

    def getter(url, rng):
        urls.append(url)
        if "continuation-token=T1" in url:
            return s3_page(["p/f003", "p/f006"])
        return s3_page(["p/f000", "p/f001"], truncated=True, token="T1")

    objs = buckets.list_objects("https://b", "p/", getter=getter)
    assert [o.key for o in objs] == ["p/f000", "p/f001", "p/f003", "p/f006"]
    assert objs[0].last_modified == datetime(2026, 11, 28, 13, 20, tzinfo=timezone.utc)
    assert len(urls) == 2 and "prefix=p%2F" in urls[0]


def test_list_objects_page_limit():
    with pytest.raises(RuntimeError):
        buckets.list_objects("https://b", "p/", getter=lambda u, r: s3_page(["k"], True, "T"), max_pages=3)


def test_step_runs_nbm_core_shape():
    hours = list(range(1, 49)) + list(range(51, 193, 3)) + list(range(198, 265, 6))
    assert buckets.step_runs(hours) == [
        {"step_h": 1, "from_h": 1, "to_h": 48},
        {"step_h": 3, "from_h": 48, "to_h": 192},
        {"step_h": 6, "from_h": 192, "to_h": 264}]
    assert buckets.step_runs([]) == [] and buckets.step_runs([5])[0]["step_h"] == 0


def test_forecast_hours_ignores_idx_and_other_domains():
    keys = ["x.f001.co.grib2", "x.f001.co.grib2.idx", "x.f002.ak.grib2", "x.f003.co.grib2"]
    assert buckets.forecast_hours(keys, r"\.f(\d{3})\.co\.grib2$") == [1, 3]


def test_native_steps_recorded_for_every_source():
    cfg = config.load("models")
    assert set(cfg["native_steps"]) == set(cfg["native_step_sources"])
    for name, runs in cfg["native_steps"].items():
        for cyc, segs in runs.items():
            assert segs and all(s["step_h"] in (1, 3, 6) for s in segs), (name, cyc)
            assert all(a["to_h"] == b["from_h"] for a, b in zip(segs, segs[1:])), (name, cyc)


# ---- RTMA / URMA -----------------------------------------------------------------------------

def _fake_anl(valid_ok=True):
    names = list(analysis.FIELDS)
    msgs = [make_grib(lambda lat, lon, i=i: 270.0 + i, date=20261129, time=600 if valid_ok else 500, step=0)
            for i, _ in enumerate(names)]
    lines, off, body = [], 0, b""
    for n, (name, m) in enumerate(zip(names, msgs), 1):
        var, level = analysis.FIELDS[name]
        lines.append(f"{n}:{off}:d=2026112906:{var}:{level}:anl:")
        off += len(m)
        body += m
    idx = ("\n".join(lines) + "\n").encode()

    def getter(url, rng):
        if url.endswith(".idx"):
            return idx
        a, b = rng.removeprefix("bytes=").split("-")
        return body[int(a): (int(b) + 1) if b else None]
    return getter


def test_rtma_url_and_point():
    v = datetime(2026, 11, 29, 6, tzinfo=timezone.utc)
    assert analysis.url("rtma", v).endswith("rtma2p5.20261129/rtma2p5.t06z.2dvaranl_ndfd.grb2_wexp")
    assert analysis.url("urma", v).startswith("https://noaa-urma-pds.s3.amazonaws.com/urma2p5.20261129/")
    r = analysis.point("rtma", v, 36.0, 10.0, getter=_fake_anl())
    assert r["t2m_k"] == 270.0 and r["tcdc_pct"] == 274.0 and r["valid_utc"] == "202611290600"


def test_rtma_rejects_wrong_valid_time():
    v = datetime(2026, 11, 29, 6, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        analysis.point("rtma", v, 36.0, 10.0, getter=_fake_anl(valid_ok=False))


# ---- BUFKIT ----------------------------------------------------------------------------------

BUF = (FIX / "bufkit" / "hrrr_krdu_20261128T12Z_trim.buf").read_text()


def test_bufkit_soundings_in_si():
    d = bufkit.parse(BUF)
    s0, s1 = d["soundings"]
    assert (s0["station"], s0["fhour"], s1["fhour"]) == ("KRDU", 0, 1)
    assert s0["valid_utc"] == datetime(2026, 11, 28, 12, tzinfo=timezone.utc)
    lv = s0["levels"][0]
    assert lv["pres_pa"] == 99620.0 and lv["t_k"] == pytest.approx(278.09)
    assert lv["td_k"] == pytest.approx(275.92) and lv["wspd_ms"] == pytest.approx(3.90 * 0.514444, abs=1e-3)
    assert len(s0["levels"]) == 50
    pres = [x["pres_pa"] for x in s0["levels"]]
    assert pres == sorted(pres, reverse=True)


def test_bufkit_surface_table():
    sfc = bufkit.parse(BUF)["surface"]
    assert [r["valid_utc"].hour for r in sfc] == [12, 13, 14]
    assert sfc[0]["t2m_k"] == pytest.approx(277.29) and sfc[0]["mslp_pa"] == 101250.0
    assert sfc[0]["SNFL"] is None  # -9999 -> missing


def test_bufkit_rejects_garbage():
    with pytest.raises(ValueError):
        bufkit.parse("<html>not found</html>")
    with pytest.raises(ValueError):
        bufkit.parse(BUF.replace("STN YYMMDD/HHMM", "XXX"))


def test_probe_s5b_records_failures_without_crashing():
    from bb import dataspikes

    def getter(url, rng):
        raise OSError("refused")

    r = dataspikes.probe_s5b(datetime(2026, 11, 28, tzinfo=timezone.utc), getter=getter)
    assert not r["passed"]
    assert {c["check"] for c in r["checks"]} >= {"rtma", "urma", "bufkit-hrrr", "steps-rrfs-00z"}
    assert all("refused" in c["error"] for c in r["checks"])
