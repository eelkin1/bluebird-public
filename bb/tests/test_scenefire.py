import json

from bb import scenefire


def test_batches_sizes_and_delete(tmp_path):
    paths = scenefire.batches("t1", tmp_path)
    big = json.loads(open(paths["card_big"]).read())
    assert big["card_id"] == "ops/test/scene-probe-big"
    assert len(big["payload"]["blob"]) == 200_000
    small = json.loads(open(paths["set_small"]).read())["writes"][0]
    assert small["doc_id"] == "ops~test~scene-probe-small" and small["collection"] == "cards"
    dels = json.loads(open(paths["delete"]).read())["writes"]
    assert {d["op"] for d in dels} == {"delete"} and len(dels) == 2


def test_listed_counts_blob(tmp_path):
    paths = scenefire.batches("t1", tmp_path / "b")
    card = json.loads(open(paths["card_small"]).read())
    d = tmp_path / "list"
    d.mkdir()
    (d / "ops~test~scene-probe-small.json").write_text(json.dumps({"id": "x", "data": card}))
    got = scenefire.listed(d, "ops/test/scene-probe-small")
    assert got["present"] and got["blob_chars"] == 20_000
    assert not scenefire.listed(d, "ops/test/scene-probe-big")["present"]


def test_note_rejects_unknown_key(tmp_path, monkeypatch):
    monkeypatch.setattr(scenefire, "OUT", tmp_path)
    p = scenefire.note("t1", "answer", "file write no; 20000")
    assert json.loads(p.read_text())["answer"].startswith("file write no")
    try:
        scenefire.note("t1", "bogus", "x")
    except ValueError:
        return
    raise AssertionError("unknown key accepted")
