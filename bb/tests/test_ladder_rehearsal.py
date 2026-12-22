"""Level 4.2 dry-run evenings (config/ladder.yaml `rehearsal`)"""

import copy
import json
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from bb import config, ladder, laddernext as ln, refresh
from bb import dispatchnext as dn
from bb.tests import test_laddernext as base

ET = ZoneInfo("America/New_York")
NIGHT = date(2026, 12, 22)          # Tuesday in the window; S = Wed 01:00 EST


def at(hhmm, next_day=False):
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 12, 23 if next_day else 22, h, m, 30, tzinfo=ET).astimezone(timezone.utc)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "out").mkdir()
    led = tmp_path / "ledger" / "2026" / "12" / "22"
    led.mkdir(parents=True)
    (led / "a20261222T212230Z.jsonl").write_text(json.dumps(
        {"event": "kville_grace_a", "lead": 1, "night": "2026-12-22", "status": "ok", "p_displayed": 20,
         "p_raw": 0.2, "paths": {"cold": 0.2, "ice": 0.0, "snow": 0.0, "nws": 0.0, "other": 0.0}}) + "\n")
    monkeypatch.setattr(ladder, "load_cdf", lambda cfg=None: base.FLAT)
    monkeypatch.setattr(ln, "FETCH", lambda night, now, hhmm, obs: {"nbm": [], "ens": []})
    monkeypatch.setattr(ln, "OBS", lambda night, now: [])
    monkeypatch.setattr(ln, "MODELS", object())
    return tmp_path


def taps(shifts=None, grace=False):
    def fake(module, argv):
        out = argv[argv.index("--out") + 1]
        open(out, "w").write(json.dumps({"shifts": shifts or {}, "pushes_paused": False,
                                         "grace_nights": ["2026-12-22"] if grace else []}))
        return 0, "ok"
    return fake


def test_window_from_config():
    assert not ladder.is_rehearsal_night(date(2026, 12, 13))
    assert ladder.is_rehearsal_night(date(2026, 12, 14))           # pulled forward (level 5.4)
    assert ladder.is_rehearsal_night(date(2026, 12, 20))
    assert ladder.is_rehearsal_night(date(2027, 1, 9))
    assert not ladder.is_rehearsal_night(date(2027, 1, 10))       # earliest first tenting night
    assert not ladder.is_rehearsal_night(date(2026, 12, 22), {"rehearsal": None})


def test_no_reading_reminders_since_hand_readings_were_dropped():
    assert config.load("kville")["readings"]["card_reminders"] is False
    assert ladder.reading_reminder(NIGHT, at("19:34")) is None


def test_reminders_follow_the_reading_prompts():
    kv = copy.deepcopy(config.load("kville"))      # config.load is cached: never mutate it
    kv["readings"]["card_reminders"] = True
    r = lambda n, t: ladder.reading_reminder(n, t, kv)  # noqa: E731
    assert "about 9:30 pm" in r(NIGHT, at("19:34")) and "27708" in r(NIGHT, at("19:34"))
    assert "about 9:30 pm" in r(NIGHT, at("21:34"))               # still inside the 30-minute tolerance
    assert "about 11:30 pm" in r(NIGHT, at("22:34"))
    assert "about 11:30 pm" in r(NIGHT, at("23:34"))
    assert r(NIGHT, at("00:34", next_day=True)) is None


def test_dry_run_evening_runs_writes_card_and_pushes_labelled(root, monkeypatch):
    base.number(monkeypatch, 0.36)
    seen, st = base.drive(monkeypatch, at("20:35"), fake=taps())
    assert [i["do"] for i in seen] == ["list_taps", "write_cards", "push", "done"]
    assert seen[2]["message"] == ("<routine_summary>FORECAST: Dry run. Tonight's grace odds now 36% if nothing "
                                  "has been announced by 8:35 pm (up since the last update).</routine_summary>")
    rec = json.loads((root / "alerts" / "kv-ladder-ld-20261222-2034.json").read_text())
    assert rec["rehearsal"] is True and rec["status"] == "sent"
    p = base.card_of(root)["payload"]
    assert p["rehearsal"].startswith("Dry run") and "reminder" not in p
    assert "dry-run night" in seen[-1]["closing"]


def test_a_real_shift_night_in_the_window_is_not_labelled(root, monkeypatch):
    base.number(monkeypatch, 0.36)
    seen, st = base.drive(monkeypatch, at("20:35"), fake=taps(shifts={"2026-12-22": "night"}))
    msg = base.pushes(seen)[0]["message"]
    assert "Dry run" not in msg and "rehearsal" not in base.card_of(root)["payload"]


def test_grace_tap_still_stops_a_dry_run_evening(root, monkeypatch):
    base.number(monkeypatch, 0.9)
    seen, st = base.drive(monkeypatch, at("21:35"), fake=taps(grace=True))
    assert [i["do"] for i in seen] == ["list_taps", "done"] and "grace tapped" in seen[-1]["closing"]


def test_outside_the_window_off_shift_stays_quiet(root, monkeypatch):
    base.number(monkeypatch, 0.9)
    monkeypatch.setattr(ladder, "settings", lambda: {**config.load("ladder"), "rehearsal": None})
    seen, st = base.drive(monkeypatch, at("20:35"), fake=taps())
    assert [i["do"] for i in seen] == ["list_taps", "done"] and "not a night-shift night" in seen[-1]["closing"]


def test_labelled_lines_pass_the_safety_check():
    from bb import safety
    kv = config.load("kville")["safety"]
    for kind, crossed in (("flip", [(30, "up")]), ("soon", [(70, "down")])):
        d = ladder.Decision(True, kind, kind, 42, crossed, soon_pct=50)
        safety.check_push(ln.push_line(d, at("22:34"), rehearsal=True), 42, kv)


def test_dry_run_tool_marks_a_rehearsal_evening(root, monkeypatch):
    base.number(monkeypatch, 0.36)
    monkeypatch.setattr(dn, "_run", taps())
    rid = "a20261223T013530Z"
    ins = ln.next_instruction(rid, now=at("20:35"), dry_run=True)
    ins = ln.next_instruction(rid, taps="listed")
    st = ln.load(rid)
    assert st["rehearsal"] is True and st["would_push"].startswith("FORECAST: Dry run.")


def test_live_slot_files_readings_and_context_but_rehearsals_do_not(root, monkeypatch):
    calls = []

    def fake(module, argv):
        calls.append((module, argv[0]))
        if module == "appstate":
            return taps()(module, argv)
        return (1, "boom: IEM reset") if argv[0] == "context" else (0, "ok")
    monkeypatch.setattr(dn, "_run", fake)
    st = {**ln.load("a20261223T013530Z"), "night": "2026-12-22", "slot": "ld-20261222-2034"}
    ln.step_taps(st, "listed", at("20:35"))
    assert calls == [("appstate", "--listing-dir"), ("readings", "ingest"), ("readings", "context")]
    assert st["step"] == "claim" and st["partial"] == [] and st["notes"] == ["readings context failed: boom: IEM reset"]
    calls.clear()
    st = {**ln.load("a20261223T013531Z"), "night": "2026-12-22", "slot": "ld-20261222-2034", "no_commit": True}
    ln.step_taps(st, "listed", at("20:35"))
    assert calls == [("appstate", "--listing-dir")]
