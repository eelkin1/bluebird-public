"""Frozen eval cases (level 3.4 segment 10): capture once, replay by command, never overwrite."""

import json
import shutil
from pathlib import Path

import pytest

from bb import config, evalcase

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for d in ("config", ".claude/agents"):
        shutil.copytree(ROOT / d, tmp_path / d)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    config.load.cache_clear() if hasattr(config.load, "cache_clear") else None
    case = tmp_path / "cases" / "c1"
    (case / "runs" / "r1").mkdir(parents=True)
    (case / "data").mkdir()
    q = json.loads((ROOT / "cases" / "rdu-freeze-20261207-2" / "question.json").read_text())
    q["case"] = "c1"
    (case / "question.json").write_text(json.dumps(q))
    (case / "runs" / "r1" / "baseline.json").write_text('{"events": []}')
    (case / "runs" / "r1" / "baseline_inputs.json").write_text("{}")
    return tmp_path


def fake_runner(calls, data_dir):
    def run(argv):
        calls.append(argv)
        (data_dir / f"{len(calls):012x}.json").write_text("{}")
        return (2, "bb: boom") if argv[0] == "sounding" else (0, f"table for {argv[0]}")
    return run


def test_built_seats_are_those_with_agent_files(repo):
    assert set(evalcase.built_seats()) >= {"ensemble-analyst", "local-analyst", "mesoscale-analyst",
                                           "observations-analyst", "red-team"}     # + level 4.4b seats


def test_place_key_matches_by_coordinates(repo):
    q = json.loads((repo / "cases" / "c1" / "question.json").read_text())
    assert evalcase.place_key(q) == "krdu"


def test_norm_drops_case():
    assert evalcase.norm(["obs", "--place", "krdu", "--case", "x", "--hours", "12"]) == \
        "obs --place krdu --hours 12"
    assert evalcase.norm(["runs", "--case=x"]) == "runs"


def test_freeze_captures_every_seat_command_once(repo):
    calls = []
    meta = evalcase.freeze("c1", "r1", "f1", runner=fake_runner(calls, repo / "cases" / "frz-f1" / "data"))
    dest = repo / "evals" / "frozen" / "f1"
    replay = json.loads((dest / "replay.json").read_text())
    wanted = set()
    for seat in meta["seats"]:
        for raw in evalcase.seat_commands(seat):
            wanted.add(evalcase.norm(evalcase.fill(raw, "frz-f1", "krdu", "E1").split()[1:]))
    assert set(replay) == wanted and len(calls) == len(wanted)       # shared commands run once
    assert all("<" not in k for k in replay)                         # every placeholder filled
    assert meta["asked_utc"] == "2026-12-07T18:41:05Z" and meta["place"] == "krdu"
    assert meta["failed"] == [k for k in sorted(replay) if k.startswith("sounding")]
    row = replay["sounding --point krdu"]
    assert row["exit"] == 2 and "red-team" in row["seats"] and "local-analyst" in row["seats"]
    assert all(len(r["data"]) == 1 for r in replay.values())
    assert not (repo / "cases" / "frz-f1").exists()                    # scratch removed
    assert list((repo / "cases" / "c1" / "data").iterdir()) == []      # real case untouched
    assert len(list((dest / "data").iterdir())) == len(replay)
    for f in ("question.json", "runs/baseline.json", "runs/baseline_inputs.json", "frozen.json"):
        assert (dest / f).is_file()
    assert evalcase.lookup(dest, ["sounding", "--point", "krdu", "--case", "eval-x"])["exit"] == 2
    assert evalcase.lookup(dest, ["obs", "--place", "kbos"]) is None   # not captured: a gap


def test_freeze_never_overwrites_and_needs_a_baseline(repo):
    data = repo / "cases" / "frz-f1" / "data"
    evalcase.freeze("c1", "r1", "f1", runner=fake_runner([], data))
    with pytest.raises(ValueError, match="never overwritten"):
        evalcase.freeze("c1", "r1", "f1", runner=fake_runner([], data))
    data = repo / "cases" / "frz-f2" / "data"
    (repo / "cases" / "c1" / "runs" / "r1" / "baseline.json").unlink()
    with pytest.raises(ValueError, match="no baseline"):
        evalcase.freeze("c1", "r1", "f2", runner=fake_runner([], data))


