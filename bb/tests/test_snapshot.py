"""bb snapshot and bb.nwsapi"""

import json
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bb import config, net, nwsapi, snapshot, whereabouts, wpc

FIX = Path(__file__).parent / "fixtures" / "nws"
WPC = Path(__file__).parent / "fixtures" / "wpc"
NOW = datetime(2026, 12, 7, 13, 40, tzinfo=timezone.utc)


def fx(name):
    return json.loads((FIX / name).read_text())


def router(fail=()):
    """An opener answering api.weather.gov URLs from the fixtures."""
    rah_afd = fx("afdlist_rah.json")["@graph"][0]["id"]
    box_afd = fx("afdlist_box.json")["@graph"][0]["id"]
    table = {
        "/points/35.8776,-78.7875": "points_rah.json",
        "/points/42.3606,-71.0097": "points_bos.json",
        "/gridpoints/RAH/69,61/forecast": "fc_rah.json",
        "/alerts/active?point=35.8776,-78.7875": "alerts_rah.json",
        "/alerts/active?point=42.3606,-71.0097": "alerts_two.json",
        "/products/types/AFD/locations/RAH": "afdlist_rah.json",
        "/products/types/AFD/locations/BOX": "afdlist_box.json",
        f"/products/{rah_afd}": "afd_rah.json",
        f"/products/{box_afd}": "afd_box.json",
    }
    table[fx("points_bos.json")["properties"]["forecast"].removeprefix(nwsapi.API)] = "fc_bos.json"
    calls = []

    def opener(req, timeout):
        if req.full_url.startswith(wpc.BASE):
            calls.append(req.full_url)
            if any(f in req.full_url for f in fail):
                raise urllib.error.HTTPError(req.full_url, 404, "nope", {}, None)
            return (WPC / ("psnow24_ge1_2026120700f048.grb" if "/psnow" in req.full_url
                           else "picez24_ge.01_2026120700f048.grb")).read_bytes()
        path = req.full_url.removeprefix(nwsapi.API)
        calls.append(path)
        if any(f in path for f in fail):
            raise urllib.error.HTTPError(req.full_url, 404, "nope", {}, None)
        return (FIX / table[path]).read_bytes()
    opener.calls = calls
    return opener


class FakeClock:
    """The rate governor waits on its clock; tests advance it instead of sleeping."""
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def session(op):
    c = FakeClock()
    return net.Session(None, use_cache=False, opener=op, clock=c, sleep=c.sleep)


@pytest.fixture
def sess():
    op = router()
    s = session(op)
    s.op = op
    return s


NBM_ROWS = [
    {"kind": "temp_min", "start_utc": "2026-12-08T00:00:00Z", "end_utc": "2026-12-08T18:00:00Z",
     "cycle_utc": "2026-12-07T00:00:00Z", "product": "NBM qmd 20261207 00Z temp_min",
     "pcts": {"5": 268.0, "10": 269.0, "25": 271.0, "50": 273.15, "75": 275.0, "90": 277.0, "95": 278.0}},
    {"kind": "gust_max", "start_utc": "2026-12-07T06:00:00Z", "end_utc": "2026-12-08T06:00:00Z",
     "cycle_utc": "2026-12-07T00:00:00Z", "product": "NBM qmd 20261207 00Z gust_max",
     "pcts": {"5": 5.0, "10": 6.0, "25": 8.0, "50": 10.0, "75": 12.0, "90": 15.0, "95": 17.0}},
]


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("BLUEBIRD_RUN_ID", "a20261207T134000Z")
    monkeypatch.setattr(snapshot.nbmwin, "pull", lambda places, now, getter=None: {
        "cycle_utc": "2026-12-07T00:00:00Z", "by_place": {p["id"]: NBM_ROWS for p in places}, "gaps": []})
    return tmp_path


# ----- parsers ---------------------------------------------------------------------------
def test_key_messages_numbered_style_raleigh():
    km = nwsapi.key_messages(fx("afd_rah.json")["productText"])
    assert len(km) == 1
    assert km[0].startswith("After lingering showers along a passing cold front")
    assert km[0].endswith("Thu-Thu night.") and "\n" not in km[0]


