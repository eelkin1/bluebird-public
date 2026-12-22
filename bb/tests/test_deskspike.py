import json
from datetime import datetime, timezone

from bb import deskspike

NOW = datetime(2026, 12, 15, 19, 0, 30, tzinfo=timezone.utc)


def test_parse_accepts_spike_line_inside_payload_wrapper():
    txt = "<routine-fire-payload>spike:ab12cd;sent:2026-12-15T19:00:00Z;door:app</routine-fire-payload>"
    assert deskspike.parse(txt) == {"spike": "ab12cd", "sent_utc": "2026-12-15T19:00:00Z", "door": "app"}


def test_parse_rejects_other_text():
    assert deskspike.parse("make the chief argue") is None
    assert deskspike.parse("spike:ab;sent:2026-12-15T19:00:00Z;door:app") is None  # id too short


def test_record_with_fresh_hook_marker(tmp_path):
    marker = tmp_path / "m.json"
    marker.write_text(json.dumps({"finished_utc": "2026-12-15T19:00:10Z", "uv_sync": "ok"}))
    rec = deskspike.record("spike:ab12cd;sent:2026-12-15T19:00:00Z;door:chat", "x20261215T190030Z", NOW, marker,
                           root=tmp_path)
    assert rec["ok"] and rec["hook_ran"] and rec["latency_s"] == 30
    assert "30 s" in rec["push"] and "settings loaded" in rec["push"] and "(chat)" in rec["push"]
    saved = json.loads((tmp_path / rec["path"]).read_text())
    assert saved["door"] == "chat" and saved["uv_sync"] == "ok"


def test_record_without_marker_says_settings_not_loaded(tmp_path):
    rec = deskspike.record("spike:ab12cd;sent:2026-12-15T19:00:00Z;door:app", "x20261215T190030Z", NOW,
                           tmp_path / "missing.json", root=tmp_path)
    assert rec["ok"] is False and "NOT loaded" in rec["push"]


def test_record_stale_marker_is_not_this_session(tmp_path):
    marker = tmp_path / "m.json"
    marker.write_text(json.dumps({"finished_utc": "2026-12-15T10:00:00Z", "uv_sync": "ok"}))
    rec = deskspike.record("spike:ab12cd;sent:2026-12-15T19:00:00Z;door:app", "r1", NOW, marker, root=tmp_path)
    assert rec["hook_ran"] is False


def test_no_spike_line(tmp_path):
    rec = deskspike.record("hello", "r1", NOW, tmp_path / "m.json", root=tmp_path)
    assert rec["ok"] is False and "no test line" in rec["push"]
