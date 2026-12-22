"""bb runs (level 3.4 seg 2)"""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bb import config, modelruns

FIX = json.loads((Path(__file__).parent / "fixtures" / "runs" / "live_20261207.json").read_text())
NOW = datetime.strptime(FIX["now_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def replay(responses):
    def getter(url, rng=None):
        r = responses.get(url)
        if r is None or "error" in r:
            raise OSError(f"404 {url}")
        return r["text"].encode() if "text" in r else b"x" * r["bytes"]
    return getter


def test_replay_of_live_probe_matches_what_was_seen():
    rows, gaps = modelruns.check(NOW, getter=replay(FIX["responses"]))
    assert rows == FIX["rows"] and gaps == []
    by = {r["model"]: r for r in rows}
    assert by["ecmwf"]["present_utc"] == "2026-12-07T00:00:00Z"      # 12Z not due until 19:48
    assert by["geps"]["status"] == "ok" and by["hrrr"]["status"] == "ok"


def test_expected_cycle_missing_is_late_with_catch_up(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    resp = {u: r for u, r in FIX["responses"].items() if "gefs.20261207/12" not in u}
    spec = config.load("runs")["products"]["gefs"]
    resp[modelruns.marker_url(spec, datetime(2026, 12, 7, 6, tzinfo=timezone.utc), config.load("models"))] = {"bytes": 32}
    code, text = modelruns.run(NOW, getter=replay(resp), only=["gefs"])
    assert code == 1 and "late" in text and "catch-up at 2026-12-07T20:0" in text
    rec = json.loads(next((tmp_path / "cases" / "scratch" / "data").glob("*.json")).read_text())
    assert rec["data"]["models"][0]["present_utc"] == "2026-12-07T06:00:00Z"
    assert rec["data"]["catch_up_utc"] and rec["data"]["all_present"] is False


def test_nothing_in_lookback_and_failed_probe_are_gaps_not_crashes():
    rows, gaps = modelruns.check(NOW, getter=replay({}), only=["gfs", "geps"])
    st = {r["model"]: r["status"] for r in rows}
    assert st == {"gfs": "none", "geps": "unknown"}
    assert any(g.startswith("gfs: no cycle") for g in gaps) and any(g.startswith("geps:") for g in gaps)


def test_early_arrival_counts_as_ok():
    spec = {"marker": "ecmwf_enfo", "fhour": 144, "cycles": ["00", "12"], "expect_h": 7.8}
    assert modelruns.expected(spec, NOW, 30) == datetime(2026, 12, 7, 0, tzinfo=timezone.utc)
    assert modelruns.candidates(spec, NOW, 30)[0] == datetime(2026, 12, 7, 12, tzinfo=timezone.utc)


def test_config_markers_and_measured_delays():
    cfg, models = config.load("runs"), config.load("models")
    guess = models["availability_guess_h"]
    for name, spec in cfg["products"].items():
        if spec.get("source") != "open_meteo_meta":
            assert spec["marker"] in models["availability_files"], name
    assert cfg["products"]["gfs"]["expect_h"] == guess["gfs"]
    assert cfg["products"]["urma"]["expect_h"] == guess["urma"]
    assert cfg["products"]["ecmwf"]["expect_h"] == models["ens"]["sources"]["ecmwf"]["availability_h"]
    assert cfg["catch_up_min"] == 60                                     # section 6


def test_cli_passthrough_and_unknown_product(capsys):
    from bb import cli
    assert cli.main(["runs", "--only", "nope"]) == 2
    assert "unknown product" in capsys.readouterr().err


def test_hook_allows_bb_runs_in_run_role(monkeypatch):
    import importlib.util
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("sp_runs", root / "ops" / "hooks" / "seat_policy.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    monkeypatch.setenv("BLUEBIRD_ROLE", "run")
    for cmd in ("uv run --frozen python -m bb runs --case c1", "uv run --frozen python -m bb.modelruns --only gefs"):
        assert sp.decide({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(root)}) is None


def test_seats_with_runs_in_their_row_may_run_it():
    import importlib.util
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("sp_runs2", root / "ops" / "hooks" / "seat_policy.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    policy = sp.load_policy()
    row = policy["seats"]["ensemble-analyst"]
    sp.check_bash("ensemble-analyst", row, policy, {"command": "uv run --frozen bb runs --case c1"})
    assert sp.parse_bb("uv run --frozen bb runs --only gefs,ecmwf") == ["runs", "--only", "gefs,ecmwf"]