def test_key_messages_bullet_style_boston():
    km = nwsapi.key_messages(fx("afd_box.json")["productText"])
    assert len(km) == 4
    assert km[2].startswith("Monitoring the potential for a coastal storm Thursday into Friday.")
    assert "Considerable uncertainty remains" in km[2]


def test_key_messages_absent_section_is_empty():
    assert nwsapi.key_messages("FXUS62 KRAH\n.DISCUSSION...\ntext\n&&\n") == []


def test_forecast_is_si():
    f = nwsapi.parse_forecast(fx("fc_rah.json"))
    p0 = f["periods"][0]
    assert p0["name"] == "Today"
    assert p0["temperature_k"] == pytest.approx((71 - 32) / 1.8 + 273.15, abs=0.01)
    assert p0["pop"] == 0.2
    assert f["updated"] == "2026-12-07T10:47:52+00:00"


def test_alerts_parse_and_sort():
    a = nwsapi.parse_alerts(fx("alerts_two.json"))
    assert len(a) == 2 and a[0]["sent"] >= a[1]["sent"]
    assert {"event", "headline", "onset", "ends", "id"} <= set(a[0])
    assert nwsapi.parse_alerts(fx("alerts_rah.json")) == []


def test_afd_refuses_bad_wfo(sess):
    with pytest.raises(nwsapi.NwsError):
        nwsapi.afd("rah; x", sess)


# ----- snapshot --------------------------------------------------------------------------
def test_places_are_home_bases_without_a_registry(root):
    ids = [p["id"] for p in snapshot.places()]
    assert ids == config.load("tripwires")["replay"]["home_bases"] + [whereabouts.at(datetime.now(timezone.utc))["town"]["id"]]


def _reg(root, lines):
    (root / "plans").mkdir(exist_ok=True)
    base = {"type": "trip", "status": "active", "start": "2026-12-26T14:00:00Z", "end": "2026-12-28T23:00:00Z",
            "tz": "America/New_York", "updated_utc": "2026-12-07T12:00:00Z"}
    rows = [dict(base, **x) for x in lines]
    for r in rows:
        r.setdefault("place", {"name": r.get("name", "x"), "lat": r.get("lat"), "lon": r.get("lon")})
    (root / "plans" / "registry.jsonl").write_text("\n".join(json.dumps(x) for x in rows) + "\nnot json\n")


def test_places_add_valid_plans_only(root):
    _reg(root, [
        {"id": "example-trip", "name": "Example trip", "lat": 41.0, "lon": -70.0},
        {"id": "example-trip", "name": "Example trip", "lat": 40.5, "lon": -83.0},
        {"id": "Bad Id", "name": "x", "lat": 1, "lon": 2},
        {"id": "krdu", "name": "dup", "lat": 1, "lon": 2},
        {"id": "old", "name": "x", "lat": 1, "lon": 2, "status": "cancelled"},
        {"id": "gone", "name": "x", "lat": 1, "lon": 2, "end": "2026-12-01T00:00:00Z"},
        {"id": "fl-home", "type": "flight", "name": "Boston Logan", "lat": 42.36, "lon": -71.01,
         "to": {"name": "Raleigh-Durham", "lat": 35.88, "lon": -78.79, "code": "krdu"}},
    ])
    ps = snapshot.places(now=NOW)
    assert [p["id"] for p in ps] == ["krdu", "kbos", "example-trip", "fl-home", "fl-home-to"]
    assert ps[2]["kind"] == "plan" and ps[2]["lat"] == 40.5      # the later line wins
    assert ps[4]["lat"] == 35.88                                   # both ends of a trip are screened


