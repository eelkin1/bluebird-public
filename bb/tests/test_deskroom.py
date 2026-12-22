"""Desk room and Scorecard rows (level R1 segment 12)."""
import json
import shutil
from datetime import datetime, timezone

from bb import cards, config, deskroom, scoretab

CASE, RUN = "rdu-freeze-20261211-2", "d20261208T165031Z"
NOW = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc)


def _root(tmp_path):
    shutil.copytree(config.ROOT / "cases" / CASE, tmp_path / "cases" / CASE)
    return tmp_path


def test_room_has_every_seat_its_moves_and_the_path(tmp_path, monkeypatch):
    monkeypatch.setattr(cards, "desk_version", lambda: "abc1234")
    root = _root(tmp_path)
    r = deskroom.room(CASE, RUN, root)
    seats = {s["seat"]: s for s in r["seats"]}
    assert set(seats) == {"local-analyst", "ensemble-analyst", "red-team"}
    la = seats["local-analyst"]
    assert la["name"] == "Local Analyst" and la["round"] == 2 and la["filed"]
    mv = la["moves"][0]
    assert (mv["mechanism"], mv["size"], mv["verdict"], mv["accepted"]) == \
        ("Radiational decoupling", "-1.5 °F", "stands", True)
    assert la["dissent"] == [{"event": "E1", "gut_pct": 20, "team_pct": 4}]      # gut 20% against the team's 4%
    assert "29°F" in la["memo_summary"]                                         # code filled the NWS low
    assert seats["red-team"]["role"] == "red_team" and r["red_team"]["verdict"].startswith("Verdict: adjust")
    assert [s["kind"] for s in r["path"][0]["steps"]] == ["baseline", "move", "cap", "team"]
    assert [s["pct"] for s in r["path"][0]["steps"]] == [3, 30, 4, 4]
    assert r["chief"]["decisions"][0]["accepted"] is True
    assert "{{ref:" not in json.dumps(r)                                        # no unrendered number left
    c = deskroom.card(CASE, RUN, NOW, root, writer="w1")
    assert c["card_id"] == "desk/rdu-freeze-20261211-2/d20261208t165031z" and c["payload"]["run_id"] == RUN


def test_a_stale_reference_shows_na_not_a_crash(tmp_path):
    root = _root(tmp_path)
    assert deskroom.text("low {{ref:abcdef123456.nope|degF}} tonight", CASE, RUN, root) == "low (n/a) tonight"


def test_backfill_skips_rooms_the_sweep_already_wrote(tmp_path, monkeypatch):
    root = _root(tmp_path)
    assert deskroom.due(root, NOW) == [(CASE, RUN)]
    log = root / "ops" / "runs" / "sweep"
    log.mkdir(parents=True)
    (log / "w1.jsonl").write_text(json.dumps({"action": "desk_room", "case": CASE, "desk_run": RUN, "ok": True}) + "\n")
    assert deskroom.due(root, NOW) == []
    assert deskroom.desk_runs(root, datetime(2027, 1, 30, tzinfo=timezone.utc), 14) == []     # too old


def test_bins_count_nights_and_flag_thin_ones():
    b = scoretab.bins([(0.05, 0.0), (0.08, 1.0), (0.95, 1.0), (1.0, 1.0)], [0.0, 0.1, 0.5, 1.0])
    assert [x["nights"] for x in b] == [2, 0, 2]                                # 1.0 falls in the last bin
    assert b[0]["said_pct"] == 6 and b[0]["happened_pct"] == 50 and b[0]["few_nights"]
    assert b[1]["said_pct"] is None


def test_kville_backtest_reads_every_usable_night():
    pairs = scoretab.kville_backtest(config.ROOT)
    assert len(pairs) == 250 and all(0 <= p <= 1 and 0 <= y <= 1 for p, y in pairs)
    c = scoretab.kville_card(NOW, config.ROOT, writer="w1")
    assert sum(x["nights"] for x in c["payload"]["backtest"]["bins"]) == 250


def test_seat_report_counts_runs_moves_and_verdicts(tmp_path):
    root = _root(tmp_path)
    rep = {r["seat"]: r for r in scoretab.seat_report(root)}
    la = rep["local-analyst"]
    assert (la["runs"], la["moves"], la["kept"], la["stands"]) == (1, 1, 1, 1)
    assert la["gut_record"] == "no scored cases yet"
    assert rep["red-team"]["models"] == [{"model": "claude-fable-5-2", "runs": 1}]


def test_scorecard_is_written_once_a_day_and_every_card_validates(tmp_path, monkeypatch):
    monkeypatch.setattr(cards, "desk_version", lambda: "abc1234")
    assert scoretab.due(datetime(2026, 12, 16, 14, 27, tzinfo=timezone.utc), tmp_path, "America/New_York")
    assert not scoretab.due(datetime(2026, 12, 16, 15, 27, tzinfo=timezone.utc), tmp_path, "America/New_York")
    ids = [c["card_id"] for c in scoretab.all_cards(NOW, config.ROOT, writer="w1")]
    assert {"scorecard/cases/latest", "scorecard/kville/reliability", "scorecard/seats/report",
            "scorecard/usage/week"} <= set(ids)


def test_wildcard_scout_and_editor_count_as_filed(tmp_path):
    """"""
    root = _root(tmp_path)
    rdir = root / "cases" / CASE / "runs" / RUN
    staff = json.loads((rdir / "staff.json").read_text())
    staff["seats"] += [{"seat": s, "model": "sonnet", "why": "full tier"}
                       for s in ("wildcard", "scout", "standards-editor")]
    (rdir / "staff.json").write_text(json.dumps(staff))
    seats = {s["seat"]: s for s in deskroom.room(CASE, RUN, root)["seats"]}
    assert not any(seats[s]["filed"] for s in ("wildcard", "scout", "standards-editor"))   # nothing filed yet
    (rdir / "challenge").mkdir(exist_ok=True)
    (rdir / "challenge" / "wildcard.json").write_text(json.dumps({"bottom_line": "Three unwritten stories.",
                                                                  "moves": []}))
    (rdir / "scout.json").write_text(json.dumps({"schema": "scout.v1", "items": []}))
    (rdir / "editor.json").write_text(json.dumps({"reply": {"verdict": "approve", "fixes": [{"fix": "x"}],
                                                            "note": "Fine."}}))
    seats = {s["seat"]: s for s in deskroom.room(CASE, RUN, root)["seats"]}
    assert all(seats[s]["filed"] for s in ("wildcard", "scout", "standards-editor"))
    assert seats["wildcard"]["memo_summary"] == "Three unwritten stories."
    assert "found nothing" in seats["scout"]["memo_summary"]
    assert seats["standards-editor"]["memo_summary"].startswith("Approved the briefing as you'll read it, with 1")