def test_recapture_only_failed_model_output(repo):
    data = repo / "cases" / "frz-f1" / "data"
    evalcase.freeze("c1", "r1", "f1", runner=fake_runner([], data))
    dest = repo / "evals" / "frozen" / "f1"
    with pytest.raises(ValueError, match="not a failed entry"):
        evalcase.recapture("f1", "point --place krdu", runner=lambda a: (0, "x"))
    replay = json.loads((dest / "replay.json").read_text())
    replay["point --place krdu"]["exit"] = 2
    replay["obs --place krdu --hours 12 --at krdu"]["exit"] = 2
    (dest / "replay.json").write_text(json.dumps(replay))
    with pytest.raises(ValueError, match="may not be re-captured"):
        evalcase.recapture("f1", "obs --place krdu --hours 12 --at krdu", runner=lambda a: (0, "x"))

    def run(argv):
        (repo / "cases" / "frz-f1" / "data" / "abc.json").write_text("{}")
        return 0, "table"
    row = evalcase.recapture("f1", "point --place krdu", runner=run)
    assert row["exit"] == 0 and row["recaptured"]["was"]["exit"] == 2 and row["data"] == ["abc.json"]
    assert (dest / "data" / "abc.json").exists() and not (repo / "cases" / "frz-f1").exists()
    assert "point --place krdu" not in json.loads((dest / "frozen.json").read_text())["failed"]


def test_canon_ignores_order_aliases_and_case():
    a = evalcase.canon(["obs", "--place", "krdu", "--hours", "12", "--at", "krdu", "--case", "x"])
    b = evalcase.canon(["obs", "--at=krdu", "--case", "y", "--place", "krdu", "--hours", "12"])
    assert a == b
    assert evalcase.canon(["initcheck", "--point", "krdu"]) == evalcase.canon(["initcheck", "--place", "krdu"])
    assert evalcase.canon(["climo", "rates"]) != evalcase.canon(["climo", "fetch"])


def test_replay_mode_answers_from_the_frozen_case(repo):
    from bb import cli
    shutil.copytree(ROOT / "ops" / "policy", repo / "ops" / "policy")
    evalcase.freeze("c1", "r1", "f1", runner=fake_runner([], repo / "cases" / "frz-f1" / "data"))
    assert evalcase.replay_for(["point", "--place", "krdu"]) is None          # no eval active
    (repo / "evals" / "active.json").write_text('{"case": "eval-c1", "frozen": "f1"}')
    assert evalcase.replay_for(["point", "--case", "eval-c1", "--place", "krdu"]) == (0, "table for point")
    code, text = evalcase.replay_for(["point", "--place", "kbos"])
    assert code == 2 and "name it in gaps" in text
    assert evalcase.replay_for(["staff", "--case", "x"]) is None               # not a seat command
    assert cli.main(["official", "--place", "krdu", "--afd", "--case", "eval-c1"]) == 0
    with pytest.raises(ValueError, match="eval is active"):
        evalcase.freeze("c1", "r1", "f9")


def test_add_sounding_is_computed_as_of_the_case_clock(repo):
    """Level 4.4b: soundings at a Boston-area case come from the cycles that existed when it was asked."""
    from pathlib import Path as _P
    fix = _P(__file__).parent / "fixtures" / "bufkit"
    body = sorted(fix.glob("*.buf"))[0].read_bytes()
    name = "kbos-snow-start"
    shutil.copytree(ROOT / "evals" / "frozen" / name, repo / "evals" / "frozen" / name)
    rp = repo / "evals" / "frozen" / name / "replay.json"
    rp.write_text(json.dumps({k: v for k, v in json.loads(rp.read_text()).items() if k != "sounding --point kbos"}))
    meta = json.loads((repo / "evals" / "frozen" / name / "frozen.json").read_text())
    asked = meta["asked_utc"]
    seen = []

    def getter(url, r=None):
        seen.append(url)
        return body
    out = evalcase.add_sounding(name, "kbos", getter=getter)
    ymd = asked[:10].replace("-", "/")
    assert seen and all("_kbos.buf" in u for u in seen) and ymd in seen[0]
    replay = json.loads((repo / "evals" / "frozen" / name / "replay.json").read_text())
    row = replay["sounding --point kbos"]
    assert row["added"]["as_of_utc"] == asked and row["exit"] == out["exit"]
    with pytest.raises(ValueError):
        evalcase.add_sounding(name, "kbos", getter=getter)
    assert evalcase.lookup(repo / "evals" / "frozen" / name, ["sounding", "--point", "kbos", "--case", "x"]) is not None


def test_add_sounding_refuses_a_throttled_fetch(repo):
    from bb import net
    name = "kbos-snow-start"
    shutil.copytree(ROOT / "evals" / "frozen" / name, repo / "evals" / "frozen" / name, dirs_exist_ok=True)
    before = (repo / "evals" / "frozen" / name / "replay.json").read_text()

    def getter(url, r=None):
        raise net.Throttled("iem: HTTP 429 twice this run")
    with pytest.raises(ValueError, match="throttled"):
        evalcase.add_sounding(name, "kbos", getter=getter, redo=True)
    assert (repo / "evals" / "frozen" / name / "replay.json").read_text() == before
