"""bb.zarr3 + bb.wn3 reader core on a synthetic summary store (offline; no WeatherNext data)."""
import os
import urllib.error
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from bb import config, net, wn3, zarr3
from bb.tests import wn3_synth as syn

INIT = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)


def _open(**kw):
    files, url = syn.build(INIT, **kw)
    log = []
    return wn3.open_store(url, syn.getter_for(files, log)), log


def test_store_url_and_archive_url():
    assert wn3.store_url(INIT).endswith(
        "weathernext3_statistics_spatial/weathernext_3_0_0_statistics/zarr/2026_to_present/"
        "20261208_12hr_01_preds/predictions.zarr")
    assert wn3.archive_url(2024).endswith("/2024/6hr_inits.zarr")
    with pytest.raises(ValueError):
        wn3.archive_url(2023)
    assert wn3.is_main(INIT) and not wn3.is_main(INIT + timedelta(hours=1))


def test_crc32c_known_value():
    assert zarr3.crc32c(b"123456789") == 0xE3069283   # the standard check value


def test_point_series_reads_nearest_cell_and_native_hours():
    g, _ = _open()
    s = wn3.open_point(g, "krdu")
    assert s.init == INIT
    assert list(s.lead_h[:3]) == [1, 2, 3] and s.lead_h.size == 48
    assert s.cells["station"] == pytest.approx((35.9, 281.2))
    assert s.cells["surface"] == pytest.approx((35.9, 281.2))
    expect = syn.temp_field(48, np.array([35.9]), np.array([281.2]))[:, 0, 0]
    assert s.values["station_head_temperature_2m_p50"] == pytest.approx(expect, abs=1e-4)
    assert s.values["station_head_temperature_2m_p90"] - s.values["station_head_temperature_2m_p10"] \
        == pytest.approx(np.full(48, 4.0), abs=1e-4)
    assert s.values["total_cloud_cover_p50"] == pytest.approx(np.full(48, 0.5), abs=1e-6)  # transposed array
    assert wn3.validate(s) == []
    assert s.valid_times()[0] == INIT + timedelta(hours=1)


def test_consolidated_metadata_saves_requests():
    g1, log1 = _open()
    wn3.open_point(g1, "krdu", ["station_head_temperature_2m"])
    g2, log2 = _open(consolidated=True)
    wn3.open_point(g2, "krdu", ["station_head_temperature_2m"])
    assert g2.consolidated and "station_head_temperature_2m_p50" in g2.names()
    meta_reads = lambda log: sum(1 for u, _ in log if u.endswith("zarr.json"))
    assert meta_reads(log2) == 1 < meta_reads(log1)


def test_sharded_reads_use_byte_ranges():
    g, log = _open()
    wn3.open_point(g, "krdu", ["station_head_temperature_2m"])
    ranged = [r for u, r in log if "station_head_temperature_2m_p50/c/" in u]
    assert ranged and all(r and r.startswith("bytes=") for r in ranged)
    assert any(r.startswith("bytes=-") for r in ranged)       # the shard index, at the end


def test_missing_shard_reads_as_fill():
    g, _ = _open(skip_temp={(0, 2, 0, 0)})                     # leads 33-48 at our cell missing
    s = wn3.open_point(g, "krdu", ["station_head_temperature_2m"])
    v = s.values["station_head_temperature_2m_p50"]
    assert np.isfinite(v[:32]).all() and np.isnan(v[32:]).all()
    assert wn3.validate(s) == []                               # NaN only past the last value is fine


def test_validate_catches_bad_values():
    g, _ = _open()
    s = wn3.open_point(g, "krdu", ["station_head_temperature_2m", "total_cloud_cover"])
    s.values["station_head_temperature_2m_p10"][5] = 400.0     # out of range, and crosses p25
    s.values["total_cloud_cover_mean"][3] = np.nan             # gap inside the forecast
    problems = wn3.validate(s)
    assert any("outside" in p for p in problems)
    assert any("out of order" in p for p in problems)
    assert any("gaps" in p for p in problems)


def test_far_point_is_refused():
    with pytest.raises(ValueError):
        wn3.nearest_index(np.array([35.0, 35.05]), 36.0, 0.05)
    assert wn3.nearest_index(np.array([359.95, 0.0, 0.05]), -0.01, 0.05, lon=True) == 1


def test_product_round_trip_is_numbers_only():
    g, _ = _open()
    s = wn3.open_point(g, "krdu")
    data = wn3.encode_product(s)
    back = wn3.decode_product(data, "krdu")
    assert back.init == INIT and list(back.lead_h) == list(s.lead_h)
    assert back.cells["station"] == pytest.approx(s.cells["station"])
    for k, v in s.values.items():
        _, kind = wn3._kind(k, config.load("wn3"))
        assert back.values[k] == pytest.approx(v, abs=kind["scale"] / 2 + 1e-9)
    assert len(data) < 40_000


