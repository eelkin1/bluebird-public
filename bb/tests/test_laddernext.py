"""The ladder's driver (level 4.1 segment 6a)"""

import json
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from bb import alert, config, ladder, laddernext as ln, refresh
from bb import dispatchnext as dn

ET = ZoneInfo("America/New_York")
NIGHT = date(2027, 1, 14)          # Thursday: S = Fri 01:00
FLAT = [(0.0, 0.0), (24.0, 0.0)]


def at(hhmm, next_day=False):
    h, m = map(int, hhmm.split(":"))
    d = 15 if next_day else 14
    return datetime(2027, 1, d, h, m, 30, tzinfo=ET).astimezone(timezone.utc)


def run_id(now):
    return "a" + now.strftime("%Y%m%dT%H%M%SZ")


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "out").mkdir()
    led = tmp_path / "ledger" / "2027" / "01" / "14"
    led.mkdir(parents=True)
    (led / "a20270114T212230Z.jsonl").write_text(json.dumps(
        {"event": "kville_grace_a", "lead": 1, "night": "2027-01-14", "status": "ok", "p_displayed": 20,
         "paths": {"cold": 0.2, "ice": 0.0, "snow": 0.0, "nws": 0.0, "other": 0.0}}) + "\n")
    monkeypatch.setattr(ladder, "load_cdf", lambda cfg=None: FLAT)
    monkeypatch.setattr(ln, "FETCH", lambda night, now, hhmm, obs: {"nbm": [], "ens": []})
    monkeypatch.setattr(ln, "OBS", lambda night, now: [])
    monkeypatch.setattr(ln, "MODELS", object())
    return tmp_path


def taps(shift=True, grace=False):
    def fake(module, argv):
        assert module == "appstate"
        out = argv[argv.index("--out") + 1]
        st = {"shifts": {"2027-01-14": "night"} if shift else {}, "pushes_paused": False,
              "grace_nights": ["2027-01-14"] if grace else []}
        open(out, "w").write(json.dumps(st))
        return 0, "ok"
    return fake


def number(monkeypatch, p, partial=()):
    def compute(raw, models, night, now, afternoon):
        return refresh.Result(night.isoformat(), refresh.model_issuance(night, now), "S", p, p,
                              {"cold": p}, list(partial)) if p is not None else \
            refresh.Result(night.isoformat(), "16:22", None, None, None, partial=["temperature guidance missing"])
    monkeypatch.setattr(refresh, "compute", compute)


def drive(monkeypatch, now, tap_answer="listed", fake=None, push="sent", card="written"):
    monkeypatch.setattr(dn, "_run", fake or taps())
    seen, kw = [], {}
    rid = run_id(now)
    for _ in range(12):
        ins = ln.next_instruction(rid, now=now, no_commit=True, **kw)
        seen.append(ins)
        kw = {}
        if ins["do"] == "done":
            return seen, ln.load(rid)
        if ins["do"] == "list_taps":
            kw["taps"] = tap_answer
        elif ins["do"] == "push":
            kw["pushed"] = push
        elif ins["do"] == "write_cards":
            kw["cards_result"] = card
    raise AssertionError(seen)


def pushes(seen):
    return [i for i in seen if i["do"] == "push"]


def card_of(root):
    return json.loads((root / "out" / "ladder_batch.json").read_text())["writes"][0]["data"]


def test_which_slot_from_the_clock():
    assert ln.which_slot(at("19:36"))[0] == "ld-20270114-1934"
    assert ln.which_slot(at("21:30"))[0] == "ld-20270114-2134"      # 4 min early
    assert ln.which_slot(at("00:37", next_day=True))[0] == "ld-20270114-0034"
    assert ln.which_slot(at("16:22")) is None


def test_flip_pushes_with_code_wording_recorded_first(root, monkeypatch):
    number(monkeypatch, 0.36)
    seen, st = drive(monkeypatch, at("20:35"))
    assert [i["do"] for i in seen] == ["list_taps", "write_cards", "push", "done"]
    msg = seen[2]["message"]
    assert msg == ("<routine_summary>FORECAST: tonight's grace odds now 36% if nothing has been announced by "
                   "8:35 pm (up since the last update).</routine_summary>")
    rec = json.loads((root / "alerts" / "kv-ladder-ld-20270114-2034.json").read_text())
    assert rec["status"] == "sent" and rec["night"] == "2027-01-14" and rec["pct"] == 36 and rec["family"] == "kville"
    res = json.loads((root / "ops/runs/ladder/2027-01-14/ld-20270114-2034.json").read_text())
    assert res["p_raw"] == 0.36 and res["decision"]["ref_pct"] == 20
    assert seen[-1]["closing"].startswith("ld-20270114-2034 ok · tonight 36% · push: sent")


