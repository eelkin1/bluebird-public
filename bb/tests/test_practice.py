"""The scoring run once over the practice memos (step 4 P1 segment 8): plumbing, never a claim of skill."""

from datetime import datetime, timezone

from bb import config, outcomes, practice

NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)


def test_every_number_in_a_practice_memo_is_scored_against_what_happened(monkeypatch):
    monkeypatch.setattr(outcomes, "decide", lambda ev, kind, now, get: {"status": "verified", "hit": True, "value": 0.0})
    d = practice.run(config.ROOT, NOW)
    assert d["memos"] >= 48 and d["memos_with_a_number"] < d["memos"]
    assert d["numbers_scored"] == len(d["rows"]) == sum(s["n_events"] for s in d["by_seat"].values())
    for r in d["rows"]:
        assert r["happened"] is True and abs(r["score"] - (1 - r["p"]) ** 2) < 1e-3
    assert any(n["case"] == "kbos-snow-start" and n["event"] == "E1" for n in d["not_scored"])      # a kind with no outcome check
    text = practice.markdown(d)
    assert "not of the forecasters" in text and "| yes |" in text


def test_an_unsettled_question_scores_nothing(monkeypatch):
    monkeypatch.setattr(outcomes, "decide", lambda *a: None)
    d = practice.run(config.ROOT, NOW)
    assert d["rows"] == [] and all(n["why"] for n in d["not_scored"])
