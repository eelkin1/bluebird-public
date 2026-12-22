"""Level 3.2 segment 3: generic p_raw, p_NBM, the 50/50 blend and the "uncalibrated" label."""

from __future__ import annotations

import json
from statistics import NormalDist

import pytest

from bb import baseline, config, events, units

T32 = units.f_to_k(32.0)


def ev(variable="air_temperature", statistic="min", op="<=", value=T32, id_="E1",
       start="2027-01-15T00:00:00Z", end="2027-01-15T12:00:00Z"):
    return {"id": id_, "variable": variable, "statistic": statistic,
            "threshold": {"op": op, "value": value, "units": "K" if variable == "air_temperature" else "m"},
            "window": {"start_utc": start, "end_utc": end, "tz": "America/New_York"},
            "place": {"kind": "station", "name": "Boston Logan", "station": "KBOS"},
            "verifying_source": "KBOS ASOS", "wording": "t"}


def ens(source, mins: list[float], init="2027-01-14T00:00:00Z"):
    """One ens record whose members' only value in the window is the given minimum."""
    return {"source": source, "init_utc": init, "native_step_h": 3,
            "inst": {f"m{i}": {"2027-01-15T06:00:00Z": v} for i, v in enumerate(mins)}}


def rows(**shares):
    out = []
    for centre, (hits, n) in shares.items():
        out += [{"centre": centre, "hit": i < hits} for i in range(n)]
    return out


# ---- p_raw -------------------------------------------------------------------------------------

def test_one_vote_per_centre():
    r = baseline.p_raw(rows(noaa=(31, 31), ecmwf=(0, 51), canada=(0, 21)))
    assert r["p"] == pytest.approx(1 / 3)            # not 31/103: member counts don't weigh
    assert r["centres"]["ecmwf"]["members"] == 51


def test_ecmwf_family_cap_binds_with_one_other_centre():
    cfg = dict(config.load("events"), ecmwf_family=["ecmwf", "wn3"])
    r = baseline.p_raw(rows(ecmwf=(10, 10), wn3=(10, 10), noaa=(0, 10)), cfg)
    w = r["centres"]
    assert w["ecmwf"]["weight"] + w["wn3"]["weight"] == pytest.approx(0.5)
    assert r["p"] == pytest.approx(0.5)


def test_cap_doesnt_bind_with_three_centres():
    r = baseline.p_raw(rows(ecmwf=(10, 10), noaa=(0, 10), canada=(0, 10)))
    assert r["centres"]["ecmwf"]["weight"] == pytest.approx(1 / 3)


def test_members_without_value_ignored_and_none_when_empty():
    assert baseline.p_raw([{"centre": "noaa", "hit": None}]) is None
    r = baseline.p_raw([{"centre": "noaa", "hit": True}, {"centre": "noaa", "hit": None}])
    assert r["p"] == 1.0 and r["centres"]["noaa"]["members"] == 1


# ---- NBM CDF -----------------------------------------------------------------------------------

def test_cdf_matches_normal_when_percentiles_are_normal():
    nd = NormalDist(270.0, 2.0)
    pcts = {k: nd.inv_cdf(k / 100) for k in (5, 10, 25, 50, 75, 90, 95)}
    for x in (266.0, 269.0, 270.0, 272.5, 274.0):
        assert baseline.cdf_from_percentiles(pcts, x) == pytest.approx(nd.cdf(x), abs=1e-6)
    # beyond the ends: extended along the end segment (still normal here)
    assert baseline.cdf_from_percentiles(pcts, 263.0) == pytest.approx(nd.cdf(263.0), abs=1e-6)


def test_cdf_ties_and_crossings():
    snow = {5: 0.0, 10: 0.0, 25: 0.0, 50: 0.0, 75: 0.02, 90: 0.06, 95: 0.10}
    F = baseline.cdf_from_percentiles(snow, 0.0254)
    assert 0.75 < F < 0.90
    assert baseline.cdf_from_percentiles({5: 1.0, 10: 0.9, 50: 2.0}, 1.5) is not None
    assert baseline.cdf_from_percentiles({50: 1.0}, 1.0) is None