def test_write_two_places_shares_nothing_and_counts_gaps(root, sess):
    res = snapshot.write("a20261207T134000Z", now=NOW, session=sess)
    assert [r["place"] for r in res] == ["krdu", "kbos"]
    rdu = json.loads((root / res[0]["path"]).read_text())
    assert rdu["schema"] == "snapshot.v1" and rdu["run"] == "a20261207T134000Z"
    assert rdu["nws"]["points"]["wfo"] == "RAH"
    assert rdu["nws"]["alerts"] == []
    assert rdu["nws"]["afd"]["key_messages"][0].startswith("After lingering showers")
    assert rdu["run_times"]["afd_issued"] == "2026-12-07T11:59:00+00:00"
    assert rdu["gaps"] == [] and rdu["run_times"]["nbm_cycle"] == "2026-12-07T00:00:00Z"
    b = {r["event"]: r for r in rdu["baseline"]}
    assert b["low_freezing"]["p"] == 0.5 and b["low_freezing"]["basis"] == "nbm"
    assert b["low_freezing"]["label"] == "uncalibrated"
    assert b["low_hard_freeze"]["p"] < 0.05 and b["gust_trip"]["p"] < 0.05
    bos = json.loads((root / res[1]["path"]).read_text())
    assert len(bos["nws"]["alerts"]) == 2 and len(bos["nws"]["afd"]["key_messages"]) == 4
    assert res[0]["path"] == "data/snapshots/a20261207T134000Z/krdu.json"
    assert rdu["wpc"]["cycle_utc"] == "2026-12-07T00:00:00Z" and len(rdu["wpc"]["periods"]) == 3
    assert rdu["run_times"]["wpc_cycle"] == "2026-12-07T00:00:00Z"
    assert all(r["p"] == 0.0 for per in rdu["wpc"]["periods"] for r in per["snow"] + per["ice"])


def test_failed_source_is_a_gap_not_a_crash(root):
    op = router(fail=("/gridpoints/",))
    s = session(op)
    res = snapshot.write("a20261207T134000Z", only=["krdu"], now=NOW, session=s)
    snap = json.loads((root / res[0]["path"]).read_text())
    assert snap["nws"]["forecast"] is None and snap["nws"]["afd"] is not None
    assert any(g.startswith("nws forecast") for g in snap["gaps"])


def test_afd_fetched_once_per_office(root, sess):
    _reg(root, [{"id": "rdu-twin", "name": "same point", "lat": 35.8776, "lon": -78.7875}])
    snapshot.write("a20261207T134000Z", now=NOW, session=sess)
    assert sess.op.calls.count("/products/types/AFD/locations/RAH") == 1
    wpc_calls = [c for c in sess.op.calls if c.startswith(wpc.BASE)]
    assert len(wpc_calls) == len(set(wpc_calls)) == 21     # 3 periods x 7 thresholds, once per run


def test_never_overwrites_and_latest_picks_newest(root, sess):
    snapshot.write("h20261207T121200Z", only=["krdu"], now=NOW, session=sess)
    snapshot.write("a20261207T212200Z", only=["krdu"], now=NOW, session=sess)
    with pytest.raises(snapshot.SnapshotError):
        snapshot.write("a20261207T212200Z", only=["krdu"], now=NOW, session=sess)
    assert snapshot.latest("krdu").parent.name == "a20261207T212200Z"
    assert snapshot.latest("kbos") is None


def test_rejects_bad_run_and_unknown_place(root, sess):
    with pytest.raises(snapshot.SnapshotError):
        snapshot.write("../x", session=sess)
    with pytest.raises(snapshot.SnapshotError):
        snapshot.write("a20261207T134000Z", only=["nowhere"], session=sess)


# ----- WPC -------------------------------------------------------------------------------
def test_wpc_strips_the_wmo_header_and_reads_a_point():
    blob = (WPC / "psnow24_ge1_2026120700f048.grb").read_bytes()
    assert blob[:6] == b"HINH11" and wpc.grib_message(blob)[:4] == b"GRIB"
    assert wpc.probability(blob, 48.0652, -120.7712) == 1.0     # the Cascades: snow certain
    assert wpc.probability(blob, 35.8776, -78.7875) == 0.0      # KRDU: none
    ice = (WPC / "picez24_ge.01_2026120700f048.grb").read_bytes()
    assert wpc.probability(ice, 48.9432, -64.9758) == 0.85      # Gaspe: freezing rain likely


def test_wpc_urls_thresholds_and_cycles():
    c = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
    assert wpc.url("ice", ".10", c, 48).endswith("/picez24_ge.10_2026120712f048.grb")
    assert wpc.threshold_m("1") == 0.0254 and wpc.threshold_m(".01") == 0.00025
    assert wpc.cycles(datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc), 7200)[0].hour == 0
    assert wpc.cycles(datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc), 7200)[0].hour == 12


