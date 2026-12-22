"""bb.nightdesk (level 4.4b): the K-ville night desk's framed case and its staffing."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest

from bb import config, nightdesk, question, staff


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    return tmp_path


def test_question_is_valid_and_ends_at_the_shift_start():
    now = datetime(2027, 1, 12, 2, 30, tzinfo=UTC)
    early = datetime(2027, 1, 11, 22, 0, tzinfo=UTC)                 # 5 pm ET: the window still opens at 7
    assert nightdesk.question(date(2027, 1, 11), early)["events"][0]["window"]["start_utc"] == "2027-01-12T00:00:00Z"
    q = nightdesk.question(date(2027, 1, 11), now)
    assert question.check(q) == [] and q["night_desk"] is True and q["case"] == "kville-20270111"
    w = q["events"][0]["window"]
    assert w["start_utc"] == "2027-01-12T02:30:00Z"
    assert w["end_utc"] == "2027-01-12T06:00:00Z"                    # Mon night shift starts 01:00 EST
    fri = nightdesk.question(date(2027, 1, 15), now)["events"][0]["window"]
    assert fri["end_utc"] == "2027-01-16T07:30:00Z"                  # Fri night: 02:30
    thr = q["events"][0]["threshold"]
    assert thr["op"] == "<" and abs(thr["value"] - 273.4278) < 1e-3  # the H32 line, 32.5 °F


def test_the_desk_ships_in_shadow():
    assert config.load("kville")["night_desk"]["mode"] == "shadow"


def test_on_from_the_first_tenting_night():
    """"""
    kv = config.load("kville")
    assert kv["night_desk"]["on_from"] == "first_tenting_night"
    first = date.fromisoformat(kv["first_tenting_night"])
    assert nightdesk.mode(kv) == "shadow"
    assert nightdesk.mode(kv, first - timedelta(days=1)) == "shadow"
    assert nightdesk.mode(kv, first) == "on" and nightdesk.mode(kv, str(first + timedelta(days=9))) == "on"
    moved = {**kv, "first_tenting_night": "2027-01-17"}
    assert nightdesk.mode(moved, date(2027, 1, 12)) == "shadow" and nightdesk.mode(moved, date(2027, 1, 17)) == "on"
    off = {**kv, "night_desk": {**kv["night_desk"], "mode": "off"}}
    assert nightdesk.mode(off, first) == "off"                  # off stays off whatever the date


def test_frame_writes_once(root):
    now = datetime(2027, 1, 12, 2, 30, tzinfo=UTC)
    code, out = nightdesk.frame(date(2027, 1, 11), now)
    assert code == 0 and (root / "cases" / "kville-20270111" / "question.json").is_file()
    assert nightdesk.frame(date(2027, 1, 11), now)[0] == 1


def test_staffing_reads_the_night_desk_flag(root):
    q = nightdesk.question(date(2027, 1, 11), datetime(2027, 1, 12, 2, 30, tzinfo=UTC))
    rec = staff.staff(q, night_desk=bool(q["night_desk"]))
    seats = {s["seat"]: s["model"] for s in rec["seats"]}
    assert set(seats) >= {"local-analyst", "red-team"} and rec["night_desk"] is True
    assert "fable" not in seats["red-team"]                          # never Fable on K-ville nights


def test_bb_staff_on_a_framed_case_staffs_the_night_desk(root, capsys):
    nightdesk.frame(date(2027, 1, 11), datetime(2027, 1, 12, 2, 30, tzinfo=UTC))
    assert staff.main(["--case", "kville-20270111"]) == 0
    rec = json.loads(capsys.readouterr().out)
    assert rec["night_desk"] is True and "wildcard" in {s["seat"] for s in rec["seats"]}


# --- segment 6b: the desk number ---------------------------------------------------------------

def test_delta_clips_to_the_kville_backstop():
    d, clipped = nightdesk.delta_from({"p_base": 0.2, "p_team": 0.6})
    assert clipped and abs(d - 0.4) < 1e-9
    d, clipped = nightdesk.delta_from({"p_base": 0.2, "p_team": 0.22})
    assert not clipped and 0 < d < 0.4


def test_desk_number_moves_only_the_cold_path():
    from bb import grace
    paths = {"cold": 0.30, "ice": 0.10, "snow": 0.0, "nws": 0.0, "other": 0.02}
    base = grace.number_a(paths, False)["number_a"]
    up = nightdesk.desk_number(0.4, paths, base)
    assert up["cold"] > 0.30 and up["number_a"] > base and not up["programmed"]
    assert nightdesk.desk_number(0.0, paths, base)["number_a"] == pytest.approx(base)
    prog = nightdesk.desk_number(0.4, paths, 1.0)                 # programmed grace: not the desk's
    assert prog["programmed"] and prog["number_a"] == 1.0


def _seed(root, night="2027-01-11", p_base=0.25, p_team=0.40, cold=0.30):
    from bb import grace
    run = root / "cases" / f"kville-{night.replace('-', '')}" / "runs" / "d20270112T023400Z"
    run.mkdir(parents=True)
    (run / "assembled.json").write_text(json.dumps({"events": [{"event": "E1", "p_base": p_base, "p_team": p_team}]}))
    paths = {"cold": cold, "ice": 0.0, "snow": 0.0, "nws": 0.0, "other": 0.0}
    sd = root / "ops/runs/ladder" / night
    sd.mkdir(parents=True)
    (sd / "ld-2134.json").write_text(json.dumps({"slot": "ld-2134", "p_raw": grace.number_a(paths, False)["number_a"],
                                                 "paths": paths}))
    return paths


def test_record_writes_desk_json_and_a_ledger_line(root):
    _seed(root)
    now = datetime(2027, 1, 12, 2, 50, tzinfo=UTC)
    code, out = nightdesk.record(date(2027, 1, 11), now, root=root, run_id="d20270112T025000Z")
    assert code == 0 and out["number_a_desk"] > out["number_a_base"]
    rec = json.loads((root / "ops/runs/ladder/2027-01-11/desk.json").read_text())
    assert rec["clipped"] is True and rec["delta_logodds"] == 0.4 and rec["desk_run"] == "d20270112T023400Z"
    lines = [json.loads(x) for f in (root / "ledger").rglob("*.jsonl") for x in f.read_text().splitlines()]
    assert [ln["issuer"] for ln in lines] == ["kville_desk"] and lines[0]["event"] == "kville_grace_a"


def test_record_waits_for_both_inputs(root):
    assert nightdesk.record(date(2027, 1, 11), datetime(2027, 1, 12, 2, 50, tzinfo=UTC), root=root)[0] == 1


def test_card_line_only_when_ten_points_apart(root, monkeypatch):
    from bb import grace
    _on(monkeypatch)
    paths = _seed(root, p_base=0.10, p_team=0.40, cold=0.40)         # delta clipped to +0.4: ~+10 points
    nightdesk.record(date(2027, 1, 11), datetime(2027, 1, 12, 2, 50, tzinfo=UTC), root=root)
    p_raw = grace.number_a(paths, False)["number_a"]
    line = nightdesk.card_line("2027-01-11", paths, p_raw, root)
    assert line is None or "forecast team" in line
    small = {**paths, "cold": 0.03}                                    # near the floor the same change is a few points
    assert nightdesk.card_line("2027-01-11", small, grace.number_a(small, False)["number_a"], root) is None
    mid = {**paths, "cold": 0.5}
    line = nightdesk.card_line("2027-01-11", mid, 0.5, root)
    assert line and "higher" in line and "50%" in line


# --- segment 6c: starting the night desk ---------------------------------------------------------

def test_start_says_off_while_switched_off(root, monkeypatch):
    kv = config.load("kville")
    monkeypatch.setattr(nightdesk, "_kv", lambda: {**kv, "night_desk": {**kv["night_desk"], "mode": "off"}})
    code, out = nightdesk.start(date(2027, 1, 11), datetime(2027, 1, 12, 2, 40, tzinfo=UTC), root=root)
    assert code == 10 and out["fire"] is None and "switched off" in out["why"]


def test_start_needs_a_ladder_refresh_tonight(root):
    """Review B1: no ladder refresh means not a shift or dry-run night: the desk doesn't meet."""
    code, out = nightdesk.start(date(2027, 1, 11), datetime(2027, 1, 12, 2, 40, tzinfo=UTC), root=root)
    assert code == 10 and "no ladder refresh" in out["why"]


