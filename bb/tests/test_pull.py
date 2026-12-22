"""bb pull: runs every step, keeps going past failures, writes one summary with the refs."""

import json

import pytest

from bb import cli, config, net, output, runmeta


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("BLUEBIRD_RUN_ID", "t20261129T220000Z")
    net.reset_default(net.Session(None, use_cache=False, opener=lambda r, t: b""))
    yield tmp_path
    net.reset_default(None)


def fake(name, gaps=(), boom=None):
    def fn(args, now=None):
        if boom:
            raise boom
        rec = output.Record(f"bb {name}", name, cli._now(), {"x": name}, runmeta.current(), gaps=list(gaps))
        return cli._finish(args, rec, [name])
    return fn


def test_pull_runs_all_steps_and_survives_a_failure(sandbox, monkeypatch, capsys):
    monkeypatch.setattr(cli, "cmd_obs", fake("obs", gaps=["econet: ECONET_HASH is not set"]))
    monkeypatch.setattr(cli, "cmd_official", fake("official"))
    monkeypatch.setattr(cli, "cmd_nbm", fake("nbm", boom=RuntimeError("no cycle")))
    monkeypatch.setattr(cli, "cmd_point", fake("point"))
    monkeypatch.setattr(cli, "cmd_ens", fake("ens"))
    code = cli.main(["--case", "l21-pull", "pull", "--full"])
    out = capsys.readouterr().out
    assert code == 1
    assert out.splitlines()[0].startswith("bb pull · bb pull (obs, official, nbm, point, ens)")
    assert "3 ok, 1 partial, 1 failed" in out and "obs gap: econet" in out
    files = list((sandbox / "cases" / "l21-pull" / "data").glob("*.json"))
    summary = [json.loads(f.read_text()) for f in files if json.loads(f.read_text())["command"] == "bb pull"][0]
    steps = {s["step"]: s for s in summary["data"]["steps"]}
    assert set(steps) == {"obs", "official", "nbm", "point", "ens"}
    assert steps["nbm"]["status"].startswith("failed: RuntimeError") and steps["nbm"]["ref"] is None
    assert all(steps[s]["ref"] for s in ("obs", "official", "point", "ens"))
    assert len(files) == 5  # four step records + the summary


def test_pull_all_ok_exits_zero(sandbox, monkeypatch, capsys):
    for n in ("obs", "official", "nbm", "point", "ens"):
        monkeypatch.setattr(cli, f"cmd_{n}", fake(n))
    assert cli.main(["pull"]) == 0
    assert "5 ok, 0 partial, 0 failed" in capsys.readouterr().out