def test_second_refresh_judges_against_the_last_push(root, monkeypatch):
    number(monkeypatch, 0.36)
    drive(monkeypatch, at("20:35"))
    number(monkeypatch, 0.31)                       # 5 down in an hour; the trend (to 26 next hour) stays above 25
    seen, st = drive(monkeypatch, at("21:35"))
    assert "push" not in [i["do"] for i in seen] and st["decision"]["ref_pct"] == 36
    number(monkeypatch, 0.22)                       # now under 25 and 14 points down
    seen, st = drive(monkeypatch, at("22:35"))
    assert "(down since the last update)" in pushes(seen)[0]["message"]


def test_quiet_exits(root, monkeypatch):
    number(monkeypatch, 0.9)
    seen, st = drive(monkeypatch, at("20:35"), fake=taps(shift=False))
    assert [i["do"] for i in seen] == ["list_taps", "done"] and "not a night-shift night" in seen[-1]["closing"]
    seen, st = drive(monkeypatch, at("21:35"), fake=taps(grace=True))
    assert "grace tapped" in seen[-1]["closing"] and not (root / "alerts").exists()
    seen, st = drive(monkeypatch, at("16:22"))
    assert [i["do"] for i in seen] == ["done"] and "not a ladder time" in seen[-1]["closing"]


def test_refresh_failure_sends_the_days_one_failure_push(root, monkeypatch):
    def boom(night, now, hhmm, obs):
        raise ConnectionResetError("nomads reset")
    monkeypatch.setattr(ln, "FETCH", boom)
    number(monkeypatch, 0.5)
    seen, st = drive(monkeypatch, at("20:35"))
    push = [i for i in seen if i["do"] == "push"]
    assert len(push) == 1 and "evening update couldn't get new model data" in push[0]["message"]
    assert st["reason"] == "refresh_failed" and "ConnectionResetError" in seen[-1]["closing"]
    seen, st = drive(monkeypatch, at("21:35"))     # the next slot fails too: no second failure push
    assert not [i for i in seen if i["do"] == "push"] and "already sent today" in st["fail_push"]


def test_gap_is_a_failure_not_a_silent_skip(root, monkeypatch):
    number(monkeypatch, None)
    seen, st = drive(monkeypatch, at("20:35"))
    assert st["reason"] == "refresh_failed" and [i for i in seen if i["do"] == "push"]


def test_taps_failure_means_no_ladder_push_and_says_so(root, monkeypatch):
    number(monkeypatch, 0.9)
    seen, st = drive(monkeypatch, at("20:35"), tap_answer="failed")
    assert st["reason"] == "taps_failed" and "taps couldn't be read" in pushes(seen)[0]["message"]
    assert "write_cards" not in [i["do"] for i in seen]      # shift unknown: no card


def test_cap_counts_the_outlook(root, monkeypatch):
    (root / "alerts").mkdir()
    for i, aid in enumerate(("kv-outlook-20270114", "kv-ladder-ld-20270114-1934", "kv-ladder-ld-20270114-2034")):
        (root / "alerts" / f"{aid}.json").write_text(json.dumps(
            {"alert_id": aid, "family": "kville", "night": "2027-01-14", "status": "sent", "pct": 40,
             "sending_utc": f"2027-01-15T0{i}:00:00Z"}))
    number(monkeypatch, 0.9)
    seen, st = drive(monkeypatch, at("21:35"))
    assert "cap" in st["decision"]["reason"] and "push" not in [i["do"] for i in seen]


def test_push_lines_pass_the_safety_check():
    from bb import safety
    kv = config.load("kville")["safety"]
    for kind, crossed in (("flip", [(30, "up")]), ("flip", [(70, "down")]), ("soon", [(30, "up")])):
        d = ladder.Decision(True, kind, kind, 42, crossed, soon_pct=50)
        safety.check_push(ln.push_line(d, at("22:34")), 42, kv)


def test_cli(root, capsys, monkeypatch):
    assert ladder.main(["next", "--run", "bad"]) == 1
    assert ladder.main(["nope"]) == 2


