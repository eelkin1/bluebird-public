"""bb.testfire (step 1 F1 item 2): builders start listed runtime tests through one routine."""

import json

import pytest

from bb import testfire

URL = "https://api.anthropic.com/v1/claude_code/routines/trig_01AbC/fire"
ENV = {"BB_TESTFIRE_URL": URL, "BB_TESTFIRE_TOKEN": "sk-ant-oat01-secret"}


def test_list_is_fixed_and_each_run_step_exists():
    tests = testfire.load_tests()
    assert "runtime-facts" in tests
    for tid, t in tests.items():
        assert testfire.ID.match(tid)
        assert (testfire.REPO / t["run_step"]).is_file(), t["run_step"]
        text = (testfire.REPO / t["run_step"]).read_text().lower()
        assert "push_notification" not in text and "send_message" not in text, tid


def test_fire_sends_only_the_test_id_and_never_returns_the_token():
    sent = {}

    def post(url, token, body):
        sent.update(url=url, token=token, body=body)
        return 200, {"type": "routine_fire", "claude_code_session_id": "session_1",
                     "claude_code_session_url": "https://claude.ai/code/session_1"}
    res = testfire.fire("runtime-facts", "after seg 4", env=ENV, post=post)
    assert sent["url"] == URL and sent["body"] == {"text": "runtime-facts after seg 4"}
    assert res["session_url"].endswith("session_1")
    assert "secret" not in json.dumps(res)


def test_fire_refuses_unlisted_tests_missing_settings_and_odd_urls():
    with pytest.raises(testfire.FireError, match="not in"):
        testfire.fire("rm-rf", env=ENV, post=None)
    with pytest.raises(testfire.FireError, match="not set"):
        testfire.fire("runtime-facts", env={}, post=None)
    with pytest.raises(testfire.FireError, match="not a routine fire URL"):
        testfire.fire("runtime-facts", env={**ENV, "BB_TESTFIRE_URL": "https://evil.example/x"}, post=None)


@pytest.mark.parametrize("code,hint", [(401, "token"), (429, "retry after 120"), (400, "paused")])
def test_fire_explains_refusals(code, hint):
    def post(url, token, body):
        return code, {"error": {"type": "x"}, "retry_after": "120"}
    with pytest.raises(testfire.FireError, match=hint):
        testfire.fire("runtime-facts", env=ENV, post=post)


def test_done_writes_one_record(tmp_path, monkeypatch):
    monkeypatch.setattr(testfire, "OUT", tmp_path)
    p = testfire.done("t20261220T000000Z", "runtime-facts", "ok", "fine")
    assert json.loads(p.read_text())["status"] == "ok"
    with pytest.raises(SystemExit):
        testfire.done("t1", "Bad Id", "ok")


def test_runner_step_treats_the_fire_text_as_a_key():
    text = (testfire.REPO / "ops/run-steps/testfire.md").read_text()
    assert "data" in text and "UNKNOWN TEST" in text and "ops/testfire/tests.yaml" in text


def test_probe_batches_set_then_delete_one_harmless_card(tmp_path):
    from bb import cards
    paths = testfire.probe_batches("t1", tmp_path)
    s = json.loads(open(paths["set"]).read())["writes"][0]
    d = json.loads(open(paths["delete"]).read())["writes"][0]
    assert s["doc_id"] == d["doc_id"] == "ops~test~delete-probe" and d["op"] == "delete"
    assert s["data"]["card_id"] == "ops/test/delete-probe"
    cards.validate_card(s["data"])
    page = (testfire.REPO / "app" / "page.html").read_text()
    assert '"ops/test/' not in page and "'ops/test/" not in page


def test_listed_finds_the_probe(tmp_path):
    assert not testfire.listed(tmp_path / "none")
    (tmp_path / "a.json").write_text('{"card_id": "ops/test/delete-probe"}')
    assert testfire.listed(tmp_path)


def test_usage_sources_reports_names_never_values(tmp_path):
    (tmp_path / "s.json").write_text('{"rate_limit": {"seven_day": {"utilization": 0.41}}}')
    doc = testfire.usage_sources(tmp_path, {"CLAUDE_RATE_LIMIT_X": "secret", "PATH": "/bin"})
    assert doc["files_with_usage_keys"] == {"s.json": ["seven_day", "utilization", "rate_limit"]}
    assert doc["env_names"] == ["CLAUDE_RATE_LIMIT_X"] and "secret" not in json.dumps(doc) and "0.41" not in json.dumps(doc)
    assert testfire.usage_sources(tmp_path / "x", {})["verdict"].startswith("no usage")