def nbm(pcts, start="2027-01-15T00:00:00Z", end="2027-01-15T12:00:00Z"):
    return {"product": "NBM MinT", "cycle_utc": "2027-01-14T12:00:00Z",
            "start_utc": start, "end_utc": end, "pcts": pcts}


def test_p_nbm_window_slack():
    e = events.parse(ev())
    pc = {50: T32, 10: T32 - 2, 90: T32 + 2}
    assert baseline.p_nbm(nbm(pc), e)[0] == pytest.approx(0.5)
    ok = nbm(pc, start="2027-01-15T01:00:00Z", end="2027-01-15T11:00:00Z")   # 1 h short each edge
    assert baseline.p_nbm(ok, e)[0] is not None
    for s, en in (("2027-01-14T23:00:00Z", "2027-01-15T12:00:00Z"),          # 1 h early start
                  ("2027-01-15T00:00:00Z", "2027-01-15T13:00:00Z")):         # 1 h past the end
        p, gap = baseline.p_nbm(nbm(pc, start=s, end=en), e)
        assert p is None and "doesn't match" in gap         # segment 12: never past the window
    far = nbm(pc, start="2027-01-15T06:00:00Z")                               # 6 h off
    p, gap = baseline.p_nbm(far, e)
    assert p is None and "doesn't match" in gap
    assert baseline.p_nbm(None, e)[0] is None


def test_p_nbm_direction():
    e_hi = events.parse(ev("air_temperature", "max", ">=", value=280.0))
    pc = {10: 276.0, 50: 278.0, 90: 280.0}
    assert baseline.p_nbm(nbm(pc), e_hi)[0] == pytest.approx(0.10, abs=1e-6)


# ---- the blend ---------------------------------------------------------------------------------

def test_blend_half_and_half():
    q = {"case": "c", "events": [ev()]}
    inputs = {"members": [ens("gefs", [T32 - 1] * 10), ens("ecmwf", [T32 + 1] * 10),
                          ens("geps", [T32 - 1] * 5 + [T32 + 1] * 5)],
              "nbm": {"E1": nbm({10: T32 - 2, 50: T32, 90: T32 + 2})}}
    (e,) = baseline.baseline(q, inputs)["events"]
    assert e["p_raw"] == pytest.approx(0.5)          # (1 + 0 + 0.5) / 3
    assert e["p_nbm"] == pytest.approx(0.5)
    assert e["p_base"] == pytest.approx(0.5) and e["basis"] == "members+nbm"
    assert e["label"] == "uncalibrated" and e["issuer"] == "baseline"


def test_members_only_and_nbm_only():
    q = {"case": "c", "events": [ev()]}
    (e,) = baseline.baseline(q, {"members": [ens("gefs", [T32 - 1] * 4)]})["events"]
    assert (e["p_base"], e["basis"]) == (1.0, "members")
    assert any("nbm" in g for g in e["gaps"])
    (e,) = baseline.baseline(q, {"nbm": {"E1": nbm({10: T32 - 2, 50: T32, 90: T32 + 2})}})["events"]
    assert e["basis"] == "nbm" and any("members" in g for g in e["gaps"])


def test_snow_is_nbm_only_even_with_members():
    q = {"case": "c", "events": [ev("snow_depth_new", "total", ">=", value=0.1524)]}
    inputs = {"members": [ens("gefs", [1.0] * 5)],
              "nbm": {"E1": nbm({10: 0.0, 50: 0.05, 90: 0.20})}}
    (e,) = baseline.baseline(q, inputs)["events"]
    assert e["basis"] == "nbm" and e["p_raw"] is None and 0.1 < e["p_base"] < 0.5
    assert not any("members" in g for g in e["gaps"])


