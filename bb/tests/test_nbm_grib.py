"""Level 1.6 S5a: GRIB byte ranges, NBM percentile selection, point decode. Offline."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from bb import dataspikes, grib, nbm

FIX = Path(__file__).parent / "fixtures" / "nbm"
IDX = (FIX / "blend.t12z.qmd.f001.co.grib2.idx").read_text()


def make_grib(value_fn, date=20261128, time=1200, step=1) -> bytes:
    """A small regular lat/lon GRIB2 message (sample grid: 60N..0, 0..30E by 2 deg) whose
    value at each point is value_fn(lat, lon). Built in memory; no network."""
    import eccodes
    import numpy as np

    g = eccodes.codes_grib_new_from_samples("regular_ll_sfc_grib2")
    try:
        eccodes.codes_set(g, "dataDate", date)
        eccodes.codes_set(g, "dataTime", time)
        eccodes.codes_set(g, "stepUnits", 1)
        eccodes.codes_set(g, "endStep", step)
        ni, nj = eccodes.codes_get(g, "Ni"), eccodes.codes_get(g, "Nj")
        lat0, dlat = 60.0, 2.0
        vals = np.array([value_fn(lat0 - j * dlat, i * 2.0) for j in range(nj) for i in range(ni)])
        eccodes.codes_set_values(g, vals)
        return eccodes.codes_get_message(g)
    finally:
        eccodes.codes_release(g)


# ---- idx parsing ------------------------------------------------------------------------

def test_parse_idx_real_nbm_file():
    rows = grib.parse_idx(IDX)
    assert len(rows) == 231
    assert rows[0].offset == 0 and rows[0].end == rows[1].offset - 1
    assert rows[-1].end is None and rows[-1].range_header().endswith("-")
    assert all(r.nbytes is None or r.nbytes > 0 for r in rows)


def test_parse_idx_rejects_bad_lines():
    with pytest.raises(ValueError):
        grib.parse_idx("1:0:d=2026112812\n")
    with pytest.raises(ValueError):
        grib.parse_idx("1:100:d=1:A:b:c:\n2:50:d=1:A:b:c:\n")


def test_percentile_entries_pick_temperature_levels_in_order():
    rows = nbm.percentile_entries(grib.parse_idx(IDX), 1, [50, 5, 95])
    assert [r.extra for r in rows] == ["5% level", "50% level", "95% level"]
    assert all(r.var == "TMP" and r.level == "2 m above ground" for r in rows)
    # A percentile level message is about 5 MB on the 2.5 km CONUS grid.
    assert all(4_000_000 < r.nbytes < 7_000_000 for r in rows)


def test_percentile_entries_missing_level_or_hour():
    idx = grib.parse_idx(IDX)
    with pytest.raises(LookupError):
        nbm.percentile_entries(idx, 1, [33])
    with pytest.raises(LookupError):
        nbm.percentile_entries(idx, 2, [50])  # the fixture is f001


def test_apparent_temperature_not_confused_with_temperature():
    rows = nbm.percentile_entries(grib.parse_idx(IDX), 1, [50])
    assert len(rows) == 1 and rows[0].var == "TMP"


# ---- urls and night hours -----------------------------------------------------------------

def test_qmd_url():
    c = nbm.Cycle(datetime(2026, 11, 28, 12, tzinfo=timezone.utc))
    assert nbm.qmd_url(c, 7) == ("https://noaa-nbm-grib2-pds.s3.amazonaws.com/"
                                 "blend.20261128/12/qmd/blend.t12z.qmd.f007.co.grib2")


def test_night_hours_winter():
    c = nbm.Cycle(datetime(2026, 11, 29, 6, tzinfo=timezone.utc))  # 01 EST
    # 18 EST = 23Z = f017; 08 EST next day = 13Z = f031.
    assert nbm.night_fhours(c, "America/New_York", 18, 8) == list(range(17, 32))


def test_night_hours_across_dst_change():
    c = nbm.Cycle(datetime(2027, 3, 13, 12, tzinfo=timezone.utc))
    hours = nbm.night_fhours(c, "America/New_York", 18, 8)
    assert hours[0] == 11  # 23Z = 18 EST
    assert hours[-1] == 24  # 12Z on 14 Mar = 08 EDT: the night is one hour shorter
    assert len(hours) == 14


def test_night_hours_requires_complete_night():
    c = nbm.Cycle(datetime(2026, 11, 29, 6, tzinfo=timezone.utc))
    with pytest.raises(ValueError):
        nbm.night_fhours(c, "America/New_York", 18, 8, max_fhour=20)


# ---- fetching -------------------------------------------------------------------------------

def test_fetch_messages_order_retry_and_checks():
    calls = []

    def getter(url, rng):
        calls.append((url, rng))
        if url == "flaky" and sum(1 for c in calls if c[0] == "flaky") == 1:
            raise OSError("reset")
        return b"GRIB" + b"x" * 6

    e = grib.IdxEntry(1, 0, 9, "d", "TMP", "2 m above ground", "1 hour fcst", "5% level")
    out = grib.fetch_messages([("a", e), ("flaky", e)], workers=2, getter=getter)
    assert out == [b"GRIBxxxxxx"] * 2
    assert ("a", "bytes=0-9") in calls

    with pytest.raises(OSError):
        grib.fetch_messages([("a", e)], workers=1, getter=lambda u, r: b"GRIBxx", retries=0)
    with pytest.raises(OSError):
        grib.fetch_messages([("a", e)], workers=1, getter=lambda u, r: b"HTML" + b"x" * 6, retries=0)


# ---- point decode ----------------------------------------------------------------------------

def test_point_value_nearest_grid_point_no_interpolation():
    msg = make_grib(lambda lat, lon: 250.0 + lat + lon / 100.0)
    pv = grib.point_value(msg, 36.9, 7.1)  # nearest grid point 36N, 8E
    assert (pv.grid_lat, pv.grid_lon) == (36.0, 8.0)
    assert pv.value == pytest.approx(286.08, abs=1e-3)
    assert pv.units == "K" and pv.valid == "202611281300" and pv.step_end_h == 1
    again = grib.point_value(make_grib(lambda lat, lon: 1.0), 36.9, 7.1)  # cached index path
    assert again.value == pytest.approx(1.0) and again.grid_lat == 36.0


def test_pull_percentiles_end_to_end_offline(monkeypatch):
    """Fake bucket: two forecast hours, each level's message a constant field = 270 + pct/10."""
    monkeypatch.setattr(nbm.config, "place", lambda k: {"lat": 36.0, "lon": 10.0, "tz": "UTC"})
    msgs = {p: make_grib(lambda lat, lon, p=p: 270.0 + p / 10.0) for p in (10, 50, 90)}
    blob, lines = {}, {}
    for f in (1, 2):
        off, body, idx = 0, b"", []
        for n, p in enumerate((10, 50, 90), 1):
            idx.append(f"{n}:{off}:d=2026112812:TMP:2 m above ground:{f} hour fcst:{p}% level")
            body += msgs[p]
            off += len(msgs[p])
        lines[f], blob[f] = "\n".join(idx) + "\n", body

    def getter(url, rng):
        f = int(url.split(".f")[1][:3])
        if url.endswith(".idx"):
            return lines[f].encode()
        a, b = rng.removeprefix("bytes=").split("-")
        return blob[f][int(a): (int(b) + 1) if b else None]

    c = nbm.Cycle(datetime(2026, 11, 28, 12, tzinfo=timezone.utc))
    r = nbm.pull_percentiles(c, "x", [1, 2], [90, 10, 50], workers=2, getter=getter)
    assert r.messages == 6
    assert [(x["fhour"], x["percentile"], x["value_k"]) for x in r.rows] == [
        (1, 10, 271.0), (1, 50, 275.0), (1, 90, 279.0),
        (2, 10, 271.0), (2, 50, 275.0), (2, 90, 279.0)]


