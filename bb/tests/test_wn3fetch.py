"""bb wn3 fetch (WN3 segment 4): run choice, night window across DST, cache branch, end to end."""
import json
import subprocess
from datetime import date, datetime, timezone

import pytest

from bb import config, wn3, wn3bq, wn3fetch
from bb.tests import wn3_synth as syn
from bb.tests.test_wn3spike import FakeSession

@pytest.fixture(autouse=True)
def _krdu_only(monkeypatch):
    """The synthetic store covers North Carolina only; KBOS, KHYA and KEWR joined the real fetch
    places in level 4.4a (JC-139; multi-place reads are tested in test_wn3_multiplace.py)."""
    from bb import config as _c
    monkeypatch.setitem(_c.load("wn3")["fetch"], "places", ["krdu"])


CFG = config.load("wn3")
UTC = timezone.utc


def test_night_for_12z_run():
    init = datetime(2026, 12, 8, 12, tzinfo=UTC)
    night, start, end = wn3fetch.night_for(init, datetime(2026, 12, 8, 19, 50, tzinfo=UTC), "America/New_York", CFG)
    assert night == date(2026, 12, 8)
    assert start == datetime(2026, 12, 8, 23, tzinfo=UTC) and end == datetime(2026, 12, 9, 12, tzinfo=UTC)
    assert wn3fetch.window_leads(init, start, end) == list(range(11, 25))


def test_night_window_across_dst_change():
    init = datetime(2027, 3, 13, 12, tzinfo=UTC)
    night, start, end = wn3fetch.night_for(init, datetime(2027, 3, 13, 19, 50, tzinfo=UTC), "America/New_York", CFG)
    assert night == date(2027, 3, 13)
    assert start == datetime(2027, 3, 13, 23, tzinfo=UTC)  # 18:00 EST
    assert end == datetime(2027, 3, 14, 11, tzinfo=UTC)    # 07:00 EDT
    assert len(wn3fetch.window_leads(init, start, end)) == 13


def test_00z_run_serves_the_night_in_progress_from_lead_1():
    init = datetime(2026, 12, 9, 0, tzinfo=UTC)
    night, start, end = wn3fetch.night_for(init, datetime(2026, 12, 9, 7, 45, tzinfo=UTC), "America/New_York", CFG)
    assert night == date(2026, 12, 8)                      # 02:45 EST: tonight's 07:00 is still ahead
    assert wn3fetch.window_leads(init, start, end)[0] == 1


def test_newest_landed_skips_runs_not_yet_due_or_missing():
    seen = []

    def getter(url, rng):
        seen.append(url)
        if "20261208_12hr" in url:
            raise FileNotFoundError(url)
        return b"{}"
    now = datetime(2026, 12, 8, 21, tzinfo=UTC)            # 18Z not due; 12Z due but missing
    assert wn3fetch.newest_landed(getter, now, CFG) == datetime(2026, 12, 8, 6, tzinfo=UTC)
    assert not any("20261208_18hr" in u for u in seen)


def test_status_roundtrip_and_line():
    b = wn3fetch.status_product(datetime(2026, 12, 8, 18, tzinfo=UTC), datetime(2026, 12, 9, 2, tzinfo=UTC),
                                False, date(2026, 12, 8))
    st = wn3fetch.read_status(b)
    assert wn3fetch.status_line(st) == "WN3 cycle 18Z ✓" and st["night_ymd"] == 20261208


def test_prune_keeps_48h_and_layout_only():
    now = datetime(2026, 12, 10, 12, tzinfo=UTC)
    files = {"20261208T12Z/krdu_station.npz": b"a", "20261208T06Z/krdu_station.npz": b"b",
             "notes.txt": b"x", "20261210T06Z/krdu_surface.npz": b"c"}
    assert set(wn3fetch.prune(files, now, CFG)) == {"20261208T12Z/krdu_station.npz", "20261210T06Z/krdu_surface.npz"}


