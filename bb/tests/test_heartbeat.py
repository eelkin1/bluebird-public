"""bb.heartbeat (level 1.8): slot claim, heartbeat cards, one controlled push.
Real git against a local bare repo, offline."""

import json
import os
import subprocess
import threading
from datetime import datetime, timezone

import pytest

from bb import cards, heartbeat

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
CFG = heartbeat.settings()


def utc(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)


def no_sleep(_):
    pass


@pytest.fixture(autouse=True)
def git_env(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)


def sh(cwd, *args):
    out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


@pytest.fixture
def remote(tmp_path):
    bare = tmp_path / "remote.git"
    sh(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    seed = tmp_path / "seed"
    sh(tmp_path, "clone", "-q", str(bare), str(seed))
    (seed / "README").write_text("seed\n")
    sh(seed, "add", "README")
    sh(seed, "commit", "-q", "-m", "seed")
    sh(seed, "push", "-q", "origin", "HEAD:main")
    return bare


def clone(remote, path):
    sh(path.parent, "clone", "-q", str(remote), str(path))
    return path


def git_for(repo):
    from bb import commit
    return commit.make_git(repo)


# --- slots ---------------------------------------------------------------------------------

def test_config_values():
    assert CFG["slot"]["tz"] == "America/New_York"
    assert CFG["branch"].startswith("claude/")
    assert CFG["history_days"] == 3


def test_slot_on_time_and_late_in_winter():
    s = heartbeat.slot_for(utc("2026-11-30T12:13"))  # 7:13 am EST
    assert s.slot_id == "hb-20261130"
    assert cards.utc_text(s.scheduled) == "2026-11-30T12:12:00Z"
    assert s.late_minutes == 1
    late = heartbeat.slot_for(utc("2026-11-30T20:30"))  # a "Run now" in the afternoon
    assert late.slot_id == "hb-20261130" and late.late_minutes == 498


def test_slot_before_the_time_is_yesterdays_unless_early_margin():
    assert heartbeat.slot_for(utc("2026-11-30T11:00")).slot_id == "hb-20261129"  # 6:00 am
    assert heartbeat.slot_for(utc("2026-11-30T11:50")).slot_id == "hb-20261130"  # 6:50, within 30 min
    assert heartbeat.slot_for(utc("2026-11-30T03:00")).slot_id == "hb-20261129"  # 10 pm the day before, ET


def test_slots_across_the_14_march_2027_dst_change():
    sat = heartbeat.slot_for(utc("2027-03-13T12:12"))
    assert sat.slot_id == "hb-20270313"
    assert cards.utc_text(sat.scheduled) == "2027-03-13T12:12:00Z"      # 7:12 EST
    assert cards.utc_text(sat.next_scheduled) == "2027-03-14T11:12:00Z"  # 7:12 EDT, 23 h later
    sun = heartbeat.slot_for(utc("2027-03-14T11:12"))
    assert sun.slot_id == "hb-20270314" and sun.late_minutes == 0
    # 12:00Z Sunday is 8:00 EDT, after the slot; under EST rules it would have been before it.
    assert heartbeat.slot_for(utc("2027-03-14T11:30")).slot_id == "hb-20270314"


def test_slot_from_id_round_trip_and_refusal():
    s = heartbeat.slot_from_id("hb-20261201")
    assert cards.utc_text(s.scheduled) == "2026-12-01T12:12:00Z"
    with pytest.raises(ValueError):
        heartbeat.slot_from_id("x-20261201")


# --- claim ---------------------------------------------------------------------------------

def test_claim_then_rerun_exits(remote, tmp_path):
    a = clone(remote, tmp_path / "a")
    s = heartbeat.slot_from_id("hb-20261130")
    code, msg = heartbeat.claim("r1", s, a, git_for(a), sleep=no_sleep)
    assert code == heartbeat.CLAIMED, msg
    b = clone(remote, tmp_path / "b")
    code, msg = heartbeat.claim("r2", s, b, git_for(b), sleep=no_sleep)
    assert code == heartbeat.NOTHING and "r1" in msg
    marker = json.loads(sh(b, "show", f"origin/{CFG['branch']}:ops/runs/slots/hb-20261130.json"))
    assert marker["run_id"] == "r1" and marker["late"] is False
    assert "ops/runs/slots" not in sh(b, "ls-tree", "-r", "--name-only", "origin/main")  # main untouched


def test_next_day_claims_its_own_slot(remote, tmp_path):
    a = clone(remote, tmp_path / "a")
    for day, run in (("hb-20261130", "r1"), ("hb-20261201", "r2")):
        code, _ = heartbeat.claim(run, heartbeat.slot_from_id(day), a, git_for(a), sleep=no_sleep)
        assert code == heartbeat.CLAIMED


def test_two_runs_racing_for_one_slot_one_wins(remote, tmp_path):
    s = heartbeat.slot_from_id("hb-20261130")
    repos = [clone(remote, tmp_path / n) for n in ("a", "b")]
    results = {}
    barrier = threading.Barrier(2)

    def run(name, repo):
        barrier.wait()
        results[name] = heartbeat.claim(name, s, repo, git_for(repo), retries=3, sleep=no_sleep)

    threads = [threading.Thread(target=run, args=(n, r)) for n, r in zip(("a", "b"), repos)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    codes = sorted(c for c, _ in results.values())
    assert codes == [heartbeat.CLAIMED, heartbeat.NOTHING], results


# --- cards ---------------------------------------------------------------------------------

def test_stage_cards_valid_and_stale_at_next_slot_plus_grace():
    s = heartbeat.slot_from_id("hb-20261130")
    now = utc("2026-11-30T12:15")
    (start,) = heartbeat.stage_cards("r1", s, "start", "ok", now=now, version="abc1234")
    assert start["card_id"] == "now/heartbeat/start"
    pushed, hist = heartbeat.stage_cards("r1", s, "pushed", "ok", now=now, version="abc1234")
    assert pushed["card_id"] == "now/heartbeat/pushed"
    assert hist["card_id"] == "ops/heartbeat/hb-20261130"
    assert hist["stale_after_utc"] == "2026-12-01T12:57:00Z"  # next 7:12 + 45 min
    assert cards.parse_utc(pushed["stale_after_utc"], "s") >= utc("2026-12-01T12:57")
    assert hist["payload"]["status"] == "ok" and hist["payload"]["day"] == "2026-11-30"
    batch = {"writer": "hb-20261130", "writes": [
        {"op": "set", "collection": "cards", "doc_id": cards.doc_id(c["card_id"]), "data": c}
        for c in (start, pushed, hist)]}
    cards.validate_batch(batch)


def test_cards_cli_writes_batch(tmp_path, capsys, monkeypatch):
    from bb import dispatch
    monkeypatch.setattr(dispatch, "wn3_footer_card", lambda slot, now, repo: None)   # offline
    batch = tmp_path / "out" / "cards_batch.json"
    assert heartbeat.main(["cards", "--run", "r1", "--slot", "hb-20261130", "--stage", "pushed",
                           "--batch", str(batch)]) == 0
    data = json.loads(batch.read_text())
    assert {w["doc_id"] for w in data["writes"]} == {"now~heartbeat~pushed", "ops~heartbeat~hb-20261130"}


def test_cards_cli_adds_the_wn3_footer_card_when_the_cache_has_status(tmp_path, monkeypatch):
    from bb import dispatch
    card = cards.wn3_card("2026-11-30T12:00:00Z", "hb-20261130", now=utc("2026-11-30T20:14"))
    monkeypatch.setattr(dispatch, "wn3_footer_card", lambda slot, now, repo: card)
    batch = tmp_path / "out" / "cards_batch.json"
    assert heartbeat.main(["cards", "--run", "r1", "--slot", "hb-20261130", "--stage", "pushed",
                           "--batch", str(batch)]) == 0
    assert "ops~wn3~status" in {w["doc_id"] for w in json.loads(batch.read_text())["writes"]}


# --- the one controlled push ---------------------------------------------------------------

def test_push_once_then_never_again(remote, tmp_path):
    a = clone(remote, tmp_path / "a")
    s = heartbeat.slot_from_id("hb-20261130")
    now = utc("2026-11-30T12:14")
    code, msg = heartbeat.push_decide("r1", s, a, git_for(a), now=now, sleep=no_sleep)
    assert code == heartbeat.CLAIMED
    assert msg == "PUSH: Bluebird heartbeat ✓ · desk ran 7:14 am ET on Mon 30 Nov. This is the one test push."
    # The alert is on the remote, status sending, before the agent sends anything.
    alert = json.loads(sh(a, "show", f"origin/{CFG['branch']}:alerts/heartbeat-1.json"))
    assert alert["status"] == "sending" and alert["run_id"] == "r1"
    code, msg = heartbeat.push_done("r1", s, "sent", a, git_for(a), sleep=no_sleep)
    assert code == 0, msg
    b = clone(remote, tmp_path / "b")
    code, msg = heartbeat.push_decide("r2", heartbeat.slot_from_id("hb-20261201"), b, git_for(b), sleep=no_sleep)
    assert code == heartbeat.NOTHING and "already sent" in msg


def test_crash_after_sending_still_never_pushes_twice(remote, tmp_path):
    a = clone(remote, tmp_path / "a")
    s = heartbeat.slot_from_id("hb-20261130")
    assert heartbeat.push_decide("r1", s, a, git_for(a), sleep=no_sleep)[0] == heartbeat.CLAIMED
    b = clone(remote, tmp_path / "b")  # r1 died before push-done
    code, msg = heartbeat.push_decide("r2", s, b, git_for(b), sleep=no_sleep)
    assert code == heartbeat.NOTHING and "already sending" in msg


def test_push_done_refuses_another_runs_alert(remote, tmp_path):
    a = clone(remote, tmp_path / "a")
    s = heartbeat.slot_from_id("hb-20261130")
    heartbeat.push_decide("r1", s, a, git_for(a), sleep=no_sleep)
    code, _ = heartbeat.push_done("r2", s, "sent", a, git_for(a), sleep=no_sleep)
    assert code == heartbeat.REFUSED


def test_no_push_when_alert_cannot_be_committed(tmp_path):
    repo = tmp_path / "lonely"
    repo.mkdir()
    sh(repo, "init", "-q", "-b", "main")
    sh(repo, "remote", "add", "origin", str(tmp_path / "missing.git"))
    code, msg = heartbeat.main(["--repo", str(repo), "push-decide", "--run", "r1", "--slot", "hb-20261130"]), None
    assert code == heartbeat.FAILED


def test_run_checkout_stays_on_main(remote, tmp_path):
    a = clone(remote, tmp_path / "a")
    head = sh(a, "rev-parse", "HEAD")
    heartbeat.claim("r1", heartbeat.slot_from_id("hb-20261130"), a, git_for(a), sleep=no_sleep)
    heartbeat.push_decide("r1", heartbeat.slot_from_id("hb-20261130"), a, git_for(a), sleep=no_sleep)
    assert sh(a, "rev-parse", "HEAD") == head
    assert sh(a, "status", "--porcelain", "--untracked-files=no") == ""