def test_latest_cycle_walks_back_to_published():
    seen = []

    def getter(url, rng):
        seen.append(url)
        if "/06/" not in url:
            raise OSError("404")
        return b"ok"

    c = nbm.latest_cycle(datetime(2026, 11, 29, 16, 45, tzinfo=timezone.utc), getter=getter)
    assert c.label() == "20261129T06Z"
    assert len(seen) == 10
    with pytest.raises(LookupError):
        nbm.latest_cycle(datetime(2026, 11, 29, 16, tzinfo=timezone.utc),
                         getter=lambda u, r: (_ for _ in ()).throw(OSError()), max_back_h=2)


def test_probe_s5_nbm_verdict(monkeypatch):
    def fake_pull(cycle, place, fhours, pcts, workers, getter):
        rows = [{"fhour": f, "percentile": p, "value_k": 270.0 + p / 10, "distance_km": 1.2}
                for f in fhours for p in pcts]
        return nbm.PullResult(cycle.label(), place, fhours, pcts, rows, len(rows), 1, 0.1, 1, 1, 12.0)

    monkeypatch.setattr(nbm, "pull_percentiles", fake_pull)
    c = nbm.Cycle(datetime(2026, 11, 29, 6, tzinfo=timezone.utc))
    r = dataspikes.probe_s5_nbm(c)
    assert r["passed"] and r["monotonic"] and r["plausible"] and r["fhours"] == list(range(17, 32))

    def slow_pull(*a, **k):
        res = fake_pull(*a, **k)
        res.seconds_total = 75.0
        return res

    monkeypatch.setattr(nbm, "pull_percentiles", slow_pull)
    assert not dataspikes.probe_s5_nbm(c)["passed"]


# ----- alternative row scanning (NBM core files; level 2.3 segment 3) --------------------
def test_alt_row_index_reverses_odd_rows_only():
    from bb import grib
    nx = 5
    assert grib.alt_row_index(2, nx) == 2            # row 0: as stored
    assert grib.alt_row_index(5 + 1, nx) == 5 + 3    # row 1, col 1 -> stored at col 3
    assert grib.alt_row_index(10 + 4, nx) == 14      # row 2: as stored
    assert grib.alt_row_index(15 + 0, nx) == 19      # row 3, col 0 -> stored last


class _FakeCodes:
    def __init__(self, **keys):
        self.keys = keys

    def codes_get(self, gid, k):
        if k not in self.keys:
            raise KeyError(k)
        return self.keys[k]


def test_value_index_only_remaps_alternating_grids():
    from bb import grib
    plain = _FakeCodes(Nx=5, iScansNegatively=0, jScansPositively=1, alternativeRowScanning=0)
    alt = _FakeCodes(Nx=5, iScansNegatively=0, jScansPositively=1, alternativeRowScanning=1)
    assert grib.value_index(plain, None, 6) == 6
    assert grib.value_index(_FakeCodes(Nx=5), None, 6) == 6
    assert grib.value_index(alt, None, 6) == 8
    import pytest
    with pytest.raises(ValueError):
        grib.value_index(_FakeCodes(Nx=5, iScansNegatively=1, jScansPositively=1, alternativeRowScanning=1), None, 6)
