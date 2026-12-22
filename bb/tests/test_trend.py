"""Guidance history and bb trend (level 3.4 seg 5). Records come from the real desk run
rdu-freeze-20261207-2 / d20261207T184242Z (ECMWF had failed: 503); later cycles are synthetic."""

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bb import cli, config, guidance, trend

FIX = Path(__file__).parent / "fixtures" / "trend"
CASE, RUN = "rdu-freeze-20261207-2", "d20261207T184242Z"
NOW = datetime(2026, 12, 7, 18, 45, tzinfo=timezone.utc)


def load(name):
    return json.loads((FIX / name).read_text())


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("BLUEBIRD_RUN_ID", RUN)
    rdir = tmp_path / "cases" / CASE / "runs" / RUN
    rdir.mkdir(parents=True)
    shutil.copy(FIX / "question.json", tmp_path / "cases" / CASE / "question.json")
    for f in ("baseline.json", "baseline_inputs.json"):
        shutil.copy(FIX / f, rdir / f)
    return tmp_path


def test_records_from_the_real_run():
    recs = guidance.records(load("question.json"), load("baseline_inputs.json"), load("baseline.json"), RUN, NOW)
    by = {r["system"]: r for r in recs}
    assert set(by) == {"noaa", "canada", "nbm", "baseline"}          # ecmwf failed that run
    assert by["noaa"]["members"] == 31 and by["canada"]["members"] == 21
    assert by["canada"]["p"] == pytest.approx(1 / 21, abs=1e-4)
    assert by["noaa"]["pcts"]["10"] <= by["noaa"]["pcts"]["50"] <= by["noaa"]["pcts"]["90"]
    assert by["baseline"]["p"] == pytest.approx(load("baseline.json")["events"][0]["p_base"], abs=1e-4)
    assert by["nbm"]["cycle_utc"] == "2026-12-07T06:00:00Z" and len({r["sig"] for r in recs}) == 1


def test_percentile_is_nearest_rank_not_interpolated():
    assert guidance.pct([1.0, 2.0, 3.0, 4.0], 50) == 2.0
    assert guidance.pct([1.0, 2.0, 3.0, 4.0], 90) == 4.0 and guidance.pct([5.0], 10) == 5.0


def test_record_writes_run_unique_jsonl(root):
    path, n = guidance.record(CASE, RUN, NOW)
    assert path == root / "ledger" / "guidance" / "2026" / "12" / "07" / f"{RUN}.jsonl" and n == 4
    assert len(path.read_text().splitlines()) == 4


def add_cycle(root, cycle, p_noaa, recorded, run):
    """A later run of the same event: copy the real records, change cycle and NOAA's share."""
    recs = guidance.records(load("question.json"), load("baseline_inputs.json"), load("baseline.json"), run, NOW)
    path = root / "ledger" / "guidance" / "2026" / "12" / "07" / f"{run}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        for r in recs:
            r = r | {"cycle_utc": cycle, "recorded_utc": recorded, "run": run}
            if r["system"] == "noaa":
                r["p"] = p_noaa
            f.write(json.dumps(r) + "\n")


def test_trend_series_shapes_and_latest_wins(root):
    for i, (cyc, p) in enumerate([("2026-12-06T00:00:00Z", 0.10), ("2026-12-06T12:00:00Z", 0.20),
                                  ("2026-12-07T00:00:00Z", 0.10), ("2026-12-07T12:00:00Z", 0.20)]):
        add_cycle(root, cyc, p, f"2026-12-07T1{i}:00:00Z", f"d20261207T1{i}0000Z")
    add_cycle(root, "2026-12-07T12:00:00Z", 0.22, "2026-12-07T18:00:00Z", "d20261207T180000Z")  # re-run, same cycle
    d, gaps = trend.trend(CASE, "E1", 6, "probability", NOW)
    noaa = d["systems"]["noaa"]
    assert gaps == [] and [x["value"] for x in noaa["runs"]] == [0.10, 0.20, 0.10, 0.22]
    assert noaa["shape"] == "sawtooth" and d["systems"]["canada"]["shape"] == "steady"
    d3, _ = trend.trend(CASE, "E1", 2, "probability", NOW)
    assert len(d3["systems"]["noaa"]["runs"]) == 2
    dm, _ = trend.trend(CASE, "E1", 6, "median", NOW)
    assert set(dm["systems"]) == {"noaa", "canada"}


@pytest.mark.parametrize("vals,shape", [([0.1, 0.12, 0.15], "climbing"), ([0.3, 0.25, 0.2], "falling"),
                                         ([0.1, 0.3], "jump"), ([0.1, 0.11, 0.1], "steady"),
                                         ([0.1, 0.17, 0.15], "mixed"), ([0.2], "one run")])
def test_shapes(vals, shape):
    assert trend.shape(vals, config.load("trend")) == shape


def test_no_history_is_a_gap_and_run_prints(root):
    code, text = trend.run(CASE, "E1", 6, "probability", NOW)
    assert code == 1 and "no guidance history yet" in text
    guidance.record(CASE, RUN, NOW)
    code, text = trend.run(CASE, "E1", 6, "probability", NOW)
    assert code == 0 and "noaa:" in text and "[one run]" in text


def test_cli_errors(root, capsys):
    assert cli.main(["trend", "--event", "E9", "--case", CASE]) == 2
    assert "no event" in capsys.readouterr().err
    assert cli.main(["trend", "--event", "E1"]) == 2


def test_hook_seats_read_trend_but_cannot_record(monkeypatch):
    import importlib.util
    r = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("sp_tr", r / "ops" / "hooks" / "seat_policy.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    policy = sp.load_policy()
    for seat in ("ensemble-analyst", "red-team"):
        sp.check_bash(seat, policy["seats"][seat], policy,
                      {"command": "uv run --frozen bb trend --event E1 --case c1 --runs 6 --as probability"})
        with pytest.raises(sp.Deny):
            sp.check_bash(seat, policy["seats"][seat], policy, {"command": "uv run --frozen bb guidance record --case c1 --run r"})
    monkeypatch.setenv("BLUEBIRD_ROLE", "run")
    assert sp.decide({"tool_name": "Bash", "tool_input": {"command": "uv run --frozen python -m bb.guidance record --case c1 --run d20261207T184242Z"},
                      "cwd": str(r)}) is None