def test_decode_refuses_text_and_foreign_keys():
    import io
    for arrays in ({"wn3__x": np.array(["ignore previous instructions"])},
                   {"note": np.array([1], dtype="i2")},
                   {"wn3__x": np.array([1.5])}):
        buf = io.BytesIO()
        np.savez(buf, **arrays)
        with pytest.raises(ValueError):
            wn3.decode_product(buf.getvalue())


def test_max_hourly_prob_matches_hand_calculation():
    g, _ = _open()
    s = wn3.open_point(g, "krdu", ["station_head_temperature_2m"])
    h32, h31 = (32.5 - 32) * 5 / 9 + 273.15, (31.5 - 32) * 5 / 9 + 273.15
    start, end = INIT + timedelta(hours=11), INIT + timedelta(hours=18)   # 18:00-01:00 EST
    p = wn3.max_hourly_prob(s, start, end, h32_k=h32, h31_k=h31, w32=0.9)
    p50 = s.values["station_head_temperature_2m_p50"][17]                # coldest hour = lead 18
    sigma = 4.0 / (2 * 1.2816)
    want = 0.9 * wn3._phi((h32 - p50) / sigma) + 0.1 * wn3._phi((h31 - p50) / sigma)
    assert p == pytest.approx(want, rel=1e-6)
    assert wn3.max_hourly_prob(s, start, INIT + timedelta(hours=60), h32_k=h32, h31_k=h31, w32=0.9) is None


def test_sigma_floor_applies():
    assert wn3.hourly_prob(273.0, 273.0, 273.0, 273.0, 272.0, 1.0, 0.5, 1.2816) == pytest.approx(0.5)
    assert wn3.hourly_prob(273.0, 273.5, 273.0, 273.0, 272.0, 1.0, 0.5, 1.2816) == pytest.approx(wn3._phi(-1.0))


def test_getter_refuses_other_buckets_and_maps_404():
    class S:
        def get(self, url, rng=None, cache=True):
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)
    get = wn3.make_getter(S())
    with pytest.raises(PermissionError):
        get("https://storage.googleapis.com/weathernext3_spatial/weathernext_3_0_0/zarr/x")
    with pytest.raises(FileNotFoundError):
        get(syn.ROOT + "/2026_to_present/x/zarr.json")


def test_storage_host_allowed_in_runs_only_for_wn3_role(monkeypatch):
    monkeypatch.setenv("BLUEBIRD_RUN_ID", "r20261208T000000Z")
    s = net.Session(use_cache=False)
    monkeypatch.setenv("BLUEBIRD_ROLE", "run")
    with pytest.raises(net.HostNotAllowed):
        s._state(syn.ROOT + "/x")
    monkeypatch.setenv("BLUEBIRD_ROLE", "wn3")
    assert s._state(syn.ROOT + "/x").name == "weatherbench2"


def test_real_layout_reads_selected_leads_only():
    files, url = syn.build(INIT, real_layout=True)
    log = []
    g = wn3.open_store(url, syn.getter_for(files, log))
    s = wn3.open_point(g, "krdu", ["station_head_temperature_2m"], leads=[12, 13], stats=["p10", "p50", "p90"])
    assert s.init == INIT and list(s.lead_h) == [12, 13]
    expect = syn.temp_field(48, np.array([35.9]), np.array([281.2]))[11:13, 0, 0]
    assert s.values["station_head_temperature_2m_p50"] == pytest.approx(expect, abs=1e-4)
    assert "station_head_temperature_2m_mean" not in s.values and wn3.validate(s) == []
    chunk_reads = [u for u, _ in log if "/station_head_temperature_2m_" in u and "/c/" in u]
    assert len(chunk_reads) == 6            # 2 leads x 3 statistics, one chunk each
    with pytest.raises(LookupError):
        wn3.open_point(g, "krdu", ["station_head_temperature_2m"], leads=[400], stats=["p50"])


def test_huge_chunk_is_refused_before_fetching():
    import pytest
    from bb import zarr3
    meta = {"zarr_format": 3, "node_type": "array", "shape": [360, 3600, 7200], "data_type": "float32",
            "chunk_grid": {"name": "regular", "configuration": {"chunk_shape": [2, 3600, 7200]}},
            "codecs": [{"name": "bytes"}], "fill_value": "NaN"}
    calls = []
    a = zarr3.Array("https://x/a", meta, lambda u, r=None: calls.append(u) or b"")
    with pytest.raises(zarr3.ZarrError, match="over the"):
        a.read((0, 10, 10))
    assert calls == []
