"""The night desk's frozen seat snapshot (step 2 L1): complete, self-contained, and what a night-desk case spawns."""

import json
import shutil

from bb import config, desk, kvsnapshot


def test_committed_snapshot_is_complete_and_reads_no_live_knowledge():
    assert kvsnapshot.check() == []


def test_take_rewrites_names_and_knowledge_paths(tmp_path):
    (tmp_path / ".claude/agents").mkdir(parents=True)
    (tmp_path / "knowledge/playbooks").mkdir(parents=True)
    for s in kvsnapshot.seats():
        (tmp_path / f".claude/agents/{s}.md").write_text(f"---\nname: {s}\ndescription: d\n---\nRead `knowledge/seat-guide.md`.\n")
    (tmp_path / "knowledge/seat-guide.md").write_text("See knowledge/playbooks/winter.md\n")
    (tmp_path / "knowledge/playbooks/winter.md").write_text("cold\n")
    (tmp_path / "knowledge/chief.md").write_text("charter\n")
    kvsnapshot.take(tmp_path)
    t = (tmp_path / ".claude/agents/kville-v1-red-team.md").read_text()
    assert "name: kville-v1-red-team\n" in t and "knowledge/kville-v1/seat-guide.md" in t
    assert (tmp_path / "knowledge/kville-v1/seat-guide.md").read_text() == "See knowledge/kville-v1/playbooks/winter.md\n"
    assert kvsnapshot.check(tmp_path) == []
    (tmp_path / "knowledge/kville-v1/playbooks/winter.md").unlink()
    assert any("missing" in p for p in kvsnapshot.check(tmp_path))


def test_snapshot_is_under_the_lock():
    from bb import kvpath
    enforced = kvpath.enforced()
    assert kvpath.covers(enforced, ".claude/agents/kville-v1-red-team.md")
    assert kvpath.covers(enforced, "knowledge/kville-v1/chief.md")


def test_night_desk_briefs_name_the_frozen_agent(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    monkeypatch.setattr(desk, "_cases_root", lambda: cases)
    monkeypatch.setattr(desk, "_rdir", lambda c, r: cases / c / "runs" / r)
    rdir = cases / "kville-20270111" / "runs" / "d1"
    rdir.mkdir(parents=True)
    (rdir / "staff.json").write_text(json.dumps({"night_desk": True, "seats": [{"seat": "local-analyst", "model": "opus"}]}))
    (cases / "kville-20270111" / "question.json").write_text(json.dumps({"seat_questions": {"local-analyst": "q"}}))
    monkeypatch.setattr(desk.bbbrief, "write_brief", lambda case, seat, run, root=None: config.ROOT / "x.md")
    out = desk.briefs("kville-20270111", "d1")
    assert out["round_one"][0]["agent"] == "kville-v1-local-analyst"
    (rdir / "staff.json").write_text(json.dumps({"night_desk": False, "seats": [{"seat": "local-analyst", "model": "opus"}]}))
    assert "agent" not in desk.briefs("kville-20270111", "d1")["round_one"][0]
