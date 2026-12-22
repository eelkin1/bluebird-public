"""Level 3.2 segment 7: bb gate (with the replay), desk ledger issuers, and the CLI hand-off."""

from __future__ import annotations

import json

import pytest

from bb import cli, gate, ledger


def ns(*ps):
    return [{"lead": i + 1, "p": p} for i, p in enumerate(ps)]


@pytest.mark.parametrize("nights,nt,open_,why", [
    (ns(0.50, 0.05, 0.05), "clear_calm", True, "tonight's odds in band"),
    (ns(0.15, 0.05, 0.05), None, True, "tonight's odds in band"),       # band edges inclusive
    (ns(0.85, 0.95, 0.95), None, True, "tonight's odds in band"),
    (ns(0.10, 0.40, 0.05), None, True, "night 2 odds in band"),
    (ns(0.10, 0.05, 0.40), None, True, "night 3 odds in band"),
    (ns(0.10, 0.05, 0.05, 0.50), None, False, None),                   # night 4 is past the look-ahead
    (ns(0.05, 0.05, 0.05), "cloudy_damp", True, "night type cloudy_damp"),
    (ns(0.95, 0.95, 0.95), "precip_into_dry_air", True, "night type precip_into_dry_air"),
    (ns(0.04, 0.02, 0.02), "cloudy_damp", False, None),                 # D2: night type needs 5-95%
    (ns(0.96, 0.97, 0.97), "clouds_arriving", False, None),
    (ns(0.05, 0.02, 0.02), "clouds_arriving", True, "night type clouds_arriving"),
    (ns(0.05, 0.02, 0.97), "clear_calm", False, None),
    (ns(0.14, 0.86, 0.02), "cold_front", False, None),
])
def test_decide(nights, nt, open_, why):
    g = gate.decide(nights, nt)
    assert g["open"] is open_
    if why:
        assert why in g["reasons"]


def test_shift_nights_only():
    nights = [{"lead": 1, "p": 0.05, "shift": True}, {"lead": 2, "p": 0.5, "shift": False},
              {"lead": 3, "p": 0.02, "shift": True}]
    assert gate.decide(nights, None)["open"] is False
    nights[1]["shift"] = None                                          # unknown counts
    assert gate.decide(nights, None)["open"] is True


def test_unreadable_grace_record_fails_closed(tmp_path, monkeypatch, capsys):
    from bb import config
    monkeypatch.setattr(config, "ROOT", tmp_path)
    assert gate.main([]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["open"] is False and "not convened" in out["gaps"][0]


def test_missing_tonight_noted():
    g = gate.decide([{"lead": 1, "p": None}, {"lead": 2, "p": 0.5}], None)
    assert g["open"] and g["gaps"] == ["tonight's odds missing"]


def test_from_grace_uses_number_a_and_skips_gaps():
    rec = {"nights": [{"lead": 1, "status": "ok", "number_a": 0.4},
                      {"lead": 2, "status": "gap"}]}
    assert gate.from_grace(rec) == [{"lead": 1, "p": 0.4, "shift": None}, {"lead": 2, "p": None, "shift": None}]


def test_replay_on_backtest_nights():
    rep = gate.replay()
    assert rep["nights"] >= 240
    assert 0 < rep["open"] < rep["nights"]
    assert rep["open_without_lookahead"] == 59
    assert rep["open"] == sum(r["open"] for r in rep["rows"])
    assert sum(w["nights"] for w in rep["by_winter"].values()) == rep["nights"]
    # every opened night has a reason; none of the closed nights would pass decide()
    for r in rep["rows"]:
        assert bool(r["reasons"]) is r["open"]


# ---- desk ledger issuers -----------------------------------------------------------------------

def test_desk_lines(tmp_path):
    asm = {"case": "c1", "label": "uncalibrated",
           "events": [{"event": "E1", "p_team": 0.452, "p_team_without_novel": 0.43, "backstop_hit": True,
                       "p_before_backstop": 0.61, "p_team_flat_limit": 0.44, "flat_limit_logodds": 0.4,
                       "moves": [{"seat": "local-analyst", "mechanism_code": "CAD_COLD_BIAS",
                                  "status": "applied"}]}]}
    base = {"events": [{"event": "E1", "p_base": 0.351, "basis": "members+nbm"}]}
    staff = {"seats": [{"seat": "red-team", "model": "claude-fable-5-2"}]}
    memos = {"red-team": {"events": [{"id": "E1", "judgment": {"p": 0.3, "label": "[judgment]"}}]},
             "local-analyst": {"events": [{"id": "E1", "basis_refs": []}]}}
    lines = ledger.desk_lines(asm, base, staff, memos, "2027-01-14T12:00:00Z")
    by = {l["issuer"]: l for l in lines}
    assert set(by) == {"desk_baseline", "desk_team", "desk_team_without_novel", "desk_team_full",
                       "desk_team_flat_limit", "judgment:red-team"}
    assert by["desk_team_full"]["p_raw"] == 0.61 and by["desk_team_flat_limit"]["limit_logodds"] == 0.4
    assert by["desk_team"]["p_displayed"] == 45 and by["desk_team"]["event"] == "c1:E1"
    assert by["judgment:red-team"]["model"] == "claude-fable-5-2"
    p = ledger.append(lines, "r20270114T120000Z", __import__("datetime").datetime(2027, 1, 14, 12),
                      version="t", root=tmp_path)
    assert ledger.verify(tmp_path) == [] and p.is_file()


def test_desk_lines_gap():
    asm = {"case": "c1", "events": [{"event": "E1", "p_team": None, "moves": []}]}
    lines = ledger.desk_lines(asm, {"events": []}, None, {}, "2027-01-14T12:00:00Z")
    assert lines[0]["status"] == "gap"


# ---- bb <cmd> --option reaches the module (argparse REMAINDER can't start with an option) -------

def test_cli_passes_options_through(capsys):
    assert cli.main(["staff", "--night-desk"]) == 0
    assert json.loads(capsys.readouterr().out)["night_desk"] is True
    assert cli.main(["gate", "--night-type", "cloudy_damp"]) in (0, 1)
    capsys.readouterr()