def test_unsupported_event_has_no_baseline():
    q = {"case": "c", "events": [ev("precip_type", "any", ">=", value=1)]}
    (e,) = baseline.baseline(q, {})["events"]
    assert e["p_base"] is None and e["gaps"]


def test_offstep_source_dropped_whole():
    bad = {"source": "gefs", "init_utc": "2027-01-14T00:00:00Z", "native_step_h": 3,
           "inst": {"m": {"2027-01-15T04:00:00Z": 270.0}}}
    rec = baseline.baseline({"case": "c", "events": [ev()]}, {"members": [bad]})
    assert rec["gaps"] and rec["events"][0]["p_base"] is None


def test_cli_writes_once_and_staff_reads_it(tmp_path, monkeypatch, capsys):
    from bb import case as bbcase, staff
    monkeypatch.setattr(bbcase, "cases_root", lambda root=None: tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    d = tmp_path / "c1"
    d.mkdir()
    q = {"case": "c1", "asked_utc": "2027-01-14T12:00:00Z", "tier": "standard",
         "playbook": "overnight_low", "events": [ev()]}
    (d / "question.json").write_text(json.dumps(q))
    run = "r20270114T120000Z"
    inp = tmp_path / "in.json"
    inp.write_text(json.dumps({"members": [ens("gefs", [T32 - 1] * 4)]}))
    assert baseline.main(["--case", "c1", "--run", run, "--inputs", str(inp)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["events"][0]["p_base"] == 1.0
    assert baseline.main(["--case", "c1", "--run", run, "--inputs", str(inp)]) == 1   # never overwritten
    capsys.readouterr()
    # bb staff picks the baseline up: p_base 1.0 is settled, so no Ensemble under 2 days
    seen = {}
    monkeypatch.setattr(staff, "staff", lambda q, **kw: seen.update(kw) or {"ok": True})
    assert staff.main(["--case", "c1", "--run", run]) == 0
    assert seen["p_base"] == [1.0]


def test_cli_exits_4_when_no_event_has_a_number(tmp_path, monkeypatch, capsys):
    """Desk reliability segment 1: Rain A's baseline printed all-null events and exited 0, so the
    whole team met on a case code could never number. Now: baseline.json is still written (it is
    the record), but the exit is 4 and the output says NO NUMBER."""
    from bb import case as bbcase
    monkeypatch.setattr(bbcase, "cases_root", lambda root=None: tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    d = tmp_path / "c2"
    d.mkdir()
    q = {"case": "c2", "asked_utc": "2027-01-14T12:00:00Z", "tier": "standard",
         "playbook": "overnight_low", "events": [ev("precip_type", "any", ">=", value=1)]}
    (d / "question.json").write_text(json.dumps(q))
    run = "r20270114T120000Z"
    inp = tmp_path / "in.json"
    inp.write_text(json.dumps({}))
    assert baseline.main(["--case", "c2", "--run", run, "--inputs", str(inp)]) == baseline.NO_NUMBER
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and out["no_number"] is True and "no event" in out["error"]
    assert (d / "runs" / run / "baseline.json").is_file()


def test_cli_exits_0_when_one_event_of_two_has_a_number(tmp_path, monkeypatch, capsys):
    from bb import case as bbcase
    monkeypatch.setattr(bbcase, "cases_root", lambda root=None: tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    d = tmp_path / "c3"
    d.mkdir()
    q = {"case": "c3", "asked_utc": "2027-01-14T12:00:00Z", "tier": "standard", "playbook": "overnight_low",
         "events": [ev(), ev("precip_type", "any", ">=", value=1, id_="E2")]}
    (d / "question.json").write_text(json.dumps(q))
    inp = tmp_path / "in.json"
    inp.write_text(json.dumps({"members": [ens("gefs", [T32 - 1] * 4)]}))
    assert baseline.main(["--case", "c3", "--run", "r20270114T120000Z", "--inputs", str(inp)]) == 0