def _shadow(monkeypatch):
    """"""
    kv = config.load("kville")
    sh = {**kv, "night_desk": {**kv["night_desk"], "mode": "shadow", "on_from": None}}
    monkeypatch.setattr(nightdesk, "_kv", lambda: sh)


def _on(monkeypatch):
    kv = config.load("kville")
    on = {**kv, "night_desk": {**kv["night_desk"], "mode": "on"}}
    monkeypatch.setattr(nightdesk, "_kv", lambda: on)


def test_start_fires_when_the_gate_opens_and_only_once(root, monkeypatch):
    _on(monkeypatch)
    _seed(root, cold=0.40)                                            # tonight ~40%: in the 15-85% band
    now = datetime(2027, 1, 12, 2, 40, tzinfo=UTC)
    code, out = nightdesk.start(date(2027, 1, 11), now, root=root)
    assert code == 0 and out["fire"] == "case:kville-20270111;tier:standard"
    assert (root / "cases/kville-20270111/question.json").is_file()
    assert nightdesk.start(date(2027, 1, 11), now, root=root)[0] == 10


def test_start_stays_closed_when_tonight_is_far_from_the_line(root, monkeypatch):
    _on(monkeypatch)
    _seed(root, cold=0.02)
    code, out = nightdesk.start(date(2027, 1, 11), datetime(2027, 1, 12, 2, 40, tzinfo=UTC), root=root)
    assert code == 10 and out["why"].startswith("gate closed")


