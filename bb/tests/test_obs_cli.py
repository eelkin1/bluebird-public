"""bb obs / nbm / official / show: parsers on recorded fixtures, commands offline."""

import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from bb import cli, config, net, nbm, obs, output, units, vtec

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 1, 25, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("BLUEBIRD_RUN_ID", "t20260125T120000Z")
    monkeypatch.setenv("BLUEBIRD_CASE", "test-case")
    net.reset_default(net.Session(None, use_cache=False, opener=lambda r, t: (_ for _ in ()).throw(AssertionError("network"))))
    yield tmp_path
    net.reset_default(None)


def saved(tmp_path):
    files = list((tmp_path / "cases" / "test-case" / "data").glob("*.json"))
    assert len(files) == 1
    return json.loads(files[0].read_text())


def asos_text():
    return (FIX / "iem" / "asos_rdu_20260125T00_12Z.csv").read_text()


def test_parse_asos_si_and_flags():
    rows = obs.parse_asos(asos_text(), routine_minute=51)
    first = rows[0]
    assert first["valid_utc"] == "2026-01-25T00:51:00Z" and first["routine"]
    assert first["t2m_k"] == pytest.approx(units.f_to_k(22))
    assert first["wind_ms"] == pytest.approx(units.to_si(11, "kt", "speed"))
    assert first["gust_ms"] is None and first["sky_cover"] == 1.0
    special = rows[1]
    assert not special["routine"] and special["trace"] and special["precip_since_routine_m"] == 0.0
    assert all(r["t2m_k"] > 200 for r in rows)


def test_asos_url_has_no_secrets_and_fixed_host():
    u = obs.asos_url("RDU", NOW, NOW)
    assert u.startswith("https://mesonet.agron.iastate.edu/") and "station=RDU" in u


def test_bb_obs(sandbox, monkeypatch, capsys):
    monkeypatch.setattr(obs, "asos", lambda place, s, e, **k: {"station": "RDU", "place": place, "rows": obs.parse_asos(asos_text(), 51)})
    monkeypatch.setattr(cli.analysis, "point", lambda kind, valid, lat, lon, **kw: {
        "kind": kind, "valid_utc": valid.strftime("%Y%m%d%H00"), "t2m_k": 266.0, "td2m_k": 260.0,
        "wind10m_ms": 3.0, "gust10m_ms": 5.0, "tcdc_pct": 100.0, "grid_km": 1.25})
    assert cli.main(["obs", "--hours", "12"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("bb obs · IEM ASOS krdu")
    assert "22°F" in out and "RTMA at kville" in out and "19°F" in out
    assert len(out.splitlines()) <= output.MAX_LINES
    rec = saved(sandbox)
    assert rec["data"]["asos"]["station"] == "RDU" and rec["run"]["run_id"] == "t20260125T120000Z"


def test_bb_obs_throttled_names_gap(sandbox, monkeypatch, capsys):
    def boom(*a, **k):
        raise net.Throttled("iem: HTTP 429 twice this run")
    monkeypatch.setattr(obs, "asos", boom)
    assert cli.main(["obs", "--analysis", "none"]) == 0
    assert "gaps: asos: iem: HTTP 429 twice this run" in capsys.readouterr().out
    assert saved(sandbox)["gaps"]


def test_bb_nbm(sandbox, monkeypatch, capsys):
    def fake_pull(cycle, place, fhours, pcts, **kw):
        rows = [{"fhour": f, "percentile": p, "value_k": 270.0 + p / 10, "valid_utc": f"2026012{f % 10}0000"}
                for f in fhours for p in pcts]
        return type("R", (), {"rows": rows})()
    monkeypatch.setattr(nbm, "pull_percentiles", fake_pull)
    assert cli.main(["nbm", "--cycle", "20260125T12Z"]) == 0
    out = capsys.readouterr().out
    assert "run 2026-01-25T12:00:00Z" in out.splitlines()[0]
    rec = saved(sandbox)
    assert rec["native_step_h"] == 1.0 and rec["data"]["cycle"] == "20260125T12Z"
    assert rec["data"]["series"][0]["fhour"] == 11  # 23Z = 18:00 EST
    assert set(rec["data"]["series"][0]) >= {"p5_k", "p50_k", "p95_k"}


def test_bb_nbm_rejects_bad_cycle():
    with pytest.raises(SystemExit):
        cli.main(["nbm", "--cycle", "../x"])


def test_bb_official_warnings(sandbox, monkeypatch, capsys):
    data = (FIX / "vtec" / "ncz025_20260120_20260205.json").read_bytes()
    real = vtec.events
    monkeypatch.setattr(vtec, "events", lambda ugc, s, e, getter=None, **k: (
        real(ugc, s, e, getter=lambda u, r: data) if ugc == "NCZ025" else []))
    assert cli.main(["official", "--warnings"]) == 0
    out = capsys.readouterr().out
    assert "Winter Storm Warning" in out
    rec = saved(sandbox)
    assert all(e["issue_utc"].endswith("Z") for e in rec["data"]["events"])


def test_bb_show_slices(sandbox, monkeypatch, capsys):
    monkeypatch.setattr(obs, "asos", lambda place, s, e, **k: {"station": "RDU", "place": place, "rows": obs.parse_asos(asos_text(), 51)})
    cli.main(["obs", "--analysis", "none"])
    ref = saved(sandbox)["ref"]
    capsys.readouterr()
    assert cli.main(["show", ref, "--path", "data.asos.rows.0"]) == 0
    out = capsys.readouterr().out
    assert '"valid_utc": "2026-01-25T00:51:00Z"' in out
    cli.main(["show", ref, "--path", "data.asos.rows"])
    out = capsys.readouterr().out
    assert len(out.splitlines()) <= output.MAX_LINES and "t2m_k" in out
    with pytest.raises(SystemExit):
        cli.main(["show", ref, "--path", "data.nope"])


def test_case_flag_before_or_after_subcommand(sandbox, monkeypatch, capsys):
    monkeypatch.setattr(obs, "asos", lambda place, s, e, **k: {"station": "RDU", "place": place, "rows": []})
    cli.main(["--case", "c-one", "obs", "--analysis", "none"])
    cli.main(["obs", "--analysis", "none", "--case", "c-two"])
    assert (sandbox / "cases" / "c-one" / "data").is_dir() and (sandbox / "cases" / "c-two" / "data").is_dir()


def test_session_start_writes_bb_launcher(tmp_path):
    import subprocess
    repo = Path(__file__).resolve().parents[2]
    proj = tmp_path / "proj"
    (proj / ".venv" / "bin").mkdir(parents=True)
    for f in ("uv.lock", "pyproject.toml"):
        (proj / f).write_text("")
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "uv").write_text("#!/bin/sh\nexit 0\n")
    (fake / "uv").chmod(0o755)
    env = {"PATH": f"{fake}:/usr/bin:/bin", "CLAUDE_PROJECT_DIR": str(proj),
           "BLUEBIRD_SESSION_MARKER": str(tmp_path / "m.json")}
    subprocess.run(["bash", str(repo / "ops/hooks/session_start.sh")], env=env, check=True, capture_output=True)
    launcher = (proj / ".venv" / "bin" / "bb").read_text()
    assert f'"{proj}/.venv/bin/python" -m bb "$@"' in launcher
    assert json.loads((tmp_path / "m.json").read_text())["uv_sync"] == "ok"