def test_wpc_falls_back_a_cycle_when_the_newest_is_missing():
    s = session(router(fail=("2026120712f",)))
    out = wpc.point(35.8776, -78.7875, datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc), s)
    assert out["cycle_utc"] == "2026-12-07T00:00:00Z" and out["skipped"][0].startswith("wpc 2026120712")
    assert out["gaps"] == []


def test_wpc_refuses_values_outside_0_1(monkeypatch):
    from bb import grib
    monkeypatch.setattr(grib, "point_value", lambda m, a, b: type("P", (), {"value": 37.0})())
    with pytest.raises(wpc.WpcError):
        wpc.probability(b"xxGRIB....7777", 1, 2)


# ----- NBM windows -----------------------------------------------------------------------
NBMFIX = Path(__file__).parent / "fixtures" / "nbm"


def idx_text(f):
    return (NBMFIX / f"blend.t00z.qmd.f{f:03d}.co.grib2.idx").read_text()


def test_nbm_windows_from_real_idx():
    from bb import nbmwin
    c = datetime(2026, 12, 7, 0, tzinfo=timezone.utc)
    wins = nbmwin.windows(c, {30: idx_text(30), 42: idx_text(42)}, [5, 10, 25, 50, 75, 90, 95])
    got = {(w["kind"], w["start_utc"], w["end_utc"]) for w in wins}
    assert ("temp_max", "2026-12-07T12:00:00Z", "2026-12-08T06:00:00Z") in got
    assert ("gust_max", "2026-12-07T06:00:00Z", "2026-12-08T06:00:00Z") in got
    assert ("temp_min", "2026-12-08T00:00:00Z", "2026-12-08T18:00:00Z") in got
    assert all(len(w["entries"]) == 7 for w in wins)
    assert not any(w["kind"] == "temp_max" and w["fhour"] == 42 for w in wins)


def test_nbm_cycles_are_synoptic():
    from bb import nbmwin
    cs = nbmwin.cycles(datetime(2026, 12, 7, 13, 40, tzinfo=timezone.utc))
    assert [c.hour for c in cs[:3]] == [12, 6, 0]


def test_nbm_pull_falls_back_and_reads_every_place(monkeypatch):
    from bb import grib, nbmwin

    def getter(url, rng=None):
        if "blend.20261207/00/" not in url:
            raise OSError("404")
        f = int(url.split(".f")[1][:3])
        if url.endswith(".idx"):
            return idx_text(f).encode() if f in (30, 42) else b""
        return b"GRIB"
    monkeypatch.setattr(grib, "fetch_messages", lambda jobs, workers=8, getter=None: [j[1].extra.encode() for j in jobs])
    monkeypatch.setattr(grib, "point_value", lambda m, lat, lon: type("P", (), {"value": 270.0 + lat / 100})())
    places = [{"id": "krdu", "lat": 35.88, "lon": -78.79}, {"id": "kbos", "lat": 42.36, "lon": -71.01}]
    out = nbmwin.pull(places, datetime(2026, 12, 7, 13, 40, tzinfo=timezone.utc), getter=getter)
    assert out["cycle_utc"] == "2026-12-07T00:00:00Z" and out["gaps"] == [] and out["skipped"]
    assert set(out["by_place"]) == {"krdu", "kbos"}
    r = out["by_place"]["kbos"][0]
    assert set(r["pcts"]) == {"5", "10", "25", "50", "75", "90", "95"} and r["pcts"]["50"] == 270.42


def test_nbm_day_windows_read_as_hours():
    from bb import nbmwin
    c = datetime(2026, 12, 7, 6, tzinfo=timezone.utc)
    text = (NBMFIX / "blend.t06z.qmd.f024.co.grib2.idx").read_text()
    wins = nbmwin.windows(c, {24: text}, [5, 10, 25, 50, 75, 90, 95])
    assert ("gust_max", "2026-12-07T06:00:00Z", "2026-12-08T06:00:00Z") in {
        (w["kind"], w["start_utc"], w["end_utc"]) for w in wins}