def test_card_before_push_and_its_words(root, monkeypatch):
    number(monkeypatch, 0.36)
    seen, st = drive(monkeypatch, at("20:35"))
    c = card_of(root)
    assert c["card_id"] == "kville/ladder/tonight" and c["writer"] == "ld-20270114-2034"
    p = c["payload"]
    assert p["status"] == "ok" and p["pct"] == 36 and p["text"] == "Update 8:35 pm: 36% if nothing has been announced by now."
    assert p["next_update"] == "Next update 9:34 pm." and p["model"] == "4:22 pm model on the newest runs"
    assert c["stale_after_utc"] == "2027-01-15T03:14:00Z"          # 9:34 pm + 40 min, EST


def test_failed_refresh_writes_a_failed_card_then_the_failure_push(root, monkeypatch):
    def boom(night, now, hhmm, obs):
        raise TimeoutError("slow")
    monkeypatch.setattr(ln, "FETCH", boom)
    seen, st = drive(monkeypatch, at("23:35"))
    assert [i["do"] for i in seen] == ["list_taps", "write_cards", "push", "done"]
    p = card_of(root)["payload"]
    assert p["status"] == "failed" and "11:34 pm update couldn't run" in p["text"]
    assert p["next_update"] == "Next update 12:34 am."


def test_late_refresh_card_names_the_945_model_and_shadow(root, monkeypatch):
    number(monkeypatch, 0.36)
    monkeypatch.setattr(ln, "OBS", lambda night, now: [{"valid_utc": "2027-01-15T02:05:00Z", "t2m_k": 272.0}])
    from bb import nightcheck
    monkeypatch.setattr(nightcheck, "e_now_at", lambda rows, nbm, night: (-0.5, "2027-01-15T02:05:00Z"))
    monkeypatch.setattr(nightcheck, "corrected", lambda nbm, night, e: {"e_now_k": -0.5, "corrected_low_k": 271.0})
    seen, st = drive(monkeypatch, at("21:35"))
    p = card_of(root)["payload"]
    assert p["model"].startswith("9:45 pm model")
    assert p["initcheck"] == ("Checked at 9:34 pm: models at 9 pm were 0.9 °F warmer than Raleigh's 9:05 pm reading; "
                              "corrected overnight low 28°F. This correction is still being tested, so it doesn't "
                              "change tonight's number.")


def test_later_refreshes_repeat_the_first_9pm_check(root, monkeypatch):
    """"""
    number(monkeypatch, 0.36)
    from bb import nightcheck
    gaps = iter([(-0.5, "2027-01-15T02:05:00Z"), (-2.0, "2027-01-15T02:00:00Z")])
    monkeypatch.setattr(nightcheck, "e_now_at", lambda rows, nbm, night: next(gaps))
    monkeypatch.setattr(nightcheck, "corrected", lambda nbm, night, e: {"e_now_k": e, "corrected_low_k": 271.0 + e})
    drive(monkeypatch, at("21:35"))
    first = card_of(root)["payload"]["initcheck"]
    drive(monkeypatch, at("23:35"))
    later = card_of(root)["payload"]["initcheck"]
    assert later == first and "Checked at 9:34 pm" in later
    recs = sorted((root / ln.STATE_DIR / "2027-01-14").glob("ld-*.json"))
    assert [json.loads(p.read_text())["init_shadow"]["e_now_k"] for p in recs] == [-0.5, -0.5]


def test_previous_refresh_is_by_time_not_by_name(root):
    """'ld-...-0134' sorts before '-2334' as text; the trend must still see 11:34 pm before 1:34 am."""
    d = root / ln.STATE_DIR / "2027-01-14"
    d.mkdir(parents=True)
    for slot, utc, p in (("ld-20270114-2334", "2027-01-15T04:34:00Z", 0.3), ("ld-20270114-0034", "2027-01-15T05:34:00Z", 0.2)):
        (d / f"{slot}.json").write_text(json.dumps({"slot": slot, "slot_utc": utc, "p_raw": p}))
    assert ln.previous("2027-01-14", "ld-20270114-0134")["slot"] == "ld-20270114-0034"
    assert ln.previous("2027-01-14", "ld-20270114-0034")["slot"] == "ld-20270114-2334"


def test_card_write_failure_is_partial_and_push_still_goes(root, monkeypatch):
    number(monkeypatch, 0.36)
    seen, st = drive(monkeypatch, at("20:35"), card="failed")
    assert pushes(seen) and "update card could not be written" in seen[-1]["closing"]


