"""Run ids from the dispatcher prompts must pass the ledger's check (level 2.6 fix)."""

from datetime import datetime, timezone

from bb import ledger, runmeta


def test_dispatcher_run_ids_are_valid():
    for rid in ("h20261202T121203Z", "a20261201T212226Z", "r20261129T171227Z"):
        assert runmeta.valid_run_id(rid)
    assert not runmeta.valid_run_id("x20261201T212226Z")


def test_ledger_path_accepts_the_afternoon_run(tmp_path):
    p = ledger.path_for("a20261201T212226Z", datetime(2026, 12, 1, 21, 22, tzinfo=timezone.utc), tmp_path)
    assert p.name == "a20261201T212226Z.jsonl"
