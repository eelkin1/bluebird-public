import json
from datetime import datetime, timezone

import pytest

from bb import pushtable, requests, settings

RUN = "r20261215T220000Z"
NOW = datetime(2026, 12, 15, 22, 0, tzinfo=timezone.utc)


def test_registry_marks_kville_settings():
    reg = settings.registry()
    assert reg["push.trip_daily"]["kville"] is False
    assert reg["push.kville_outlook"]["kville"] is True and reg["push.watchdog_ladder"]["kville"] is True


def test_set_applies_and_undo_restores(tmp_path):
    a = settings.set_pref(RUN, "push.sw_heads_up", "on", "Owner, app", at="2026-12-15T22:00:00Z", root=tmp_path)
    assert not a["needs_yes"] and settings.get("push.sw_heads_up", tmp_path) == "on"
    b = settings.set_pref(RUN, "push.sw_heads_up", "shadow", "Owner, app", at="2026-12-15T22:01:00Z", root=tmp_path)
    assert settings.get("push.sw_heads_up", tmp_path) == "shadow"
    settings.undo(RUN, b["change_id"], at="2026-12-15T22:02:00Z", root=tmp_path)
    assert settings.get("push.sw_heads_up", tmp_path) == "on"
    settings.undo(RUN, a["change_id"], at="2026-12-15T22:03:00Z", root=tmp_path)
    assert settings.get("push.sw_heads_up", tmp_path) is None
    for key, value in (("push.nope", "on"), ("push.trip_daily", "loud")):
        with pytest.raises(ValueError):
            settings.set_pref(RUN, key, value, "Owner", root=tmp_path)


def test_kville_waits_for_yes(tmp_path):
    p = settings.set_pref(RUN, "push.kville_outlook", "shadow", "Owner, app", at="2026-12-15T22:00:00Z", root=tmp_path)
    assert p["needs_yes"] and settings.get("push.kville_outlook", tmp_path) is None
    assert [i["kind"] for i in settings.items(tmp_path)] == ["setting_pending"]
    settings.confirm(RUN, p["change_id"], at="2026-12-15T22:01:00Z", root=tmp_path)
    assert settings.get("push.kville_outlook", tmp_path) == "shadow"
    with pytest.raises(ValueError):
        settings.confirm(RUN, p["change_id"], root=tmp_path)


def test_pushtable_obeys_the_overlay(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ROOT", tmp_path)
    assert pushtable.table()["watchdog"].get("on_from")
    settings.set_pref(RUN, "push.watchdog", "shadow", "Owner, app", at="2026-12-15T22:00:00Z", root=tmp_path)
    row = pushtable.table()["watchdog"]
    assert row["mode"] == "shadow" and "on_from" not in row and row["mode_source"] == "settings"


def test_undo_and_confirm_through_requests(tmp_path):
    (tmp_path / "plans").mkdir()
    (tmp_path / "plans" / "registry.jsonl").write_text("")
    p = settings.set_pref(RUN, "push.kville_ladder", "shadow", "Owner, app", at="2026-12-15T21:00:00Z", root=tmp_path)
    line = json.dumps({"id": "q-confirm1", "action": "confirm", "change_id": p["change_id"], "door": "app"})
    assert requests.take(RUN, line, NOW, tmp_path)["do"] == "finish"
    assert settings.get("push.kville_ladder", tmp_path) == "shadow"
    line = json.dumps({"id": "q-undo0001", "action": "undo", "change_id": p["change_id"], "door": "app"})
    requests.take(RUN, line, NOW, tmp_path)
    assert settings.get("push.kville_ladder", tmp_path) is None
