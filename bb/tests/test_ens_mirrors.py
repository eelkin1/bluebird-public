""""""

import io
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bb import ens, grib, net

FIX = Path(__file__).parent / "fixtures" / "ens"
UTC = timezone.utc
INIT = datetime(2026, 11, 29, 12, tzinfo=UTC)
START = datetime(2026, 11, 29, 23, tzinfo=UTC)
END = datetime(2026, 11, 30, 13, tzinfo=UTC)
NOW = INIT + timedelta(hours=9)          # a live pull: the run is 9 h old
OLD = INIT + timedelta(days=8)           # a backtest-age pull
ECMWF = "https://data.ecmwf.int/forecasts"
AWS = "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com"
GCS = "https://storage.googleapis.com/ecmwf-open-data"
SLOWDOWN = (FIX / "aws_slowdown_503.xml").read_bytes()
INDEX = (FIX / "ecmwf_enfo_t12z_12h.index").read_text()


def _http(u, code, body=b""):
    return urllib.error.HTTPError(u, code, "x", {}, io.BytesIO(body))


def _file(u, rng):
    if u.endswith(".index"):
        f = int(u.split("-")[-3].rstrip("h"))
        return INDEX.replace('"step": "12"', f'"step": "{f}"').encode()
    a, b = rng.split("=")[1].split("-")
    return b"GRIB" + b"\0" * (int(b) - int(a) - 3)


def _decode(msg, lat, lon):
    return grib.PointValue(271.0, lat, lon, 10.0, "2t", "K", "202611300000")


@pytest.fixture
def in_run(monkeypatch):
    monkeypatch.setenv("BLUEBIRD_RUN_ID", "r20261207T120000Z")


@pytest.fixture
def in_build(monkeypatch):
    monkeypatch.delenv("BLUEBIRD_RUN_ID", raising=False)


def test_live_run_tries_ecmwf_first_then_aws(in_run):
    assert ens.mirror_bases("ecmwf", INIT, NOW) == [ECMWF, AWS]


def test_old_run_skips_ecmwf_server(in_run):
    """data.ecmwf.int keeps ~4 days; a run older than keep_h goes straight to AWS."""
    assert ens.mirror_bases("ecmwf", INIT, OLD) == [AWS]
    assert ens.mirror_bases("ecmwf", INIT, INIT + timedelta(hours=84)) == [ECMWF, AWS]
    assert ens.mirror_bases("ecmwf", INIT, INIT + timedelta(hours=85)) == [AWS]


def test_build_container_adds_google_before_aws(in_build):
    """Google's mirror is build-only (never on the run allowlist): the backtest uses it."""
    assert ens.mirror_bases("ecmwf", INIT, NOW) == [ECMWF, GCS, AWS]
    assert ens.mirror_bases("ecmwf", INIT, OLD) == [GCS, AWS]


def test_google_mirror_host_is_build_only():
    from bb import config
    rule = next(h for h in config.load("http")["hosts"].values()
                if "storage.googleapis.com" in h["match"])
    assert rule["build_only"] is True
    allow = (config.ROOT / "ops/env/bluebird-run/allowlist.txt").read_text()
    assert "storage.googleapis.com" not in allow


def test_only_valid_fetches_just_those_instants(in_build):
    seen = []

    def getter(u, rng):
        seen.append((u, rng))
        return _file(u, rng)

    keep = {"2026-11-30T00:00:00Z", "2026-11-30T06:00:00Z"}
    r = ens.pull_grib("ecmwf", INIT, START, END, {"lat": 36, "lon": -79}, getter=getter,
                      decode=_decode, now=OLD, only_valid=keep)
    assert r["fhours"] == [12, 18] and r["period_min"] == {} and r["mirror"] == GCS
    assert sum(1 for _, rng in seen if rng) == 2 * 50   # the fixture's 50 members x 2 steps; no minima
    assert all(u.startswith(GCS) for u, _ in seen)


def test_gefs_has_no_mirrors():
    assert ens.mirror_bases("gefs", INIT, NOW) == ["https://noaa-gefs-pds.s3.amazonaws.com"]


