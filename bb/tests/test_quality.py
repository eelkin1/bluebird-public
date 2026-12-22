"""Weekly briefing-quality loop (level BQ segment 9, B7; replan addendum section 5; JC-122)."""

import json
import shutil
from pathlib import Path

import pytest
import yaml

from bb import config, quality

ROOT = Path(__file__).resolve().parents[2]


def ev(station, variable="air_temperature", statistic="min"):
    return {"id": "E1", "place": {"kind": "station", "station": station, "name": station},
            "variable": variable, "statistic": statistic,
            "threshold": {"op": "<=", "units": "K", "value": 273.0}}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    (tmp_path / "evals" / "live").mkdir(parents=True)
    shutil.copy(ROOT / "evals" / "live" / "ratings.yaml", tmp_path / "evals" / "live" / "ratings.yaml")
    monkeypatch.setattr(config, "ROOT", tmp_path)
    config.load.cache_clear()
    yield tmp_path
    config.load.cache_clear()


def add(repo, case, asked, events, standin, helpful):
    d = repo / "cases" / case
    d.mkdir(parents=True)
    (d / "question.json").write_text(json.dumps({"case": case, "asked_utc": asked, "events": events}))
    p = repo / "evals" / "live" / "ratings.yaml"
    r = yaml.safe_load(p.read_text())
    r["ratings"] = (r.get("ratings") or []) + [{"case": case, "standin": standin, "helpful": helpful}]
    p.write_text(yaml.safe_dump(r))


def test_starts_empty_and_says_too_few(repo):
    out = quality.verdict()
    assert out["verdict"] == "too_few" and out["rated"] == 0


def test_on_target_with_a_real_mix(repo):
    add(repo, "a", "2026-12-12T10:00:00Z", [ev("KRDU")], 4, True)
    add(repo, "b", "2026-12-13T10:00:00Z", [ev("KBOS", "precip_amount", "total")], 4, True)
    add(repo, "c", "2026-12-14T10:00:00Z", [ev("KRDU", "snow_depth_new", "total")], 3, False)
    out = quality.verdict()
    assert out["verdict"] == "on_target", out
    assert out["standin_4plus"] == 2 and out["helpful"] == 2


def test_only_the_last_three_count(repo):
    add(repo, "old", "2026-12-12T10:00:00Z", [ev("KBOS", "precip_amount", "total")], 5, True)
    for i, d in enumerate(("13", "14", "15")):
        add(repo, f"n{i}", f"2026-12-{d}T10:00:00Z", [ev("KBOS", "precip_amount", "total")], 3, True)
    out = quality.verdict()
    assert out["verdict"] == "below" and out["standin_4plus"] == 0
    assert [r["case"] for r in out["last"]] == ["n0", "n1", "n2"]


def test_three_durham_overnight_lows_are_mix_short(repo):
    for i, d in enumerate(("12", "13", "14")):
        add(repo, f"k{i}", f"2026-12-{d}T10:00:00Z", [ev("KRDU")], 4, True)
    out = quality.verdict()
    assert out["verdict"] == "mix_short"
    assert len(out["mix"]) == 3   # no Boston, no non-temperature event, three overnight lows


def test_where_he_is_follows_the_calendar(repo):
    cfg = config.load("cases")
    q = {"asked_utc": "2027-01-10T10:00:00Z", "events": [ev("KRDU", "precip_amount", "total")]}
    (repo / "cases" / "x").mkdir(parents=True)
    (repo / "cases" / "x" / "question.json").write_text(json.dumps(q))
    bar = yaml.safe_load((repo / "evals" / "live" / "ratings.yaml").read_text())["bar"]
    assert quality.describe("x", repo, cfg, bar)["where_he_is_or_boston"] is True
    q["asked_utc"] = "2026-12-12T10:00:00Z"
    (repo / "cases" / "x" / "question.json").write_text(json.dumps(q))
    assert quality.describe("x", repo, cfg, bar)["where_he_is_or_boston"] is False


def test_write_saves_a_run_unique_record(repo, capsys):
    assert quality.main(["--write"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (repo / out["path"]).is_file() and out["path"].startswith("ops/runs/quality/")


def test_without_his_tap_the_stand_in_counts_alone(repo):
    """Step 1 F3: no chat question; until the P1 tap exists, `helpful: null` and the stand-in decides."""
    add(repo, "a", "2026-12-12T10:00:00Z", [ev("KRDU")], 4, None)
    add(repo, "b", "2026-12-13T10:00:00Z", [ev("KBOS", "precip_amount", "total")], 4, None)
    add(repo, "c", "2026-12-14T10:00:00Z", [ev("KRDU", "snow_depth_new", "total")], 3, None)
    out = quality.verdict()
    assert out["verdict"] == "on_target" and out["tapped"] == 0 and "optional" in out["note"]
    add(repo, "d", "2026-12-15T10:00:00Z", [ev("KBOS", "precip_amount", "total")], 4, False)
    out = quality.verdict()                                   # one tap, not helpful: below
    assert out["verdict"] == "below" and "Owner helpful on 0 of 1 he tapped" in out["why"]


def test_his_tap_on_a_briefing_is_filed_once_and_the_latest_counts(tmp_path):
    from datetime import datetime, timezone
    from bb import cards, ledger
    now = datetime(2026, 12, 22, 21, tzinfo=timezone.utc)
    tap = lambda i, v, t, case="c1": {"tap_id": f"vote-{i}", "kind": "vote", "value": v, "tapped_utc": t, "case": case}  # noqa: E731
    taps, bad = cards.sort_taps([tap(1, True, "2026-12-22T12:00:00Z"), tap(2, False, "2026-12-22T13:00:00Z"), tap(3, True, "2026-12-22T13:00:00Z", "c2"),
                                 {"tap_id": "vote-4", "kind": "vote", "value": True, "tapped_utc": "2026-12-22T13:00:00Z"},
                                 {"tap_id": "ny-1", "kind": "not_yet", "value": True, "tapped_utc": "2026-12-22T23:00:00Z"}])
    assert len(taps) == 4 and len(bad) == 1                       # a vote with no briefing named is refused
    lines = ledger.call_lines(taps, set()) + ledger.vote_lines(taps, [])
    ledger.append(lines, "a20261222T212229Z", now, root=tmp_path)  # "Nothing announced yet" files too (it was refused before)
    got = ledger.read(tmp_path)
    assert ledger.votes(got) == {"c1": False, "c2": True}
    assert ledger.vote_lines(taps, got) == []