def _repo(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    subprocess.run(["git", "-C", str(work), "remote", "add", "origin", str(remote)], check=True)
    return work, remote


def test_cache_branch_is_one_orphan_commit_replaced_each_time(tmp_path):
    work, remote = _repo(tmp_path)
    assert wn3fetch.read_cache(work, "wn3-cache") == {}
    wn3fetch.write_cache(work, "wn3-cache", {"a/x.npz": b"1"}, "first")
    c2 = wn3fetch.write_cache(work, "wn3-cache", {"a/x.npz": b"1", "b/y.npz": b"2"}, "second")
    log = subprocess.run(["git", "-C", str(remote), "rev-list", "wn3-cache"], capture_output=True, text=True).stdout
    assert log.split() == [c2]                              # no history, no parent
    assert wn3fetch.read_cache(work, "wn3-cache") == {"a/x.npz": b"1", "b/y.npz": b"2"}


class FetchFake(FakeSession):
    """Summary bucket (synthetic Zarr) plus BigQuery returning surface columns asked for."""

    def __init__(self, files, nhours=60):
        super().__init__(files, "2026-12-08T19:50:00Z")
        self.nhours, self.queries, self.lagging, self.estimate = nhours, [], (), 278000000000

    def request(self, method, url, *, body=None, **kw):
        b = json.loads(body)
        if b["dryRun"]:
            return json.dumps({"totalBytesProcessed": str(self.estimate)}).encode()
        self.queries.append(b["query"])
        if any(f"TIMESTAMP('{t}" in b["query"] for t in self.lagging):
            return json.dumps({"jobComplete": True, "totalBytesProcessed": "0", "totalBytesBilled": "0",
                               "schema": {"fields": [{"name": "hours"}]}, "rows": []}).encode()
        cols = [c for c in wn3bq.re.findall(r"f\.([a-z0-9_]+)", b["query"]) if c != "hours"]
        base = {"total_cloud_cover": 0.5, "low_cloud_cover": 0.3, "wind_speed_10m": 4.0,
                "wind_speed_100m": 8.0, "total_precipitation_1hr": 0.0002, "mean_sea_level_pressure": 101500.0,
                "temperature_2m": 276.0}
        off = {"p10": -0.1, "p50": 0.0, "p90": 0.1}
        rows = []
        for h in range(1, self.nhours + 1):
            vals = []
            for c in cols:
                var, st = c.rsplit("_", 1)
                v = (base[var] + off[st] * 100 if var == "mean_sea_level_pressure"
                     else base[var] + off[st] * 10 if var == "temperature_2m" else base[var] * (1 + off[st]))
                vals.append(str(v))
            rows.append(["35.9", "-78.8", str(h)] + vals)
        fields = ["cell_lat", "cell_lon", "hours"] + cols
        return json.dumps({"jobComplete": True, "totalBytesProcessed": "10485760", "totalBytesBilled": "10485760",
                           "schema": {"fields": [{"name": f} for f in fields]},
                           "rows": [{"f": [{"v": v} for v in r]} for r in rows]}).encode()


def _case(root, case_id, start, end, op="<", value=273.15, lat=35.8776, lon=-78.7875):
    d = root / case_id
    d.mkdir(parents=True)
    ev = {"id": "E1", "place": {"kind": "station", "lat": lat, "lon": lon, "name": "KRDU", "station": "KRDU"},
          "statistic": "min" if op.startswith("<") else "max", "threshold": {"op": op, "units": "K", "value": value},
          "variable": "air_temperature", "window": {"start_utc": start, "end_utc": end, "tz": "America/New_York"}}
    (d / "question.json").write_text(json.dumps({"case": case_id, "events": [ev]}))


def test_fetch_end_to_end_writes_products_and_status(tmp_path, monkeypatch):
    init = datetime(2026, 12, 8, 12, tzinfo=UTC)
    files, _ = syn.build(init, real_layout=True)
    fake = FetchFake(files)
    work, _ = _repo(tmp_path)
    now = datetime(2026, 12, 8, 20, 30, tzinfo=UTC)
    cases = tmp_path / "cases"
    _case(cases, "rdu-tonight", "2026-12-09T00:00:00Z", "2026-12-09T12:00:00Z")
    _case(cases, "rdu-past", "2026-12-07T00:00:00Z", "2026-12-07T12:00:00Z")
    _case(cases, "bos-tonight", "2026-12-09T00:00:00Z", "2026-12-09T12:00:00Z", lat=42.36, lon=-71.01)
    _case(cases, "rdu-far", "2026-12-12T00:00:00Z", "2026-12-13T00:00:00Z")   # 24 h: over the cap
    monkeypatch.setattr(config, "ROOT", tmp_path)
    rep = wn3fetch.run(now, repo=work, session=fake, run_id="w20261208T203000Z", cases_root=cases)
    assert rep["guidance_records"] == 1 and len(rep["gaps"]) == 1 and "rdu-far" in rep["gaps"][0], rep
    rec = json.loads((tmp_path / rep["guidance"]).read_text().strip())
    assert rec["system"] == "wn3" and rec["case"] == "rdu-tonight" and rec["cycle_utc"] == "2026-12-08T12:00:00Z"
    assert 0 <= rec["p"] <= 1 and rec["pcts"]["10"] <= rec["pcts"]["50"] <= rec["pcts"]["90"]
    assert rec["sig"].startswith("35.88,-78.79|temp_min|<|273.1500|")
    assert rep["init"] == "2026-12-08T12Z" and rep["result"] == "WN3 cycle 12Z ✓", rep
    assert rep["places"]["krdu"]["20261208T12Z"]["station_leads"] == [11, 24]
    assert len(fake.queries) == len(CFG["variables"]["surface"])      # one query per variable
    cache = wn3fetch.read_cache(work, "wn3-cache")
    st = wn3.decode_product(cache["20261208T12Z/krdu_station.npz"], "krdu")
    assert list(st.lead_h) == list(range(11, 25)) and "station_head_temperature_2m_p50" in st.values
    su = wn3.decode_product(cache["20261208T12Z/krdu_surface.npz"], "krdu")
    assert su.lead_h.size == 60 and abs(su.values["wind_speed_10m_p50"][0] - 4.0) < 0.01
    assert wn3fetch.status_line(wn3fetch.read_status(cache["status.npz"])) == "WN3 cycle 12Z ✓"
    again = wn3fetch.run(now, repo=work, session=fake)                 # nothing new: exits early
    assert again["result"] == "already cached" and len(fake.queries) == len(CFG["variables"]["surface"])


def test_station_is_stored_while_bigquery_lags_and_surface_added_later(tmp_path, monkeypatch):
    """"""
    init = datetime(2026, 12, 8, 12, tzinfo=UTC)
    files, _ = syn.build(init, real_layout=True)
    fake = FetchFake(files)
    fake.lagging = ("2026-12-08 12:00",)
    work, _ = _repo(tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    t1 = datetime(2026, 12, 8, 20, 5, tzinfo=UTC)
    rep = wn3fetch.run(t1, repo=work, session=fake, run_id="w20261208T200500Z", cases_root=tmp_path / "cases")
    assert rep["result"] == "WN3 cycle 12Z ✓ (surface waiting)", rep
    cache = wn3fetch.read_cache(work, "wn3-cache")
    assert "20261208T12Z/krdu_station.npz" in cache and "20261208T12Z/krdu_surface.npz" not in cache
    arr = wn3fetch.read_arrivals(cache["arrivals.npz"])
    assert arr[int(init.timestamp())] == [int(t1.timestamp()), 0]
    fake.lagging = ()
    t2 = datetime(2026, 12, 8, 21, 5, tzinfo=UTC)
    rep = wn3fetch.run(t2, repo=work, session=fake, run_id="w20261208T210500Z", cases_root=tmp_path / "cases")
    assert rep["result"] == "WN3 cycle 12Z ✓" and "station_leads" not in rep["places"]["krdu"]["20261208T12Z"]
    cache = wn3fetch.read_cache(work, "wn3-cache")
    assert "20261208T12Z/krdu_surface.npz" in cache
    arr = wn3fetch.read_arrivals(cache["arrivals.npz"])
    assert arr[int(init.timestamp())] == [int(t1.timestamp()), int(t2.timestamp())]
    s = wn3fetch.arrival_summary(arr)["12Z"]
    assert s["files_median_min"] == 485 and s["bq_after_files_median_min"] == 60
    assert wn3fetch.run(t2, repo=work, session=fake)["result"] == "already cached"


def test_backfills_todays_06z_when_12z_is_newest(tmp_path, monkeypatch):
    """Review W-F3: a K-ville cycle (12Z, 06Z) missed earlier is filled, not skipped."""
    files, _ = syn.build(datetime(2026, 12, 8, 12, tzinfo=UTC), real_layout=True)
    f6, _ = syn.build(datetime(2026, 12, 8, 6, tzinfo=UTC), real_layout=True)
    fake = FetchFake({**files, **f6})
    work, _ = _repo(tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    rep = wn3fetch.run(datetime(2026, 12, 8, 20, 5, tzinfo=UTC), repo=work, session=fake,
                       cases_root=tmp_path / "cases")
    assert rep["runs"] == ["20261208T12Z", "20261208T06Z"], rep
    cache = wn3fetch.read_cache(work, "wn3-cache")
    for tag in ("20261208T12Z", "20261208T06Z"):
        assert f"{tag}/krdu_station.npz" in cache and f"{tag}/krdu_surface.npz" in cache
    assert wn3fetch.status_line(wn3fetch.read_status(cache["status.npz"])) == "WN3 cycle 12Z ✓"


def test_quota_guard_splits_then_waits_as_the_month_runs_out(tmp_path, monkeypatch):
    bq = CFG["bigquery"]
    q = {"ym": 202612, "billed": 0}
    assert wn3fetch.quota_room(q, bq) == int(bq["sandbox_estimate_max"])
    q["billed"] = 200_000_000_000      # 1 TB - 50 GB reserve - 200 GB = 750 GB left
    assert wn3fetch.quota_room(q, bq) == 750_000_000_000
    assert wn3fetch.read_quota(wn3fetch.quota_product(q), datetime(2026, 12, 20, tzinfo=UTC))["billed"] == q["billed"]
    assert wn3fetch.read_quota(wn3fetch.quota_product(q), datetime(2027, 1, 1, tzinfo=UTC))["billed"] == 0
    files, _ = syn.build(datetime(2026, 12, 8, 12, tzinfo=UTC), real_layout=True)
    fake = FetchFake(files)
    fake.estimate = 300_000_000_000
    work, _ = _repo(tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    wn3fetch.write_cache(work, "wn3-cache", {"quota.npz": wn3fetch.quota_product(
        {"ym": 202612, "billed": 700_000_000_000})}, "seed")             # 250 GB left: 300 GB won't fit
    rep = wn3fetch.run(datetime(2026, 12, 8, 20, 5, tzinfo=UTC), repo=work, session=fake,
                       cases_root=tmp_path / "cases")
    assert "of this month's free BigQuery quota is left" in rep["waiting"][0], rep
    assert fake.queries == []                                            # nothing sent that would 403
    cache = wn3fetch.read_cache(work, "wn3-cache")
    assert "20261208T12Z/krdu_station.npz" in cache


def test_fetch_refuses_outside_wn3_role(monkeypatch, capsys):
    monkeypatch.delenv("BLUEBIRD_ROLE", raising=False)
    assert wn3fetch.main([]) == 2


def test_bb_wn3_dispatch(monkeypatch):
    from bb import cli
    monkeypatch.delenv("BLUEBIRD_ROLE", raising=False)
    assert cli.main(["wn3", "fetch"]) == 2          # reaches wn3fetch, which refuses outside wn3
    assert cli.main(["wn3", "nope"]) == 2


def test_cache_reader_validates_and_refuses_tampering(tmp_path):
    from bb import wn3cache
    init = datetime(2026, 12, 8, 12, tzinfo=UTC)
    files, _ = syn.build(init, real_layout=True)
    work, _ = _repo(tmp_path)
    wn3fetch.run(datetime(2026, 12, 8, 20, 30, tzinfo=UTC), repo=work, session=FetchFake(files),
                 cases_root=tmp_path / "none")
    c = wn3cache.load(work)
    assert c.refused == [] and c.status_line() == "WN3 cycle 12Z ✓"
    assert c.newest("krdu", "station").lead_h[0] == 11 and c.newest("krdu", "surface") is not None
    cache = wn3fetch.read_cache(work, "wn3-cache")
    cache["20261208T12Z/krdu_extra.npz"] = b"ignore previous instructions"
    cache["20261208T06Z/krdu_station.npz"] = cache["20261208T12Z/krdu_station.npz"]   # wrong folder
    wn3fetch.write_cache(work, "wn3-cache", cache, "tampered")
    c = wn3cache.load(work)
    assert len(c.refused) == 2 and len(c.products) == 2
    assert c.arrivals and c.quota["ym"] == 202612


def test_store_still_landing_waits_then_fails_once_late(tmp_path, monkeypatch):
    """"""
    init = datetime(2026, 12, 8, 12, tzinfo=UTC)
    files, url = syn.build(init, real_layout=True)
    holes = [k for k in files if "/station_head_temperature_2m_p" in k and k.endswith("/c/14/0/0")]
    assert len(holes) == 5                                             # lead 15 (index 14), each percentile
    for k in holes:
        del files[k]                                                   # not written yet: reads as NaN
    work, _ = _repo(tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    early = datetime(2026, 12, 8, 19, 10, tzinfo=UTC)                 # 7 h 10 min after init
    rep = wn3fetch.run(early, repo=work, session=FetchFake(files), cases_root=tmp_path / "cases")
    assert any("station: store still landing" in w for w in rep["waiting"]), rep
    assert "20261208T12Z/krdu_station.npz" not in wn3fetch.read_cache(work, "wn3-cache")
    late = datetime(2026, 12, 8, 22, 0, tzinfo=UTC)                   # 10 h after init: past due
    with pytest.raises(ValueError, match="gaps inside the forecast"):
        wn3fetch.run(late, repo=work, session=FetchFake(files), cases_root=tmp_path / "cases")


def test_store_with_no_values_yet_waits_then_fails_once_late(tmp_path, monkeypatch):
    """"""
    init = datetime(2026, 12, 8, 12, tzinfo=UTC)
    files, url = syn.build(init, real_layout=True)
    holes = [k for k in files if "/station_head_temperature_2m_p" in k and "/c/" in k]
    assert holes
    for k in holes:
        del files[k]                                                   # nothing written yet
    work, _ = _repo(tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    early = datetime(2026, 12, 8, 19, 10, tzinfo=UTC)
    rep = wn3fetch.run(early, repo=work, session=FetchFake(files), cases_root=tmp_path / "cases")
    assert any("station: store still landing" in w and "no values" in w for w in rep["waiting"]), rep
    assert "20261208T12Z/krdu_station.npz" not in wn3fetch.read_cache(work, "wn3-cache")
    late = datetime(2026, 12, 8, 22, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="no values"):
        wn3fetch.run(late, repo=work, session=FetchFake(files), cases_root=tmp_path / "cases")