def test_gate_looks_at_tonight_only(root):
    """"""
    _seed(root, cold=0.02)
    d = root / "ledger/2027/01/11"
    d.mkdir(parents=True)
    (d / "a20270111T212200Z.jsonl").write_text(json.dumps({"issuer": "bb_baseline", "event": "kville_grace_a",
                                                            "lead": 2, "status": "ok", "p_raw": 0.5}) + "\n")
    rows = nightdesk.gate_nights(date(2027, 1, 11), root)
    assert [r["lead"] for r in rows] == [1] and rows[0]["shift"] is True


def test_night_of_case():
    assert nightdesk.night_of_case("kville-20270111") == date(2027, 1, 11)
    assert nightdesk.night_of_case("rdu-freeze-20261211") is None


def test_night_of_question_is_the_local_date_the_window_opens():
    q = nightdesk.question(date(2027, 1, 15), datetime(2027, 1, 16, 2, 40, tzinfo=UTC))
    assert nightdesk.night_of_question(q) == date(2027, 1, 15)
    assert nightdesk.night_of_question({**q, "night_desk": False}) is None



def test_shadow_scores_every_refresh_but_shows_nothing(root, monkeypatch):
    _shadow(monkeypatch)
    paths = _seed(root, p_base=0.10, p_team=0.40, cold=0.5)
    nightdesk.record(date(2027, 1, 11), datetime(2027, 1, 12, 2, 50, tzinfo=UTC), root=root)
    a = nightdesk.applied("2027-01-11", {**paths, "cold": 0.5}, 0.5, root)
    assert a["mode"] == "shadow" and a["line"] is None and a["why"] is None and a["number_a_desk"] > 0.55
    ln = nightdesk.ledger_line("2027-01-11", "ld-2237", "2027-01-12T03:37:00Z", a, 0.5)
    assert ln["issuer"] == "kville_desk" and ln["slot"] == "ld-2237" and ln["shown"] is False
    _on(monkeypatch)
    a = nightdesk.applied("2027-01-11", {**paths, "cold": 0.5}, 0.5, root)
    assert a["line"] and a["mode"] == "on"


def test_why_line_is_checked():
    ok, err = nightdesk.check_why("Clouds thicken after midnight and the wind stays up, so the fall stalls.")
    assert ok and err is None
    for bad in ("Down to 31 by 1 am.", "Grace is called tonight, go home.", "A freeze is very likely tonight.",
                "x" * 200, "", "Clouds arrive.\nThen wind."):
        assert nightdesk.check_why(bad)[0] is None, bad


def test_why_line_reaches_the_card_only_in_mode_on(root, monkeypatch):
    _shadow(monkeypatch)
    paths = _seed(root)
    (root / "cases/kville-20270111/runs/d20270112T023400Z/why.txt").write_text("Clouds arrive before midnight.\n")
    nightdesk.record(date(2027, 1, 11), datetime(2027, 1, 12, 2, 50, tzinfo=UTC), root=root)
    assert nightdesk.applied("2027-01-11", paths, 0.3, root)["why"] is None
    _on(monkeypatch)
    assert nightdesk.applied("2027-01-11", paths, 0.3, root)["why"] == "Forecast team: Clouds arrive before midnight."
