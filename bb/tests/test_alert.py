"""bb.alert: the evening outlook decision, wording, rationing and at-most-once records (2.6)."""

import copy
import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from bb import alert, cards, config, safety

CFG = copy.deepcopy(config.load("alerts"))      # our own copy: load() is cached and shared with every other test
# the test days below count as arrived unless a test says otherwise
CFG["kville"]["proof"]["delivered"] = {f"2026-11-{d:02d}": {"arrived": True, "at": "16:41"} for d in range(20, 31)}
CFG["kville"]["proof"].pop("waived", None)   # tests set their own waiver
KV = config.load("kville")
PREFS = {"kville": {"swap_margin_points": 20}}
FIRST = date(2027, 1, 10)
SEASON = datetime(2027, 1, 12, 21, 30, tzinfo=timezone.utc)
PRE = datetime(2026, 12, 2, 21, 30, tzinfo=timezone.utc)


def alert_word(p):
    from bb import kvtext
    return kvtext.word(p, learning=True)


def nights(start: date, pcts):
    out = []
    for i, p in enumerate(pcts):
        d = date.fromordinal(start.toordinal() + i)
        out.append({"lead": i + 1, "night": d.isoformat(), "label": "Tonight" if i == 0 else d.strftime("%a %-d %b"),
                    "status": "ok", "pct": p, "word": None if p is None else alert_word(p), "why": "Mostly the app reading dropping to 32 or lower."})
    return out


def st(shifts=None, **kw):
    return {"shifts": shifts or {}, "pushes_paused": False, "paused_until_utc": None, "tenting": True, **kw}


def decide(ns, state, now=SEASON, history=()):
    return alert.decide_outlook(ns, state, list(history), now, CFG, PREFS, FIRST, KV["safety"])


N = nights(date(2027, 1, 12), [12, 35, 64, 20, 10, 10, 10])


def test_shift_night_pushes_tonight_with_notable_nights():
    d = decide(N, st({"2027-01-12": "night"}))
    assert d["push"] and d["reason"] == "night shift tonight"
    assert d["line"] == ("FORECAST: Tonight (your night shift): unlikely (12%) of grace before the shift starts. "
                         "Mostly the app reading dropping to 32 or lower. Next nights: Wed 13 Jan 35%, Thu 14 Jan 64%.")
    assert d["numbers"] == [12, 35, 64] and not d["proof"]


def test_no_shift_no_swap_is_silent_in_season():
    d = decide(N, st())
    assert not d["push"] and "no night shift" in d["reason"]


def test_swap_recommended_without_shift_tonight():
    d = decide(N, st({"2027-01-13": "night"}))
    assert d["push"] and d["reason"] == "swap recommended"
    assert d["swap"] == {"from": "2027-01-13", "to": "2027-01-14", "gain_points": 29}
    assert "Swap worth a look: your Wed 13 Jan shift 35% vs Thu 14 Jan 64%." in d["line"]
    assert d["line"].startswith("FORECAST: Swap")


def test_tonight_is_never_swapped():
    late = nights(date(2027, 1, 12), [5, 70, 10, 10, 10, 10, 10])
    d = decide(late, st({"2027-01-12": "night"}))
    assert d["push"] and d["swap"] is None and "Swap" not in d["line"]


def test_swap_needs_the_margin_and_the_window():
    assert not decide(N, st({"2027-01-14": "night"}))["push"]
    far = nights(date(2027, 1, 12), [12, 35, 30, 10, 90, 10, 10])   # Sat at lead 5 is outside the window
    assert not decide(far, st({"2027-01-13": "night"}))["push"]


def test_pause_tenting_quiet_cap_and_dedupe():
    s = {"2027-01-12": "night"}
    assert decide(N, st(s, pushes_paused=True))["reason"].startswith("pushes paused")
    assert decide(N, st(s, tenting=False))["reason"] == "not tenting this season"
    assert decide(N, st(s), now=datetime(2027, 1, 13, 5, 30, tzinfo=timezone.utc))["reason"] == "quiet hours"
    hist = [{"alert_id": f"kv-flip-{i}", "family": "kville", "status": "sent", "local_date": "2027-01-12"} for i in range(3)]
    assert "cap" in decide(N, st(s), history=hist)["reason"]
    old = [{"alert_id": "kv-outlook-20270112", "family": "kville", "status": "failed", "local_date": "2027-01-12"}]
    assert "already recorded" in decide(N, st(s), history=old)["reason"]


