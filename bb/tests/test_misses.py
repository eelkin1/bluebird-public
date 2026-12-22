"""bb.misses and the live track record line (level 5.3 segment 8, JC-186)."""

import json
from datetime import datetime, timezone

import pytest

from bb import cards, kvtext, ledger, misses

NOW = datetime(2026, 12, 13, 21, tzinfo=timezone.utc)


def setup(tmp_path, p=0.04, hit=True, written="2026-12-13T20:05:26Z"):
    c = tmp_path / "cases" / "rdu-freeze-x"
    c.mkdir(parents=True)
    (c / "question.json").write_text(json.dumps({"case": "rdu-freeze-x", "events": [{
        "id": "E1", "place": {"kind": "station", "station": "KRDU"}, "variable": "air_temperature", "statistic": "min",
        "threshold": {"op": "<", "units": "K", "value": 273.15}, "wording": "KRDU below freezing Friday night.",
        "window": {"start_utc": "2026-12-12T00:00:00Z", "end_utc": "2026-12-12T18:00:00Z", "tz": "America/New_York"}}]}))
    root = tmp_path / "ledger"
    ledger.append([{"kind": "prediction", "issuer": "desk_team", "event": "rdu-freeze-x:E1",
                    "made_utc": "2026-12-11T12:00:00Z", "status": "ok", "p_raw": p}], "m20261211T120000Z",
                  datetime(2026, 12, 11, 12, tzinfo=timezone.utc), version="t", root=root)
    p2 = ledger.append([{"kind": "outcome_event", "event": "rdu-freeze-x:E1", "status": "verified", "hit": hit,
                         "value": 272.04, "units": "K"}], "b20261213T200526Z", NOW, version="t", root=root)
    lines = [json.loads(t) for t in p2.read_text().splitlines()]
    lines[0]["written_utc"] = written
    p2.write_text("".join(json.dumps(ln) + "\n" for ln in lines))
    return tmp_path


def test_finds_a_big_miss_once(tmp_path):
    root = setup(tmp_path)
    ms = misses.find(NOW, root)
    assert len(ms) == 1 and ms[0]["said_p"] == 0.04 and ms[0]["happened"] is True
    misses.save(ms, root)
    assert misses.find(NOW, root) == []                                    # already on file


def test_small_miss_and_old_outcome_ignored(tmp_path):
    assert misses.find(NOW, setup(tmp_path / "a", p=0.8)) == []            # 20 points
    assert misses.find(NOW, setup(tmp_path / "b", written="2026-12-11T00:00:00Z")) == []   # older than 36 h


def test_outcome_written_after_now_is_not_yet_a_miss(tmp_path):
    """"""
    assert misses.find(NOW, setup(tmp_path, written="2026-12-13T21:00:01Z")) == []


def test_card_numbers_from_code_and_explanation_without_digits(tmp_path):
    root = setup(tmp_path)
    misses.save(misses.find(NOW, root), root)
    m = misses.recent(NOW, root)[0]
    c = misses.card(m, "dm-20261214", NOW)
    assert c["card_id"] == "now/miss/rdu-freeze-x-e1"
    assert "we gave 4%" in c["payload"]["title"] and "30°F" in c["payload"]["title"]
    assert c["payload"]["why"] == "Why: not explained yet."
    with pytest.raises(ValueError):
        misses.explain("rdu-freeze-x:E1", "Clouds cleared at 2 am", root)  # a digit: code writes numbers
    misses.explain("rdu-freeze-x:E1", "Clouds cleared after midnight and the wind dropped.", root)
    c = misses.card(misses.recent(NOW, root)[0], "dm-20261214", NOW)
    assert c["payload"]["why"] == "Why: Clouds cleared after midnight and the wind dropped."
    cards.validate_card(c)


def test_live_track_lines_only_in_season():
    rows = [{"issuer": "bb_baseline", "checkpoint": "afternoon", "date": "2027-01-11", "p": 0.7, "y": 1.0},
            {"issuer": "bb_baseline", "checkpoint": "afternoon", "date": "2027-01-12", "p": 0.2, "y": 0.0},
            {"issuer": "bb_baseline", "checkpoint": "afternoon", "date": "2026-12-01", "p": 0.2, "y": 1.0}]
    assert kvtext.live_lines(rows) == ["This season so far (2 nights with a tap): said 60% or more, graced 1 of 1; "
                                       "said 30% or less, graced 0 of 1."]
    assert kvtext.live_lines(rows[2:]) == []
