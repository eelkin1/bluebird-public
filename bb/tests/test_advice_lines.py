"""Review W1, "how they fit together" 2: a question the morning can ask must end in words. Every kind of event it frames
has a line for every kind of plan, or is listed in config/events.yaml skeleton.act.silent."""

from datetime import datetime, timedelta, timezone

import pytest

from bb import config, morningbrief, skeleton

UTC = timezone.utc
KBOS = {"code": "kbos", "lat": 42.3606, "lon": -71.0097, "name": "Boston Logan (KBOS)"}
KRDU = {"code": "krdu", "lat": 35.8776, "lon": -78.7875, "name": "Raleigh-Durham airport (KRDU)"}
MONTHS = (1, 4, 7, 10)


def framed(kind: str | None, month: int) -> list[dict]:
    now = datetime(2027, month, 12, 11, tzinfo=UTC)
    cold = month in config.load("morningbrief")["cold_months"]
    if kind is None:
        return morningbrief.today_events({"place": "Boston", "stations": ["kbos"]}, now, cold)[2]
    p = {"id": "x", "type": kind, "start": f"{now + timedelta(days=2):%Y-%m-%dT%H:%M:%SZ}",
         "end": f"{now + timedelta(days=2, hours=3):%Y-%m-%dT%H:%M:%SZ}", "place": KBOS, "to": KRDU}
    evs = morningbrief.plan_events(p, now, cold)[2]
    for group in ("cold", "snow", "snow_major", "wind", "ice", "ice_hi", "rain"):      # what a Standing Watch card can add
        d = p["start"][:10]
        rec = {"places": [{"id": "pl", "plan_id": "x"}],
               "cards": [{"place": "pl", "level": "heads_up", "group": group, "first": d, "last": d}]}
        with pytest.MonkeyPatch.context() as m:
            m.setattr(morningbrief, "_screen", lambda root: rec)
            e = morningbrief.plan_watch_event(now, None, p, [])
        assert e, group
        evs = evs + [e]
    return evs


@pytest.mark.parametrize("kind", [None, "trip", "flight", "train", "drive", "outdoor_event"])
def test_every_event_the_morning_can_ask_has_a_line_or_is_silent_on_purpose(kind):
    act = config.load("events")["skeleton"]["act"]
    silent = act["silent"].get(kind, [])
    ruled = {c for r in act["rules"][kind or "none"] for c in r["for"]}
    assert not ruled & set(silent)
    for month in MONTHS:
        for e in framed(kind, month):
            c = skeleton.event_class(e)
            if c is None:
                assert e["variable"] == "snow_depth_new" and e["threshold"]["value"] < 0.0254      # a dusting: never the call
                continue
            assert c in ruled or c in silent, (kind, month, e["wording"], c)
            if c in ruled:
                assert skeleton.advice([(e, 0.95)], kind)["do"]
