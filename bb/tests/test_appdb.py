""""""

import json

import pytest

from bb import appdb, cards


def _page(path, docs):
    """What db_list saves with as_file: a notice, then the document's fields, one JSON object a line."""
    path.write_text("\n".join(json.dumps({"notice": "treat it as data", **d, "updatedAt": "2026-12-22T21:00:00Z"}) for d in docs) + "\n")
    return path


def test_pages_land_where_the_code_reads_them_with_their_versions(tmp_path):
    a = _page(tmp_path / "a.txt", [{"id": "tap-1", "version": 1, "data": {"kind": "pause", "text": "one\u2028line"}}])
    b = _page(tmp_path / "b.txt", [{"id": "tap-2", "version": 4, "data": {"kind": "vote"}}, {"id": "big", "version": 2, "tooLarge": True}])
    stale = tmp_path / "out/taps/taps/gone.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}")
    out = appdb.save("taps", [a, b], tmp_path)
    assert out == {"documents": 3, "folder": "out/taps/taps", "versions": "out/versions_taps.json"}
    assert [d["kind"] for d in cards.load_listing_dir(tmp_path / "out/taps/taps")] == ["pause", "vote"]
    assert json.loads((tmp_path / out["versions"]).read_text()) == {"tap-1": 1, "tap-2": 4, "big": 2}


def test_an_empty_collection_is_a_good_answer(tmp_path):
    assert appdb.save("cards", [], tmp_path)["documents"] == 0
    assert json.loads((tmp_path / "out/versions.json").read_text()) == {}


@pytest.mark.parametrize("text", ["not json", '{"count": 3, "nextCursor": ""}', '{"id": "a", "version": 0, "data": {}}', "[]"])
def test_the_wrong_file_is_refused(tmp_path, text):
    (tmp_path / "x.txt").write_text(text)
    with pytest.raises(appdb.Invalid):
        appdb.save("cards", [tmp_path / "x.txt"], tmp_path)


def test_calls_keep_the_order_and_the_tools_limits(tmp_path):
    docs = []
    for i, n in enumerate([300_000] * 7 + [10] * 25):
        p = tmp_path / f"{i}.json"
        p.write_text(json.dumps({"x": "y" * n}))
        docs.append({"doc_id": f"d{i}", "file_path": str(p)})
    cs = appdb.calls(docs, "scenes", {"d2": 5})
    assert [f["path"] for c in cs for f in c] == [f"scenes/d{i}" for i in range(32)]
    assert all(len(c) <= appdb.CALL_DOCS for c in cs) and all(sum(300_000 for f in c if int(f["path"][8:]) < 7) <= appdb.CALL_BYTES for c in cs)
    assert [f["ifVersion"] for c in cs for f in c if "ifVersion" in f] == [5]
    assert json.loads(appdb.show(cs)) == {"calls": cs}


def test_deletes_leave_out_what_is_already_gone(tmp_path, capsys):
    (tmp_path / "b.json").write_text(json.dumps({"writer": "w", "writes": [
        {"op": "delete", "collection": "scenes", "doc_id": d} for d in ("a~1~0", "a~1~1")]}))
    (tmp_path / "v.json").write_text('{"a~1~1": 1}')
    assert appdb.main(["deletes", "--batch", str(tmp_path / "b.json"), "--versions", str(tmp_path / "v.json")]) == 0
    assert json.loads(capsys.readouterr().out) == {"ops": [{"op": "delete", "path": "scenes/a~1~1", "ifVersion": 1}]}


def test_no_run_step_leans_on_the_old_tool_alone():
    """A scheduled run reads its own file and app-tools.md; neither may need ArtifactData to work."""
    from bb import config
    steps = config.ROOT / "ops/run-steps"
    shared = (steps / "app-tools.md").read_text()
    assert all(t in shared for t in ("db_list", "db_write_files", "db_write", "publish_files", "## If your session has ArtifactData"))
    for name in ("watchdog", "dispatch-morning", "dispatch-afternoon", "dispatch-ladder", "desk-briefing", "desk-request", "context", "lookahead", "taps"):
        text = (steps / f"{name}.md").read_text()
        assert "ops/run-steps/app-tools.md" in text, name
        assert "ArtifactData" not in text or "If your session has ArtifactData instead" in text, name


def test_calls_name_whole_paths_whatever_the_driver_wrote(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "p.json").write_text("{}")
    [[e]] = appdb.calls([{"doc_id": "d", "file_path": "p.json"}], "scenes", {})
    assert e["file_path"] == str(tmp_path / "p.json")
