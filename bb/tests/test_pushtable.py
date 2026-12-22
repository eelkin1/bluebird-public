"""B14: one test walks the whole push table (level 4.5 segment 1)."""

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from bb import alert, config, ladder, pushtable

UTC = timezone.utc
ROOT = config.ROOT


def _t(s):
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


def test_every_row_resolves_and_is_well_formed():
    t = pushtable.table()
    for kind, r in t.items():
        assert r["family"], kind
        assert r["per"] in pushtable.PERS, kind
        assert r["quiet"] in pushtable.QUIETS, kind
        assert (r["cap_n"] or 0) >= 1 or r["budget"] == "in" or kind == "minute_warning", kind     # official warnings have no cap
        assert r["mode"] in ("on", "shadow"), kind


def test_every_push_kind_in_code_has_a_row():
    """A push kind written by any bb module must be in the table (no push outside B14)."""
    kinds = set()
    for f in (ROOT / "bb").glob("*.py"):
        src = f.read_text()
        if "alert_id" not in src:
            continue
        kinds |= set(re.findall(r'"kind":\s*"([a-z_]+)"', src))
    kinds |= {alert.OUTLOOK, alert.KV_FAIL}
    kinds.discard("prediction")          # ledger lines, not pushes
    missing = kinds - set(pushtable.table())
    assert not missing, f"push kinds with no push_table row: {missing}"


def test_table_matches_the_modules_that_already_push():
    cfg = config.load("alerts")
    t = pushtable.table(cfg)
    assert t["kville_outlook"]["cap_n"] == cfg["kville"]["daily_cap"] == t["kville_ladder"]["cap_n"]
    assert all(r["budget"] in pushtable.BUDGETS for r in t.values())
    assert all(r["budget"] == "over" for k, r in t.items() if pushtable.kville_kind(k))
    assert t["lookahead"]["cap_n"] == 1 and t["lookahead"]["per"] == "week"
    assert t["briefing_ready"]["line"] == cfg["briefing_ready"]["line"]
    # standard quiet hours are alert.in_quiet_hours, minute for minute over a whole day
    for h in range(24):
        for m in (0, 30, 59):
            now = _t(f"2026-12-14T{h:02d}:{m:02d}:00")
            assert pushtable.quiet("kville_outlook", now, cfg) == alert.in_quiet_hours(now, cfg)


def test_flip_quiet_is_the_shift_start():
    cfg = config.load("alerts")
    night = date(2027, 1, 22)   # a Friday: late shift start
    s = ladder.shift_start(night)
    assert not pushtable.quiet("kville_ladder", s - timedelta(minutes=1), cfg, s)
    assert pushtable.quiet("kville_ladder", s, cfg, s)
    with pytest.raises(ValueError):
        pushtable.quiet("kville_ladder", s, cfg)


def _rec(kind, sent, **kw):
    return dict({"kind": kind, "status": "sent", "sent_utc": sent}, **kw)


def test_one_daily_limit_covers_every_kind(tmp_path):
    """"""
    cfg = config.load("alerts")
    now = _t("2026-12-21T20:00:00")       # 3 pm ET, four a day, the last kept for storms
    hist = [_rec("briefing_ready", "2026-12-21T12:01:00Z"), _rec("sw_heads_up", "2026-12-21T12:16:00Z")]
    assert pushtable.check("sw_heads_up", hist, now, tmp_path, cfg, group="cold")[0]
    hist.append(_rec("kville_outlook", "2026-12-21T19:00:00Z"))      # K-ville counts in the total
    ok, why = pushtable.check("sw_heads_up", hist, now, tmp_path, cfg, group="cold")
    assert not ok and "kept for storms" in why
    assert pushtable.check("sw_heads_up", hist, now, tmp_path, cfg, group="snow")[0]
    hist.append(_rec("sw_heads_up", "2026-12-21T19:30:00Z", group="snow"))
    for kind in ("sw_heads_up", "trip_daily", "watchdog", "request_overdue"):
        ok, why = pushtable.check(kind, hist, now, tmp_path, cfg, key="x", group="snow")
        assert not ok and "daily limit reached (4 of 4" in why, kind
    for kind in ("kville_outlook", "kville_failed", "briefing_ready", "briefing_failed"):
        assert pushtable.check(kind, hist, now, tmp_path, cfg, key="x")[0], kind
    assert pushtable.check("trip_daily", hist, now + timedelta(days=1), tmp_path, cfg, key="x")[0]
    assert pushtable.check("trip_daily", [dict(r, status="failed") for r in hist], now, tmp_path, cfg, key="x")[0]


def test_kville_keeps_its_own_three_a_day(tmp_path):
    cfg = config.load("alerts")
    now = _t("2027-01-20T20:00:00")
    hist = [_rec("kville_outlook", f"2027-01-20T1{i}:00:00Z") for i in range(5, 8)]
    ok, why = pushtable.check("kville_outlook", hist, now, tmp_path, cfg)
    assert not ok and "kville cap reached (3 of 3" in why


