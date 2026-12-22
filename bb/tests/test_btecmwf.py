"""Level 2.3 segment 5: ECMWF ENS reader (WB2 zarr indexing, fallback, AWS cut), offline."""

from datetime import date, datetime, timezone

import numpy as np
import pytest

from bb import btecmwf

UTC = timezone.utc


def test_time_and_lead_indices():
    assert btecmwf.time_index(datetime(2016, 1, 1, tzinfo=UTC)) == 0
    assert btecmwf.time_index(datetime(2021, 1, 15, 12, tzinfo=UTC)) == 1841 * 2 + 1   # 1841 days (2016 and 2020 are leap years)
    with pytest.raises(ValueError):
        btecmwf.time_index(datetime(2021, 1, 15, 6, tzinfo=UTC))
    assert btecmwf.lead_index(18) == 3
    with pytest.raises(ValueError):
        btecmwf.lead_index(3)


def test_grid_index_wraps_longitude():
    lats = np.arange(-90, 90.01, 0.25)
    lons = np.arange(0, 360, 0.25)
    i, j = btecmwf.grid_index(35.8776, -78.7875, lats, lons)
    assert lats[i] == 36.0 and lons[j] == 281.25


def test_valid_times_are_six_hourly_inside_the_night():
    ts = btecmwf.valid_times(date(2022, 1, 20), datetime(2022, 1, 20, 12, tzinfo=UTC))
    assert ts == [datetime(2022, 1, 21, 0, tzinfo=UTC), datetime(2022, 1, 21, 6, tzinfo=UTC)]


def _fake_store(missing_init=None):
    asked = []

    def getter(url):
        asked.append(url)
        ti = int(url.rsplit("/", 1)[1].split(".")[0])
        if missing_init is not None and ti == missing_init:
            raise OSError("404")
        li = int(url.rsplit("/", 1)[1].split(".")[2])
        arr = np.full((50, 2 * 1440), 270.0 + li, dtype="<f4")
        arr[:, 1440 + 5] = np.arange(50) + 260.0 + li     # grid point (1, 5)
        return arr.tobytes()
    return getter, asked


def test_wb2_members_reads_the_point_and_falls_back():
    init = datetime(2022, 1, 20, 12, tzinfo=UTC)
    getter, asked = _fake_store(missing_init=btecmwf.time_index(init))
    used, mem = btecmwf.wb2_members(date(2022, 1, 20), init, (1, 5), getter, decode=lambda b: b)
    assert used == datetime(2022, 1, 20, 0, tzinfo=UTC)       # previous run
    assert len(mem) == 50
    # 00Z run: valid 00Z (lead 24, index 4) and 06Z (lead 30, index 5)
    assert mem["pf01"] == {"2022-01-21T00:00:00Z": 264.0, "2022-01-21T06:00:00Z": 265.0}


def test_aws_members_keep_six_hourly_instants_only():
    asked = []

    def pull(source, init, start, end, place, only_valid=None):
        asked.append(only_valid)
        return {"inst": {"cf00": {"2025-01-21T00:00:00Z": 271.0}, "pf01": {"2025-01-21T00:00:00Z": 270.0, "2025-01-21T03:00:00Z": 269.0,
                                  "2025-01-21T06:00:00Z": 268.0}}, "period_min": {"pf01": [267.0]}}
    used, mem = btecmwf.aws_members(date(2025, 1, 20), datetime(2025, 1, 20, 12, tzinfo=UTC), {}, pull)
    assert mem == {"pf01": {"2025-01-21T00:00:00Z": 270.0, "2025-01-21T06:00:00Z": 268.0}}
    assert asked == [{"2025-01-21T00:00:00Z", "2025-01-21T06:00:00Z"}]


def test_gap_row_when_no_source_answers():
    rows = btecmwf.night_rows(date(2025, 1, 20), pull=lambda *a, **k: (_ for _ in ()).throw(OSError()))
    assert [r["kind"] for r in rows] == ["gap"]


def test_aws_failures_are_tallied_with_their_reason():
    import urllib.error
    btecmwf.AWS_ERRORS.clear()
    err = urllib.error.HTTPError("u", 503, "SlowDown", {}, None)
    btecmwf.night_rows(date(2025, 1, 20), pull=lambda *a, **k: (_ for _ in ()).throw(err))
    assert btecmwf.AWS_ERRORS["HTTPError 503"] >= 1
    btecmwf.AWS_ERRORS.clear()


def test_aws_path_before_the_ifs_level_was_added():
    from datetime import datetime, timezone
    from bb import ens
    assert "/12z/0p25/enfo/" in ens.url("ecmwf", datetime(2024, 2, 10, 12, tzinfo=timezone.utc), 24)
    assert "/12z/ifs/0p25/enfo/" in ens.url("ecmwf", datetime(2024, 2, 28, 12, tzinfo=timezone.utc), 24)


def test_xcheck_compares_matching_member_values():
    from bb import btecmwf
    base = {"night": "2024-02-10", "issuance": "16:22", "source": "ecmwf", "cycle": "20240210T12Z", "kind": "inst"}
    wb2 = [base | {"member": "1", "valid_utc": "2024-02-11T00:00:00Z", "value": 272.0},
           base | {"member": "2", "valid_utc": "2024-02-11T00:00:00Z", "value": 275.0}]
    aws = [base | {"member": "1", "valid_utc": "2024-02-11T00:00:00Z", "value": 272.5},
           base | {"member": "2", "valid_utc": "2024-02-11T00:00:00Z", "value": 274.5}]
    x = btecmwf.xcheck(aws, wb2)
    assert x["values_matched"] == 2 and x["mean_diff_k"] == 0.0 and x["max_abs_diff_k"] == 0.5