def test_same_path_under_each_mirror():
    a = ens.url("ecmwf", INIT, 24, base=ECMWF)
    b = ens.url("ecmwf", INIT, 24)
    assert a.removeprefix(ECMWF) == b.removeprefix(AWS) == "/20261129/12z/ifs/0p25/enfo/20261129120000-24h-enfo-ef.grib2"


def test_live_pull_reads_ecmwf_server_and_never_touches_throttled_aws(in_run):
    seen = []

    def getter(u, rng):
        seen.append(u)
        if u.startswith(AWS):
            raise _http(u, 503, SLOWDOWN)
        return _file(u, rng)

    r = ens.pull_grib("ecmwf", INIT, START, END, {"lat": 36, "lon": -79}, getter=getter,
                      decode=_decode, now=NOW)
    assert len(r["inst"]) == 50 and r["mirror"] == ECMWF and r["mirror_fallbacks"] == {}
    assert all(u.startswith(ECMWF) for u in seen)


@pytest.mark.parametrize("err", [503, 429, 404, "throttled", "network"])
def test_failed_mirror_falls_back_to_the_next(err, in_run):
    def getter(u, rng):
        if u.startswith(ECMWF):
            if err == "throttled":
                raise net.Throttled("ecmwf-open-data: HTTP 429 twice this run")
            if err == "network":
                raise OSError("ecmwf-open-data: timed out")
            raise _http(u, err)
        return _file(u, rng)

    r = ens.pull_grib("ecmwf", INIT, START, END, {"lat": 36, "lon": -79}, getter=getter,
                      decode=_decode, now=NOW)
    assert len(r["inst"]) == 50 and r["mirror_fallbacks"][ECMWF] > 0


def test_every_mirror_down_raises_the_last_error(in_run):
    """Both mirrors refuse: the pull fails (the full pull then marks the briefing partial, JC-59)."""
    def getter(u, rng):
        raise _http(u, 503, SLOWDOWN)

    with pytest.raises(urllib.error.HTTPError) as e:
        ens.pull_grib("ecmwf", INIT, START, END, {"lat": 36, "lon": -79}, getter=getter,
                      decode=_decode, now=NOW)
    assert e.value.code == 503 and e.value.filename.startswith(AWS)


def test_budget_spent_does_not_fall_back():
    calls = []

    def getter(u, rng):
        calls.append(u)
        raise net.BudgetSpent("run budget spent")

    g = ens.with_mirrors(getter, [ECMWF, AWS])
    with pytest.raises(net.BudgetSpent):
        g(ECMWF + "/x.index")
    assert calls == [ECMWF + "/x.index"]


def test_plan_cycle_probe_tries_next_mirror(in_run):
    """The availability probe used to treat AWS's 503 as 'not posted' and skip the run."""
    now = datetime(2026, 12, 7, 20, 30, tzinfo=UTC)
    end = datetime(2026, 12, 8, 13, tzinfo=UTC)
    probes = []

    def exists(u):
        probes.append(u)
        return u.startswith(AWS)      # pretend data.ecmwf.int lacks it; AWS has it

    init = ens.plan_cycle("ecmwf", now, end, exists=exists)
    assert init == datetime(2026, 12, 7, 12, tzinfo=UTC)
    assert probes[0].startswith(ECMWF) and probes[1].startswith(AWS)

    init = ens.plan_cycle("ecmwf", now, end, exists=lambda u: u.startswith(ECMWF))
    assert init == datetime(2026, 12, 7, 12, tzinfo=UTC)


def test_plan_cycle_throttled_probe_tries_next_mirror(in_run):
    now = datetime(2026, 12, 7, 20, 30, tzinfo=UTC)
    end = datetime(2026, 12, 8, 13, tzinfo=UTC)

    def exists(u):
        if u.startswith(ECMWF):
            raise net.Throttled("ecmwf-open-data: HTTP 429 twice this run")
        return True

    assert ens.plan_cycle("ecmwf", now, end, exists=exists) == datetime(2026, 12, 7, 12, tzinfo=UTC)