def test_gap_tonight_never_pushes_a_made_up_number():
    g = [dict(N[0], status="gap", pct=None)] + N[1:]
    assert "no number" in decide(g, st())["reason"]
    d = decide(g, st({"2027-01-12": "night"}))                      # shift night: fixed line, no number
    assert d["push"] and d["numbers"] == [] and "%" not in d["line"]


def test_quiet_hours_cross_dst():
    assert alert.in_quiet_hours(datetime(2027, 3, 14, 10, 59, tzinfo=timezone.utc), CFG)
    assert not alert.in_quiet_hours(datetime(2027, 3, 14, 11, 0, tzinfo=timezone.utc), CFG)
    assert alert.in_quiet_hours(datetime(2027, 3, 13, 11, 59, tzinfo=timezone.utc), CFG)  # 06:59 EST


def sent(day: str, hhmm_utc: str, proof=True):
    return {"alert_id": f"kv-outlook-{day.replace('-', '')}", "kind": alert.OUTLOOK, "family": "kville",
            "proof": proof, "status": "sent", "local_date": day, "sent_utc": f"{day}T{hhmm_utc}:00Z"}


def test_preseason_test_push_and_its_stop():
    pn = nights(date(2026, 12, 2), [3, 5, 8, 10, 10, 10, 10])
    d = decide(pn, st(), now=PRE)
    assert d["push"] and d["proof"] and d["reason"] == "pre-season test"
    assert d["line"].endswith("(Pre-season test push.)") and d["line"].startswith("FORECAST: Tonight: unlikely (3%)")
    # 21:40Z = 16:40 EST: on time; 21:50Z = 16:50: late, doesn't count
    five = [sent(f"2026-11-{d:02d}", "21:40") for d in (25, 26, 27, 28, 29)]
    assert not decide(pn, st(), now=PRE, history=five)["push"]
    late = [sent(f"2026-11-{d:02d}", "21:50") for d in (25, 26, 27, 28, 29)]
    assert decide(pn, st(), now=PRE, history=late)["push"]
    assert alert.proof_state(late + five[:1], CFG)["on_time_days"] == ["2026-11-25"]


def _cfg(delivered):
    cfg = copy.deepcopy(CFG)
    cfg["kville"]["proof"]["delivered"] = delivered
    return cfg


def test_only_arrivals_by_the_line_count_and_a_miss_resets():
    days = [f"2026-11-{d:02d}" for d in range(20, 30)]
    ok = {"arrived": True, "at": "16:41"}
    rep = {d: ok for d in days}
    rep[days[3]] = {"arrived": False, "cause": "app open"}          # miss after 3 good days
    rep[days[5]] = {"arrived": True, "at": "16:50"}                  # arrived after 16:45: a miss
    hist = [sent(d, "21:40") for d in days[:9]]
    ps = alert.proof_state(hist, _cfg(rep))
    assert ps["best_streak"] == 3 and ps["streak"] == 3 and not ps["passed"] and ps["active"]
    ps = alert.proof_state(hist + [sent(days[9], "21:40")], _cfg(rep))
    assert ps["streak"] == 4 and ps["stopped"] and not ps["active"]   # 10 pushes, never 5 in a row


def test_five_in_a_row_passes_and_pending_neither_counts_nor_resets():
    days = [f"2026-12-{d:02d}" for d in range(2, 8)]
    rep = {d: {"arrived": True, "at": "16:26"} for d in days}
    del rep[days[2]]                                                  # not reported yet
    hist = [sent(d, "21:25") for d in days]
    ps = alert.proof_state(hist, _cfg(rep))
    assert ps["best_streak"] == 5 and ps["passed"] and not ps["active"]
    assert dict(ps["results"])[days[2]] == "pending"
    assert alert.day_result(sent("2026-12-08", "21:25"), _cfg({"2026-12-08": True})) == "pending"  # no time


def test_a_failed_run_with_no_push_is_a_miss_but_not_a_test_push():
    days = [f"2026-12-{d:02d}" for d in range(2, 6)]
    rep = {d: {"arrived": True, "at": "16:25"} for d in days}
    rep["2026-12-06"] = {"arrived": False, "cause": "run failed at step 4; no push sent"}
    hist = [sent(d, "21:25") for d in days]
    ps = alert.proof_state(hist, _cfg(rep))
    assert dict(ps["results"])["2026-12-06"] == "miss"
    assert ps["streak"] == 0 and ps["best_streak"] == 4 and ps["test_pushes"] == 4 and ps["active"]
    ps = alert.proof_state(hist + [sent("2026-12-07", "21:25")], _cfg({**rep, "2026-12-07": {"arrived": True, "at": "16:25"}}))
    assert ps["streak"] == 1 and [d for d, _ in ps["results"]][-2:] == ["2026-12-06", "2026-12-07"]


