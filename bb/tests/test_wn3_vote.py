"""Level 3.5 fix F2b: WeatherNext 3 as a second ECMWF-family vote (JC-82)."""

from __future__ import annotations

import pytest

from bb import assemble, baseline as bl, events
from bb.tests.test_assemble_shifts import T32, ev, move, mp

# 4 GEFS members (2 hit), 4 ECMWF members (none hit): raw p = 0.5*0.5 + 0.5*0 = 0.25
PATHS = ([mp("gefs", f"g{i}", {24: T32 - 1.0 if i < 2 else T32 + 0.3}) for i in range(4)]
         + [mp("ecmwf", f"e{i}", {24: T32 + 0.3}) for i in range(4)])


def wn3(p50=T32, lead=30, spread=1.0):
    return {"ref": "abc123abc123", "init_utc": "2027-01-13T18:00:00Z", "lead_start_h": lead,
            "hourly": [[p50 - spread, p50, p50 + spread]] * 3, "p_shown": 0.5}


def test_vote_weights_quarter_and_value():
    b = bl.event_baseline(ev(), PATHS, None, wn3_entry=wn3())
    c = b["centres"]
    assert c["noaa"]["weight"] == pytest.approx(0.5)
    assert c["ecmwf"]["weight"] == pytest.approx(0.25) and c["wn3"]["weight"] == pytest.approx(0.25)
    assert b["p_wn3_vote"] == pytest.approx(0.5) and b["wn3_ref"] == "abc123abc123"
    assert b["p_base"] == pytest.approx(0.25 + 0.0 + 0.125)


def test_no_vote_beyond_tested_leads_or_without_entry():
    b = bl.event_baseline(ev(), PATHS, None, wn3_entry=wn3(lead=200))
    assert b["p_wn3_vote"] is None and b["p_base"] == pytest.approx(0.25)
    assert any("beyond the tested range" in g for g in b["gaps"])
    assert bl.event_baseline(ev(), PATHS, None)["p_base"] == pytest.approx(0.25)


def test_no_vote_without_members():
    b = bl.event_baseline(ev(), [], None, wn3_entry=wn3())
    assert b["p_base"] is None and b["p_wn3_vote"] is None


def test_assemble_without_moves_matches_baseline():
    a = assemble.assemble_event(ev(), PATHS, None, [], wn3_entry=wn3())
    assert a["p_team"] == pytest.approx(a["p_base"]) and a["p_base"] == pytest.approx(0.375)


def test_degF_move_moves_the_vote_too():
    m = assemble.check_move(move("RADIATIONAL_DECOUPLING", "degF_shift", -1.0))
    e = events.parse(ev(), bl._cfg())
    q_moved = bl.wn3_vote_p(wn3(), e, bl._cfg(), m["delta_k"])
    assert q_moved > 0.5
    a = assemble.assemble_event(ev(), PATHS, None, [m], wn3_entry=wn3())
    (mv,) = a["moves"]
    # members: GEFS +0.3 K members flip at -0.56 K, ECMWF too -> members all hit; vote q_moved
    assert mv["p_alone"] == pytest.approx(0.5 + 0.25 + 0.25 * q_moved)


def test_run_inputs_reads_baseline_wn3(tmp_path):
    import json
    (tmp_path / "baseline_inputs.json").write_text(json.dumps({"members": []}))
    (tmp_path / "baseline.json").write_text(json.dumps({"wn3_inputs": {"E1": wn3()}}))
    assert assemble.run_inputs(tmp_path)["wn3"]["E1"]["lead_start_h"] == 30


def test_vote_gated_to_tested_kind_and_season():
    july = ev(start="2027-04-15T00:00:00Z", end="2027-04-15T12:00:00Z")
    b = bl.event_baseline(july, PATHS, None, wn3_entry=wn3())
    assert b["p_wn3_vote"] is None and any("season" in g for g in b["gaps"])
    hi = ev(op=">=", value=T32)
    hi["statistic"] = "max"
    b = bl.event_baseline(hi, PATHS, None, wn3_entry=wn3())
    assert b["p_wn3_vote"] is None


def test_native_step_from_stored_times():
    from bb.btgeneric import native_step
    six = {"inst": {"pf01": {"2025-01-09T00:00:00Z": 1, "2025-01-09T06:00:00Z": 1}}, "period_min_end": {}}
    three = {"inst": {"pf01": {"2024-02-20T00:00:00Z": 1, "2024-02-20T03:00:00Z": 1}}, "period_min_end": {}}
    assert native_step(six, "2025-01-08T12:00:00Z", 6) == 6
    assert native_step(three, "2024-02-19T12:00:00Z", 6) == 3
    assert native_step({"inst": {}, "period_min_end": {}}, "2024-02-19T12:00:00Z", 6) == 6