def test_the_newest_choice_of_limit_wins(tmp_path, monkeypatch):
    from bb import settings
    cfg = config.load("alerts")
    assert pushtable.limit(None, cfg, tmp_path) == cfg["daily_limit"]["n"] == 4
    app = {"push_limit": {"n": 2, "tapped_utc": "2026-12-21T10:00:00Z"}}
    assert pushtable.limit(app, cfg, tmp_path) == 2
    assert pushtable.limit({"push_limit": {"n": 19, "tapped_utc": "2026-12-21T10:00:00Z"}}, cfg, tmp_path) == 4
    monkeypatch.setattr(settings, "effective", lambda root=None: {"push.daily_limit": {"value": "6", "since": "2026-12-21T11:00:00Z"}})
    assert pushtable.limit(app, cfg, tmp_path) == 6
    app["push_limit"]["tapped_utc"] = "2026-12-21T12:00:00Z"
    assert pushtable.limit(app, cfg, tmp_path) == 2


def test_quiet_hours_follow_him_but_kville_stays_eastern():
    cfg = config.load("alerts")
    now = _t("2026-12-14T06:30:00")
    assert not pushtable.quiet("sw_heads_up", now, cfg) and pushtable.quiet("kville_outlook", now, cfg)


def test_lookahead_once_a_local_week_and_kill_switches(tmp_path):
    cfg = config.load("alerts")
    sun = _t("2026-12-28T00:12:00")
    assert pushtable.check("lookahead", [], sun, tmp_path, cfg)[0]
    sent = [_rec("lookahead", "2026-12-28T00:12:30Z")]
    assert not pushtable.check("lookahead", sent, _t("2026-12-28T00:40:00"), tmp_path, cfg)[0]
    assert pushtable.check("lookahead", sent, _t("2027-01-04T00:12:00"), tmp_path, cfg)[0]
    assert pushtable.check("sw_heads_up", [], _t("2026-12-21T06:00:00"), tmp_path, cfg) == (False, "quiet hours")
    assert pushtable.check("lookahead", [], sun, tmp_path, cfg, appstate={"pushes_paused": True})[0] is False
    (tmp_path / "ops").mkdir()
    (tmp_path / "ops" / "PAUSE").write_text("")
    assert pushtable.check("lookahead", [], sun, tmp_path, cfg) == (False, "ops/PAUSE exists")


def test_dst_change_keeps_local_quiet_hours():
    cfg = config.load("alerts")
    assert pushtable.quiet("sw_heads_up", _t("2027-03-14T10:59:00"), cfg)
    assert not pushtable.quiet("sw_heads_up", _t("2027-03-14T11:00:00"), cfg)
    assert pushtable.quiet("sw_heads_up", _t("2027-03-13T11:59:00"), cfg)


def test_standing_watch_and_lookahead_on_after_the_shadow_week():
    """"""
    t = pushtable.table()
    assert t["sw_heads_up"]["mode"] == t["sw_changed"]["mode"] == t["lookahead"]["mode"] == "on"


def test_a_lost_request_push_never_uses_up_a_kville_or_briefing_push(tmp_path):
    """"""
    cfg = config.load("alerts")
    t = pushtable.table(cfg)
    assert t["request_overdue"]["family"] == "requests" and t["request_overdue"]["per"] == "local_day"
    assert t["request_overdue"]["cap_n"] == config.load("requests")["overdue_push_day_max"]
    assert all(r["family"] != "requests" for k, r in t.items() if k != "request_overdue")
    now = _t("2026-12-21T20:00:00")       # 3 pm ET
    hist = [_rec("request_overdue", f"2026-12-21T1{i}:00:00Z", request=f"q-x{i}") for i in range(5)]
    for kind, key in (("kville_failed", None), ("watchdog_kville", None),
                      ("briefing_failed", "rdu-snow"), ("briefing_ready", "q-x1")):
        ok, why = pushtable.check(kind, hist, now, tmp_path, cfg, key=key)
        assert ok, (kind, why)
    ok, why = pushtable.check("request_overdue", hist, now, tmp_path, cfg)
    assert not ok and "requests cap reached" in why


def test_the_settings_control_offers_the_same_limits_and_its_tap_is_read():
    from bb import appstate, cards
    cfg = config.load("alerts")
    js = (ROOT / "app/src/js/55-settings.js").read_text()
    m = re.search(r"const PUSH_LIMIT = \{ n: (\d+), options: \[([\d, ]+)\], kvilleDay: (\d+) \}", js)
    assert (int(m[1]), [int(x) for x in m[2].split(",")], int(m[3])) == \
        (cfg["daily_limit"]["n"], cfg["daily_limit"]["options"], cfg["kville"]["daily_cap"])
    tap = {"tap_id": "limit-20261221150000-ab1", "kind": "push_limit", "value": True, "tapped_utc": "2026-12-21T15:00:00Z", "n": 2}
    good, bad = cards.sort_taps([tap, dict(tap, tap_id="x", n="2")])
    assert [t["n"] for t in good] == [2] and len(bad) == 1
    assert pushtable.limit(appstate.state(good, now=_t("2026-12-21T16:00:00")), cfg, ROOT) == 2
