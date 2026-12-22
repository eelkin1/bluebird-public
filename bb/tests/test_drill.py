"""Level 5.1 failure drills"""

import subprocess

import pytest

from bb import config, drill


def _tree():
    return subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=config.ROOT,
                          capture_output=True, text=True).stdout


@pytest.mark.parametrize("d", [d for d in drill.DRILLS], ids=lambda d: d.id)
def test_drill(d):
    before = _tree()
    r = drill.run_one(d)
    assert r["pass"], r
    assert _tree() == before, "the drill wrote into the repository (B10)"


def test_live_card_is_pinned_and_hides_itself(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "out").mkdir()
    v = tmp_path / "out" / "versions.json"
    v.write_text(json.dumps({"now~watchdog~drill": 4}))
    res = drill.live_card("x20261213T150000Z", v)
    b = json.loads((tmp_path / res["batch"]).read_text())
    assert res["if_version"] == 4 and b["writes"][0]["doc_id"] == "now~watchdog~drill"
    assert b["writes"][0]["data"]["payload"]["hide_after_utc"]


def test_live_record_passes_only_when_every_check_does(tmp_path):
    import json
    out = tmp_path / "out"
    out.mkdir()
    (out / "drills.json").write_text(json.dumps({"passed": 12, "total": 12, "results": []}))
    (out / "drill_host.json").write_text(json.dumps({"refused": True}))
    (out / "drill_watchdog.txt").write_text("all due runs present")
    (out / "drill_doctor.txt").write_text("Bluebird looks healthy")
    good = {"card": "ok", "conflict": "refused", "hook": "denied", "push": "sent"}
    assert drill.live_record("x1", good, tmp_path)["pass"]
    rec = drill.live_record("x2", dict(good, hook="allowed"), tmp_path)
    assert not rec["pass"] and rec["checks"]["free_text_push_denied"] is False
    assert (tmp_path / "ops/runs/drills/x2.json").is_file()


def test_smoke_files_the_drills_and_the_b10_guard(tmp_path, monkeypatch):
    import json
    from bb import case as bbcase, rehearse_afternoon, smoke
    monkeypatch.setattr(rehearse_afternoon, "SCENARIOS", [])
    monkeypatch.setattr(drill, "DRILLS", drill.DRILLS[:1])
    monkeypatch.setattr(drill, "run_one", lambda d: {"pass": True, "problems": []})
    monkeypatch.setattr(smoke, "is_smoke", lambda c: True)
    monkeypatch.setattr(bbcase, "case_path", lambda c: tmp_path)
    assert smoke.afternoon("smoke-x") == 0
    rec = json.loads((tmp_path / "afternoon.json").read_text())
    assert [r["id"] for r in rec["results"]] == ["drill:host-blocked", "b10-guard"]
    assert all(r["pass"] for r in rec["results"])


def test_live_record_without_artifactdata_skips_the_card_checks(tmp_path):
    import json
    (tmp_path / "out").mkdir()
    (tmp_path / "out/drills.json").write_text(json.dumps({"passed": 14, "total": 14, "results": []}))
    (tmp_path / "out/drill_host.json").write_text(json.dumps({"refused": True}))
    (tmp_path / "out/drill_watchdog.txt").write_text("all due runs present")
    (tmp_path / "out/drill_doctor.txt").write_text("ok")
    rec = drill.live_record("x3", {"card": "skipped", "conflict": "skipped", "hook": "denied", "push": "sent"}, tmp_path)
    assert rec["pass"] and rec["checks"]["card_written"] is None
    assert not drill.live_record("x4", {"card": "skipped", "conflict": "skipped", "hook": "allowed", "push": "sent"},
                                 tmp_path)["pass"]
