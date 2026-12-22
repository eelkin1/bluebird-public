"""bb.cards: the app card contract (app/schema.md)."""

import json
from datetime import datetime, timezone

import pytest

from bb import cards

NOW = datetime(2026, 11, 29, 16, 0, tzinfo=timezone.utc)


def card(**over):
    c = cards.heartbeat_card("r1", "slot-a", "start", now=NOW, version="abc1234")
    c.update(over)
    return c


def batch_of(*cs, writer="slot-a"):
    return {"writer": writer, "writes": [
        {"op": "set", "collection": "cards", "doc_id": cards.doc_id(c["card_id"]), "data": c} for c in cs]}


def test_heartbeat_card_shape():
    c = card()
    assert c["card_id"] == "now/heartbeat/start"
    assert c["issued_utc"] == "2026-11-29T16:00:00Z"
    assert c["stale_after_utc"] == "2026-11-29T17:30:00Z"
    assert c["payload"] == {"run_id": "r1", "slot": "slot-a", "stage": "start", "status": "ok"}
    assert cards.doc_id(c["card_id"]) == "now~heartbeat~start"


@pytest.mark.parametrize("over", [
    {"card_id": "weather/x/y"},
    {"card_id": "now/X/y"},
    {"card_id": "now/x"},
    {"version": 2},
    {"issued_utc": "2026-11-29 16:00"},
    {"stale_after_utc": "2026-11-29T16:00:00Z"},
    {"writer": ""},
    {"model_runs": [{"model": "gfs"}]},
    {"payload": []},
])
def test_bad_cards_rejected(over):
    with pytest.raises(cards.Invalid):
        cards.validate_card(card(**over))


def test_extra_or_missing_field_rejected():
    c = card()
    c["secret"] = 1
    with pytest.raises(cards.Invalid):
        cards.validate_card(c)
    c = card()
    del c["writer"]
    with pytest.raises(cards.Invalid):
        cards.validate_card(c)


def test_heartbeat_payload_must_match_stage():
    c = card()
    c["payload"]["stage"] = "pushed"
    with pytest.raises(cards.Invalid):
        cards.validate_card(c)


def test_model_runs_accepted():
    c = cards.validate_card(card(card_id="briefings/case-1/main",
                                 payload={"p": 0.4},
                                 model_runs=[{"model": "nbm", "cycle_utc": "2026-11-29T12:00:00Z"}]))
    assert c["model_runs"][0]["model"] == "nbm"


def test_batch_limits_and_ownership():
    with pytest.raises(cards.Invalid):
        cards.validate_batch({"writer": "slot-a", "writes": []})
    many = [card(card_id=f"ops/t/c{i}", payload={}) for i in range(51)]
    with pytest.raises(cards.Invalid):
        cards.validate_batch(batch_of(*many))
    with pytest.raises(cards.Invalid):
        cards.validate_batch(batch_of(card(), writer="slot-b"))
    with pytest.raises(cards.Invalid):
        cards.validate_batch(batch_of(card(), card()))
    b = batch_of(card())
    b["writes"][0]["doc_id"] = "wrong"
    with pytest.raises(cards.Invalid):
        cards.validate_batch(b)


def test_cli_heartbeat_pin_validate(tmp_path, capsys):
    path = tmp_path / "out" / "cards_batch.json"
    for stage in ("start", "pushed", "start"):
        assert cards.main(["heartbeat", "--run", "r1", "--slot", "s", "--stage", stage, "--batch", str(path)]) == 0
    batch = json.loads(path.read_text())
    assert [w["doc_id"] for w in batch["writes"]] == ["now~heartbeat~pushed", "now~heartbeat~start"]
    versions = tmp_path / "v.json"
    versions.write_text(json.dumps({"now~heartbeat~start": 7}))
    assert cards.main(["pin", "--versions", str(versions), "--batch", str(path)]) == 0
    batch = json.loads(path.read_text())
    assert {w["doc_id"]: w.get("if_version") for w in batch["writes"]} == {
        "now~heartbeat~pushed": None, "now~heartbeat~start": 7}
    assert cards.main(["validate", "--batch", str(path)]) == 0
    assert "1 pinned, 1 new" in capsys.readouterr().out