def test_late_card_names_the_weathernext_run_and_record_logs_both(root, monkeypatch):
    """JC-104: the card says which WeatherNext run is inside the number; the per-refresh record
    keeps S12 and S18 side by side."""
    def compute(raw, models, night, now, afternoon):
        return refresh.Result(night.isoformat(), "21:34", "S", 0.36, 0.36, {"cold": 0.36}, [],
                              wn3_run="18Z", shadow_q={"s12": 0.31, "s18": 0.36})
    monkeypatch.setattr(refresh, "compute", compute)
    monkeypatch.setattr(ln, "OBS", lambda night, now: [])
    seen, st = drive(monkeypatch, at("21:35"))
    p = card_of(root)["payload"]
    assert p["model"].endswith("; WeatherNext 18Z run")
    recs = list((root / "ops" / "runs" / "ladder").rglob("*.json"))
    rec = json.loads(recs[-1].read_text())
    assert rec["wn3_run"] == "18Z" and rec["shadow_q"] == {"s12": 0.31, "s18": 0.36}


def _dry(monkeypatch, now, shift=False):
    monkeypatch.setattr(dn, "_run", taps(shift=shift))
    rid, seen, kw = run_id(now), [], {}
    for _ in range(12):
        ins = ln.next_instruction(rid, now=now, dry_run=True, **kw)
        seen.append(ins)
        kw = {"taps": "listed"} if ins["do"] == "list_taps" else {}
        if ins["do"] == "done":
            return seen, ln.load(rid)
    raise AssertionError(seen)


def test_dry_run_walks_the_path_off_shift_without_card_push_or_commit(root, monkeypatch):
    """Segment 11: the bluebird-run dry run replays the newest slot on any night; it never writes a
    card, never pushes and never commits, and says what it would have pushed."""
    number(monkeypatch, 0.36)
    seen, st = _dry(monkeypatch, at("20:50"))          # 20:34 slot window, but tonight is not a shift night
    assert [i["do"] for i in seen] == ["list_taps", "done"]
    c = seen[-1]["closing"]
    assert c.startswith("DRY RUN ld-20270114-2034 (2027-01-14) ok · 36%") and "would push: FORECAST:" in c
    assert "nothing written to the app, no push, nothing committed" in c
    assert "not a shift night" in " ".join(st["notes"]) and st["no_commit"]
    assert not (root / "alerts" / "kv-ladder-ld-20270114-2034.json").exists()
    assert not (root / "out" / "ladder_batch.json").exists()


def test_dry_run_outside_a_slot_replays_the_last_one(root, monkeypatch):
    number(monkeypatch, 0.10)
    seen, st = _dry(monkeypatch, at("09:30", next_day=True))    # morning: last slot was 00:34
    assert st["slot"] == "ld-20270114-0034" and seen[-1]["closing"].startswith("DRY RUN ld-20270114-0034")
    assert "would push: nothing" in seen[-1]["closing"] or "would push: FORECAST" in seen[-1]["closing"]


def test_dry_run_failure_never_pushes(root, monkeypatch):
    def boom(night, now, hhmm, obs):
        raise TimeoutError("slow")
    monkeypatch.setattr(ln, "FETCH", boom)
    seen, st = _dry(monkeypatch, at("21:40"))
    assert [i["do"] for i in seen] == ["list_taps", "done"]
    assert seen[-1]["closing"].startswith("DRY RUN ld-20270114-2134 (2027-01-14) FAILED (refresh_failed)")


def test_ladder_card_shows_tonight_like_the_kville_card(root, monkeypatch):
    """"""
    number(monkeypatch, 0.002)
    drive(monkeypatch, at("20:35"))
    p = card_of(root)["payload"]
    assert p["pct"] == 0 and p["word"] == "unlikely"          # no readings yet: still learning the arbiter
    assert p["text"] == "Update 8:35 pm: 0% if nothing has been announced by now."


def test_ladder_card_word_uncapped_after_learning(root, monkeypatch):
    rd = root / "data" / "kville" / "readings" / "2027" / "01" / "01"
    rd.mkdir(parents=True)
    rd.joinpath("r.jsonl").write_text("".join(json.dumps({"night": f"2027-01-0{i}", "in_window": True, "tap_id": str(i)})
                                              + "\n" for i in range(1, 8)))
    number(monkeypatch, 0.002)
    drive(monkeypatch, at("20:35"))
    p = card_of(root)["payload"]
    assert p["pct"] == 0 and p["word"] == "almost no chance"


def test_flip_push_carries_the_cards_number(root, monkeypatch):
    d = ladder.Decision(True, "flip", "flip", 0, [(30, "down")], ref_now=36)
    assert "grace odds now 0% " in ln.push_line(d, at("20:35"))
    d = ladder.Decision(True, "flip", "flip", 100, [(70, "up")], ref_now=60)
    assert "grace odds now 100% " in ln.push_line(d, at("20:35"))
