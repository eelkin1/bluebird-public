"""bb.scorecard: the Scorecard by season (level 5.3 segment 4, JC-183)."""

from datetime import date, datetime, timedelta, timezone

from bb import cards, scorecard


def row(day: date, truth: float, cold_members: bool, station="KBOS", season="DJF"):
    v = 268.0 if cold_members else 275.0
    return {"station": station, "day": day.isoformat(), "lead": 1, "kind": "temp_min", "season": season,
            "not_independent": False, "truth": truth, "lines": (270.0, 280.0),
            "members": {"gefs": {str(i): v for i in range(5)}, "ecmwf": {str(i): v for i in range(5)}},
            "nbm": {"10": v - 2, "50": v, "90": v + 2},
            "wn3_hours": [(v - 2, v, v + 2)] * 24}


def test_good_forecasts_beat_climatology():
    rows = [row(date(2025, 1, 1) + timedelta(days=i), 267.0 if i % 3 == 0 else 276.0, i % 3 == 0) for i in range(30)]
    t = scorecard.season_table(scorecard.items(rows))
    assert len(t) == 1
    r = t[0]
    assert r["days"] == 30 and r["base_rate"] == 0.167         # 10 cold days of 30, over two lines (60 items)
    for k in ("nbm", "members", "baseline", "wn3"):
        assert r[k]["bss"] > 0.5 and r[k]["n"] == 60
    assert r["temp_error_k"]["n"] == 60


def test_card_validates_and_markdown_names_not_independent():
    rows = [row(date(2025, 1, 1) + timedelta(days=i), 276.0, False) for i in range(10)]
    t = scorecard.season_table(scorecard.items(rows))
    t[0]["not_independent"] = True
    md = scorecard.markdown(t, [{"family": "desk", "issuer": "judgment:x", "checkpoint": "start",
                                 "collecting": "collecting (1 of 50)"}], "now")
    assert "(not independent)" in md and "collecting (1 of 50)" in md
    c = scorecard.card(t, [], datetime(2026, 12, 13, tzinfo=timezone.utc))
    assert c["card_id"] == "scorecard/season/archive" and c["payload"]["archive"][0]["place"] == "KBOS"
    cards.validate_card(c)
