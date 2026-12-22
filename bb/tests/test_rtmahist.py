"""bb.rtmahist: RTMA 2 m temperature history at points, offline with built GRIB messages."""

from datetime import date, datetime, timezone

import pytest

from bb import config, rtmahist

from .test_climo import sandbox  # noqa: F401
from .test_nbm_grib import make_grib
from .test_obs_cli import FIX

REAL_IDX = (FIX / "point" / "rtma2p5_20250115_t03z.idx").read_text()
PLACES = {"zip27708": {"lat": 36.0, "lon": 10.0}, "kville_gps": {"lat": 36.0, "lon": 12.0},
          "krdu": {"lat": 34.0, "lon": 10.0}}


@pytest.fixture
def fake_places(monkeypatch):
    monkeypatch.setattr(config, "place", lambda k: PLACES[k])


def fake_getter(valid: datetime, ok=True):
    """idx: the real RTMA idx layout; the TMP message is a built grid whose value depends on
    the point, so each place gets its own temperature."""
    msg = make_grib(lambda lat, lon: 260.0 + lon + (lat - 34.0),
                    date=int(valid.strftime("%Y%m%d")), time=int(valid.strftime("%H00")) if ok else 0, step=0)
    lines = [l.replace("d=2025011503", f"d={valid:%Y%m%d%H}") for l in REAL_IDX.splitlines()]
    calls = []

    def idx_get(url, rng):
        return ("\n".join(lines) + "\n").encode()

    def msg_get(url, rng):
        calls.append(rng)
        return msg
    return idx_get, msg_get, calls


def test_nights_and_valid_times_cover_local_hours():
    assert rtmahist.nights(2025)[0] == date(2025, 1, 1) and rtmahist.nights(2025)[-1] == date(2025, 2, 28)
    ts = rtmahist.valid_times(2025)
    assert ts[0] == datetime(2025, 1, 1, 23, tzinfo=timezone.utc)      # 18:00 EST
    assert ts[-1] == datetime(2025, 3, 1, 11, tzinfo=timezone.utc)     # 06:00 EST, 1 Mar
    assert len(ts) == 59 * 13 and len(set(ts)) == len(ts)


def test_one_hour_reads_tmp_by_range_and_decodes_points(fake_places):
    v = datetime(2025, 1, 15, 3, tzinfo=timezone.utc)
    idx_get, msg_get, calls = fake_getter(v)
    row = rtmahist.one_hour(v, config.load("climo"), idx_get, msg_get)
    assert calls == ["bytes=14980236-21065992"]                        # TMP 2 m only
    assert row["t_zip27708_k"] == 272.0 and row["t_kville_gps_k"] == 274.0 and row["t_krdu_k"] == 270.0
    assert row["valid_utc"] == "2025-01-15T03:00:00Z" and "gap" not in row


def test_one_hour_rejects_wrong_valid(fake_places):
    v = datetime(2025, 1, 15, 3, tzinfo=timezone.utc)
    idx_get, msg_get, _ = fake_getter(v, ok=False)
    with pytest.raises(ValueError):
        rtmahist.one_hour(v, config.load("climo"), idx_get, msg_get)


def test_missing_idx_is_a_gap(fake_places):
    v = datetime(2025, 1, 15, 3, tzinfo=timezone.utc)

    def boom(url, rng):
        raise OSError("404")
    row = rtmahist.one_hour(v, config.load("climo"), boom, boom)
    assert row["gap"].startswith("idx:") and "t_krdu_k" not in row


def test_write_and_load_round_trip(sandbox):  # noqa: F811
    rows = [{"valid_utc": "2025-01-15T03:00:00Z", "t_zip27708_k": 272.0, "t_kville_gps_k": 274.0,
             "t_krdu_k": 270.0, "km_zip27708": 1.1, "km_kville_gps": 0.9, "km_krdu": 1.2},
            {"valid_utc": "2025-01-15T04:00:00Z", "gap": "idx: OSError"}]
    rtmahist.write_winter(2025, rows)
    back = rtmahist.load_winter(2025)
    assert back[0]["t_zip27708_k"] == 272.0 and back[1]["t_krdu_k"] is None and back[1]["gap"] == "idx: OSError"


def test_fetch_winter_uses_every_time(monkeypatch):
    seen = []
    rows = rtmahist.fetch_winter(2025, hour_fn=lambda t, cfg: seen.append(t) or {"valid_utc": t.isoformat()})
    assert len(rows) == len(seen) == 59 * 13
