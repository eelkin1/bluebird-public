"""bb.canada and bb.snowbranch: the Canadian ensemble kept, and the trial's own branch. Offline."""
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from bb import canada, config, snowbranch

BODY = (Path(__file__).parent / "fixtures" / "snow" / "cmc_gep01_f024.grib2").read_bytes()
RUN = datetime(2026, 12, 25, tzinfo=UTC)


@pytest.fixture()
def small(monkeypatch, tmp_path):
    monkeypatch.setattr(canada, "HOME", tmp_path / "canada")
    c = config.load("snowtrial")
    c = {**c, "canada": {**c["canada"], "perturbed": 2, "to_h": 12}}
    monkeypatch.setattr(canada, "cfg", lambda: c)
    return c


def test_the_places_are_the_ones_the_locked_rules_name():
    p = config.load("snowtrial")["places"]
    assert len(p) == 56 and sum(x[6] for x in p) == 44
    assert not {"HYA", "SFO", "SAN", "MSY"} & {x[0] for x in p}
    assert {x[0] for x in p if not x[6]} == set("GRR BTV ORH PVD PWM MFR BIS FSD BOI GJT AVL MOB".split())


def test_a_cut_out_is_read_the_right_way_up():
    d = canada.fields(BODY)
    la, lo, high = d["0-0-4@heightAboveGround2"]
    assert (la.min(), la.max(), lo.min(), lo.max()) == (24, 50, -126, -66)
    south, north = canada.at(d["0-0-4@heightAboveGround2"], [(40, -75), (45, -75)])
    assert south > north and 230 < north < 290      # a December day: colder in the north
    assert high.shape == (53, 121)
    assert np.isnan(d["0-1-11@surface0"][2]).any()        # no snow depth over the sea


def test_a_day_is_kept_whole_and_comes_back(small, tmp_path):
    asked = []

    def get(u):
        asked.append(u)
        if "gep02" in u and "f012" in u:
            raise OSError("gone")
        return BODY
    d = canada.pull(RUN, get)
    assert len(asked) == 6 + 1                       # the missing piece is asked for twice
    assert d["got"].tolist() == [[True, True], [True, True], [True, False]]
    assert not any("isobaricInhPa50" == f.split("@")[1] for f in d["fields"])
    canada.write(d, tmp_path / "x.npz.xz")
    r = canada.read(tmp_path / "x.npz.xz")
    f, bos = canada.fields(BODY), r["airports"].index("BOS")
    want = canada.at(f["0-1-8@surface0"], [(42.3606, -71.0097)])[0]
    assert r["air"][r["fields"].index("0-1-8@surface0"), 0, 0, bos] == pytest.approx(want, rel=1e-3)
    k = r["points"].index([42.5, -71.0])
    assert r["town"][2, 1, 1, k] == pytest.approx(canada.at(f["0-0-4@heightAboveGround2"], [(42.5, -71)])[0], abs=0.051)
    assert np.isnan(r["town"][:, 2, 1]).all() and np.isnan(r["air"][:, 2, 1]).all()


def test_a_call_that_runs_out_of_time_goes_on_where_it_stopped(small, monkeypatch):
    asked, t = [], [0.0]

    def get(u):
        asked.append(u)
        t[0] += 10
        return BODY
    c = {**small, "canada": {**small["canada"], "workers": 1}}
    monkeypatch.setattr(canada, "cfg", lambda: c)
    real = canada.pull
    monkeypatch.setattr(canada, "pull", lambda run, get=None, limit_s=None: real(run, get, clock=lambda: t[0], limit_s=limit_s))
    assert canada.save(RUN.date(), get, limit_s=25) == (None, 0.5)
    p, share = canada.save(RUN.date(), get, limit_s=100)
    assert share == 1 and len(asked) == 6 == len(set(asked))
    assert canada.read(p)["got"].all() and not (canada.HOME / "parts" / "20261225T00Z").exists()


def test_a_server_error_page_is_a_missing_piece(small):
    assert not canada.pull(RUN, lambda u: b"<html>busy</html>")["got"].any()
    with pytest.raises(ValueError):
        canada.fields(BODY[:-10])


def git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture()
def repo(tmp_path):
    git(tmp_path, "init", "-q", "--bare", "far.git")
    git(tmp_path, "init", "-q", "near")
    git(tmp_path / "near", "remote", "add", "origin", str(tmp_path / "far.git"))
    return tmp_path / "near"


def test_the_branch_only_ever_grows(repo):
    assert snowbranch.tip(repo) is None and snowbranch.names(repo=repo) == []
    snowbranch.add({"a/1.json": b"one"}, "first", repo)
    two = snowbranch.add({"a/2.json": b"two", "a/1.json": b"one"}, "second", repo)
    assert snowbranch.names("a/", repo) == ["a/1.json", "a/2.json"]
    assert snowbranch.read(["a/1.json"], repo) == {"a/1.json": b"one"}
    assert snowbranch.add({"a/1.json": b"one"}, "again", repo) == two
    with pytest.raises(snowbranch.Exists):
        snowbranch.add({"a/1.json": b"changed"}, "no", repo)
    assert git(repo, "status", "--porcelain") == ""        # the checkout is never touched
    assert git(repo.parent / "far.git", "rev-list", "--count", snowbranch.branch()).strip() == "2"


def test_two_writers_at_once_both_get_in(repo, tmp_path):
    snowbranch.add({"a": b"1"}, "first", repo)
    git(tmp_path, "clone", "-q", str(tmp_path / "far.git"), "other")
    real, fired = snowbranch._git, []

    def between(args, cwd, env=None, data=None):
        if args[0] == "push" and cwd == repo and not fired:
            fired.append(1)
            snowbranch.add({"b": b"2"}, "other", tmp_path / "other")
        return real(args, cwd, env, data)
    snowbranch._git, keep = between, real
    try:
        snowbranch.add({"c": b"3"}, "mine", repo, sleep=lambda s: None)
    finally:
        snowbranch._git = keep
    assert snowbranch.names(repo=repo) == ["a", "b", "c"]
