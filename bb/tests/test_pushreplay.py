"""The replay of recorded days reads the repo only and keeps today's push rules."""

from collections import Counter
from datetime import date

from bb import config, planpush, pushreplay


def test_the_replay_keeps_the_rules_on_the_recorded_days():
    a, b = date(2026, 12, 16), date(2026, 12, 20)
    would, held = pushreplay.replay(config.ROOT, a, b)
    assert would and all(h.get("why") for h in held)
    assert not [h for h in would if "Full briefing ready" in h["line"] or "where you're headed (chance" in h["line"]]
    trips = Counter(planpush._at(h).astimezone(planpush.TZ).date() for h in would if h["kind"] == "trip_daily")
    assert all(n == 1 for n in trips.values())
    assert len(would) < len(pushreplay.sent(config.ROOT, a, b))
