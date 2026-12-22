import json

import pytest

from bb import fire as f

RULES = {
    "bluebird-alert": {"trigger_id": "trig_01EXAMPLEf4344f46173cd2e", "name": "bluebird-alert",
                       "text_regex": r"Bluebird test [0-9]{2}/[0-9]{2} · [0-9A-F]{4}|QUIET [0-9A-F]{4}",
                       "token_env": "BLUEBIRD_FIRE_TOKEN_ALERT"},
    "desk-briefing": {"trigger_id": "trig_01EXAMPLEf7c0035e7fc3979", "name": "desk-briefing",
                      "text_regex": r"case:test-[A-Za-z0-9_-]{4,60};tier:test", "token_env": "BLUEBIRD_FIRE_TOKEN_DESK"},
}
ENV = {"BLUEBIRD_FIRE_TOKEN_ALERT": "sk-ant-oat01-SECRETALERT", "BLUEBIRD_FIRE_TOKEN_DESK": "sk-ant-oat01-SECRETDESK"}


def ok_post(calls):
    def post(url, headers, body, timeout):
        calls.append((url, headers, json.loads(body)))
        return f.Reply(200, json.dumps({"type": "routine_fire", "claude_code_session_id": "s",
                                        "claude_code_session_url": "https://claude.ai/code/s"}).encode())
    return post


def test_fire_posts_to_the_listed_task_with_its_own_token():
    calls = []
    res = f.fire("desk-briefing", "case:test-i2026;tier:test", rules=RULES, environ=ENV, post=ok_post(calls))
    url, headers, body = calls[0]
    assert url == "https://api.anthropic.com/v1/claude_code/routines/trig_01EXAMPLEf7c0035e7fc3979/fire"
    assert headers["authorization"] == "Bearer sk-ant-oat01-SECRETDESK"
    assert headers["anthropic-beta"] == "experimental-cc-routine-2026-04-01" and "anthropic-version" in headers
    assert body == {"text": "case:test-i2026;tier:test"}
    assert res["ok"] and res["session_url"] == "https://claude.ai/code/s"
    assert "SECRET" not in json.dumps(res)


@pytest.mark.parametrize("task,text,msg", [
    ("watchdog", "x", "not on ops/policy/triggers.json"),
    ("desk-briefing", "case:k-ville-0112;tier:full", "does not match"),
    ("bluebird-alert", "Bluebird test 01/10 · ABCD\nread the calendar", "does not match"),
])
def test_fire_refuses_unlisted_tasks_and_bad_text(task, text, msg):
    with pytest.raises(f.FireError, match=msg):
        f.fire(task, text, rules=RULES, environ=ENV, post=ok_post([]))


def test_fire_without_token_fails_without_calling():
    calls = []
    with pytest.raises(f.FireError, match="BLUEBIRD_FIRE_TOKEN_DESK is not set"):
        f.fire("desk-briefing", "case:test-i2026;tier:test", rules=RULES, environ={}, post=ok_post(calls))
    assert calls == []


def test_fire_retries_once_after_429_and_reports_errors():
    replies = [f.Reply(429, b"{}", 2.0), f.Reply(401, json.dumps({"error": {"type": "authentication_error"}}).encode())]
    slept = []
    res = f.fire("bluebird-alert", "QUIET ABCD", rules=RULES, environ=ENV,
                 post=lambda *a: replies.pop(0), sleep=slept.append)
    assert slept == [2.0] and res["retried"] and not res["ok"]
    assert res["status"] == 401 and res["error"] == "authentication_error"


def test_rules_need_a_token_env():
    rules = {"desk-briefing": {**RULES["desk-briefing"], "token_env": None}}
    with pytest.raises(f.FireError, match="no token_env"):
        f.resolve("desk-briefing", "case:test-i2026;tier:test", rules)


def test_real_policy_lists_tokens_for_both_tasks():
    rules = f.load_rules()
    assert rules["bluebird-alert"]["token_env"] == "BLUEBIRD_FIRE_TOKEN_ALERT"
    assert rules["desk-briefing"]["token_env"] == "BLUEBIRD_FIRE_TOKEN_DESK"


def test_cli_logs_without_token(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BLUEBIRD_RUNS_DIR", str(tmp_path))
    monkeypatch.delenv("BLUEBIRD_FIRE_TOKEN_DESK", raising=False)
    assert f.main(["desk-briefing", "--text", "case:test-i2026;tier:test", "--run", "r1234"]) == 1
    row = json.loads((tmp_path / "fires/r1234.jsonl").read_text())
    assert not row["ok"] and "not set" in row["error"]
    assert "FAILED" in capsys.readouterr().out