def test_a_waiver_passes_the_check_and_stops_test_pushes():
    days = [f"2026-12-{d:02d}" for d in range(2, 6)]
    cfg = _cfg({d: {"arrived": True, "at": "16:25"} for d in days})
    cfg["kville"]["proof"]["waived"] = {"date": "2026-12-06", "by": "Owner"}
    ps = alert.proof_state([sent(d, "21:25") for d in days], cfg)
    assert ps["passed"] and not ps["active"] and ps["best_streak"] == 4 and ps["waived"]


def test_shift_night_with_a_gap_card_pushes_the_fixed_line():
    gap = [dict(n, status="gap", pct=None) if n["lead"] == 1 else n for n in N]
    d = decide(gap, st({"2027-01-12": "night"}))
    assert d["push"] and d["numbers"] == []
    assert d["line"] == "FORECAST: tonight's number is not available (data gap). Check the K-ville tab."
    assert not decide(gap, st())["push"]                              # no shift: the card says it
    with pytest.raises(safety.Unsafe):
        alert.check_numbers("FORECAST: tonight's number is not available.", [], KV["safety"], CFG)


def test_no_test_push_once_the_season_starts():
    assert not decide(N, st())["push"]


def test_numbers_must_match_the_cards():
    with pytest.raises(safety.Unsafe):
        alert.check_numbers("FORECAST: Tonight: 12% then 40%.", [12, 41])
    with pytest.raises(safety.Unsafe):
        alert.check_numbers("FORECAST: Tonight: 12%. You can leave the tent.", [12])


def batch_with(ns):
    writes = []
    for n in ns:
        writes.append({"op": "set", "collection": "cards", "doc_id": f"kville~grace~night{n['lead']}",
                       "data": {"card_id": f"kville/grace/night{n['lead']}",
                                "payload": {"lead": n["lead"], "night": n["label"], "night_date": n["night"],
                                            "display_pct": n["pct"], "number_a_pct": n["pct"], "why": n["why"]}}})
    return {"writer": "x", "writes": writes}


def test_outlook_cli_records_before_push_and_done_updates(tmp_path):
    (tmp_path / "out").mkdir()
    b = tmp_path / "out/cards_batch.json"
    b.write_text(json.dumps(batch_with(N)))
    a = tmp_path / "out/appstate.json"
    a.write_text(json.dumps(st({"2027-01-12": "night"})))
    code, msg = alert.outlook("r1", "da-20270112", b, a, SEASON, tmp_path, do_commit=False)
    assert code == alert.SENT and msg.startswith("PUSH: FORECAST: Tonight (your night shift): 12%")
    rec = json.loads((tmp_path / "alerts/kv-outlook-20270112.json").read_text())
    assert rec["status"] == "sending" and rec["line"] == msg[len("PUSH: "):]
    code, msg = alert.outlook("r2", "da-20270112", b, a, SEASON, tmp_path, do_commit=False)
    assert code == alert.NOTHING and "already recorded" in msg
    assert alert.done("r2", "kv-outlook-20270112", "sent", SEASON, tmp_path, False)[0] == alert.REFUSED
    assert alert.done("r1", "kv-outlook-20270112", "sent", SEASON, tmp_path, False)[0] == alert.SENT
    rec = json.loads((tmp_path / "alerts/kv-outlook-20270112.json").read_text())
    assert rec["status"] == "sent" and rec["sent_utc"] == "2027-01-12T21:30:00Z"


def test_outlook_cli_without_app_state_is_silent(tmp_path):
    b = tmp_path / "b.json"
    b.write_text(json.dumps(batch_with(N)))
    code, msg = alert.outlook("r1", "s", b, tmp_path / "missing.json", SEASON, tmp_path, do_commit=False)
    assert code == alert.NOTHING and "app state" in msg


def test_outlook_number_travels_with_its_word_and_falls_back_without_one():
    d = decide(N, st({"2027-01-12": "night"}))
    assert "unlikely (12%) of grace before the shift starts" in d["line"]
    bare = [dict(n, word=None) for n in N]
    assert "12% chance of grace before the shift starts" in decide(bare, st({"2027-01-12": "night"}))["line"]
