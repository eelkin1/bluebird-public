"""Cards reach the app from files"""

import json
from datetime import datetime, timezone

import pytest

from bb import cards, sendcards

NOW = datetime(2026, 12, 22, 18, 27, tzinfo=timezone.utc)


def _write(cid, n=10, writer="w1"):
    return {"op": "set", "collection": "cards", "doc_id": cards.doc_id(cid), "data": {
        "card_id": cid, "version": 1, "issued_utc": cards.utc_text(NOW), "stale_after_utc": "2026-12-23T18:27:00Z",
        "desk_version": "v", "writer": writer, "model_runs": [], "payload": {"x": "y" * n}}}


def test_a_big_batch_goes_out_whole_in_small_pieces(tmp_path):
    batch = {"writer": "w1", "writes": [_write(f"now/place-{i}/weather", 4000) for i in range(23)] +
             [_write("now/big/hours", 40_000), _write("ops/health/now"), _write("replies/q-1/reply")]}
    ids = {w["doc_id"] for w in batch["writes"]}
    out = sendcards.prepare(batch, {"now~place-3~weather": 7}, tmp_path)
    docs = [f for c in out["calls"] for f in c]
    assert [d["path"] for d in docs][:2] == ["cards/replies~q-1~reply", "cards/ops~health~now"]
    assert {d["path"] for d in docs} == {f"cards/{i}" for i in ids} and {d["op"] for d in docs} == {"set"}
    assert [(d["path"], d["ifVersion"]) for d in docs if "ifVersion" in d] == [("cards/now~place-3~weather", 7)]
    assert len(json.dumps(out)) < 10_000                                      # what the agent has to handle, not 130 KB
    for d in docs:
        assert "cards/" + cards.doc_id(cards.validate_card(json.loads(open(d["file_path"]).read()))["card_id"]) == d["path"]
    sent = []
    for p in out["parts"]:
        b = json.loads(open(p).read())["ops"]
        assert len(b) == 1 or len(json.dumps(b)) < sendcards.PART_BYTES + 200
        sent += [w["path"].removeprefix("cards/") for w in b if cards.validate_card(w["data"])]
    assert sorted(sent) == sorted(ids)


def test_an_earlier_batch_is_never_left_to_send(tmp_path):
    sendcards.prepare({"writer": "w1", "writes": [_write("now/a/weather")]}, {}, tmp_path)
    out = sendcards.prepare({"writer": "w1", "writes": [_write("now/b/weather"), _write("replies/q-1/reply")]}, {}, tmp_path, only="replies")
    assert [f["path"] for c in out["calls"] for f in c] == ["cards/replies~q-1~reply"]
    assert sorted(p.name for p in (tmp_path / "out/send").iterdir()) == ["part-01.json", "replies_q-1_reply.json"]


@pytest.mark.parametrize("versions", ["[]", '{"now~a~weather": 0}', "nope"])
def test_bad_versions_say_so(tmp_path, capsys, versions):
    b, v = tmp_path / "b.json", tmp_path / "v.json"
    b.write_text(json.dumps({"writer": "w1", "writes": [_write("now/a/weather")]}))
    v.write_text(versions)
    assert sendcards.main(["--versions", str(v), "--batch", str(b)]) == 1
    assert "error:" in capsys.readouterr().err
