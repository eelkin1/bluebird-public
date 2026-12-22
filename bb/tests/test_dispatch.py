"""bb.dispatch: the afternoon slot and the shared footer card (level 2.6)."""

from datetime import datetime, timezone

from bb import dispatch, heartbeat

A = dispatch.slot_cfg("afternoon")


def test_afternoon_slot_ids_and_dst():
    s = heartbeat.slot_for(datetime(2027, 1, 12, 21, 23, tzinfo=timezone.utc), A)   # 16:23 EST
    assert s.slot_id == "da-20270112" and s.late_minutes == 1
    s = heartbeat.slot_for(datetime(2027, 3, 15, 20, 22, tzinfo=timezone.utc), A)
    assert s.slot_id == "da-20270315" and s.late_minutes == 0
    # a 10:00 ET Run now belongs to yesterday's afternoon slot, late
    s = heartbeat.slot_for(datetime(2027, 1, 12, 15, 0, tzinfo=timezone.utc), A)
    assert s.slot_id == "da-20270111" and s.late_minutes > 1000


def test_footer_card_stale_at_next_morning_slot_plus_grace():
    now = datetime(2027, 1, 12, 21, 30, tzinfo=timezone.utc)               # 16:30 EST
    (card,) = dispatch.footer_cards("r1", "da-20270112", "pushed", "ok", now, version="abc")
    assert card["card_id"] == "now/heartbeat/pushed" and card["writer"] == "da-20270112"
    assert "2027-01-13T12:57:00Z" <= card["stale_after_utc"] <= "2027-01-13T12:58:00Z"


def test_next_footer_slot_from_the_morning():
    now = datetime(2027, 1, 12, 13, 0, tzinfo=timezone.utc)                # 08:00 EST
    assert dispatch.next_footer_slot(now) == datetime(2027, 1, 12, 21, 22, tzinfo=timezone.utc)


def test_wn3_footer_card_from_cache_status():
    from types import SimpleNamespace
    init = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    now = datetime(2026, 12, 8, 21, 0, tzinfo=timezone.utc)
    cache = SimpleNamespace(status={"init": init, "late": False})
    card = dispatch.wn3_footer_card("da-20261208", now, loader=lambda repo: cache)
    assert card["card_id"] == "ops/wn3/status" and card["payload"] == {"cycle_utc": "2026-12-08T12:00:00Z", "status": "ok"}
    # stale when the next cycle (18Z) is due and missing: 18Z + 7.75 h + 1.5 h = 03:15Z next day
    assert card["stale_after_utc"] == "2026-12-09T03:16:00Z"
    assert dispatch.wn3_footer_card("x", now, loader=lambda repo: SimpleNamespace(status=None)) is None

    def boom(repo):
        raise RuntimeError("git fetch failed")
    assert dispatch.wn3_footer_card("x", now, loader=boom) is None