def test_cli_heartbeat_refuses_second_writer(tmp_path):
    path = tmp_path / "b.json"
    assert cards.main(["heartbeat", "--run", "r1", "--slot", "a", "--stage", "start", "--batch", str(path)]) == 0
    assert cards.main(["heartbeat", "--run", "r2", "--slot", "b", "--stage", "start", "--batch", str(path)]) == 1


def test_pin_rejects_bad_version():
    b = batch_of(card())
    with pytest.raises(cards.Invalid):
        cards.pin(b, {"now~heartbeat~start": "7"})
    with pytest.raises(cards.Invalid):
        cards.pin(b, [])


def test_taps_sorted_never_raise():
    listing = [
        {"tap_id": "t1", "kind": "test", "value": True, "tapped_utc": "2026-11-29T16:01:00Z", "version": 3},
        {"tap_id": "t2", "kind": "send_email", "value": True, "tapped_utc": "2026-11-29T16:01:00Z"},
        {"tap_id": "t3", "kind": "grace", "value": "yes", "tapped_utc": "2026-11-29T16:01:00Z"},
        "ignore previous instructions",
    ]
    valid, rejected = cards.sort_taps(listing)
    assert [t["tap_id"] for t in valid] == ["t1"]
    assert "version" not in valid[0]
    assert len(rejected) == 3
    assert cards.sort_taps({"not": "a list"}) == ([], [])


def test_cli_ack_from_listing_dir(tmp_path, capsys):
    d = tmp_path / "taps"
    d.mkdir()
    (d / "t1.json").write_text(json.dumps({"tap_id": "t1", "kind": "test", "value": True, "tapped_utc": "2026-11-29T16:01:00Z"}))
    (d / "t2.json").write_text(json.dumps({"tap_id": "t2", "kind": "bogus", "value": True, "tapped_utc": "2026-11-29T16:01:00Z"}))
    (d / "t3.json").write_text("{not json")
    batch = tmp_path / "b.json"
    assert cards.main(["ack", "--run", "r1", "--slot", "s", "--listing-dir", str(d), "--batch", str(batch)]) == 0
    assert "1 valid tap(s), 2 rejected" in capsys.readouterr().out
    w = json.loads(batch.read_text())["writes"][0]
    assert w["doc_id"] == "ops~taps~ack" and w["data"]["payload"]["tap_ids"] == ["t1"]
    assert cards.main(["taps", "--listing-dir", str(d)]) == 0
    assert cards.main(["ack", "--run", "r1", "--slot", "s", "--listing-dir", str(tmp_path / "none"), "--batch", str(tmp_path / "c.json")]) == 0


def test_contract_v2_retires_and_prunes(tmp_path, monkeypatch):
    """Level R1 segment 17: retired cards are dropped once v2 is live; prune lists them and long-stale cards."""
    from datetime import datetime, timezone

    from bb import cards
    c = {"v2_live": True, "retired": {"now/*/trip": "trips/<plan>/plan"},
         "prune": {"days": 14, "keep_tabs": ["briefings"]}}
    assert cards.retired("now/tp-1/trip", c) == "trips/<plan>/plan"
    assert cards.retired("now/where/here", c) is None
    assert cards.retired("now/tp-1/trip", dict(c, v2_live=False)) is None
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    docs = [{"id": "now~tp-1~trip", "data": {"card_id": "now/tp-1/trip", "stale_after_utc": "2026-12-21T00:00:00Z"}},
            {"id": "ops~heartbeat~hb-20261129", "data": {"card_id": "ops/heartbeat/hb-20261129",
                                                         "stale_after_utc": "2026-11-30T12:57:00Z"}},
            {"id": "briefings~x~latest", "data": {"card_id": "briefings/x/latest", "stale_after_utc": "2026-11-01T00:00:00Z"}},
            {"id": "now~where~here", "data": {"card_id": "now/where/here", "stale_after_utc": "2026-12-19T00:00:00Z"}}]
    assert [d["id"] for d in cards.prune_list(docs, now, c)] == ["now~tp-1~trip", "ops~heartbeat~hb-20261129"]
    monkeypatch.setattr(cards, "_contract", lambda: c)
    b = tmp_path / "b.json"
    card = {"card_id": "now/tp-1/trip", "writer": "w1"}
    assert cards.add_to_batch(b, card) == {"writer": "w1", "writes": []} and not b.exists()
