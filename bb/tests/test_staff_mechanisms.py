"""Level 3.2 segment 1: config/mechanisms.yaml, config/staffing.yaml and `bb staff`."""

from __future__ import annotations

import copy
import json

import pytest

from bb import config, staff, units

MECH = config.load("mechanisms")
STAFF = config.load("staffing")
ROSTER = set(json.loads((config.ROOT / "ops/policy/seats.json").read_text())["seats"])
NIGHT_TYPES = {"clear_calm", "cold_front", "post_frontal_decoupling", "clouds_arriving",
               "cloudy_damp", "precip_into_dry_air", "mixed"}


def k_to_f(dk: float) -> float:
    return dk * 9.0 / 5.0


# ---- mechanisms.yaml ---------------------------------------------------------------------------

def test_section7_caps():
    m = MECH["mechanisms"]
    for code in ("CAD_COLD_BIAS", "RADIATIONAL_DECOUPLING"):
        assert m[code]["status"] == "literature"
        assert k_to_f(m[code]["cap_k"]) == pytest.approx(3.0, abs=1e-5)
    for code in ("CAD_EROSION_LATE", "WARM_NOSE_UNDERDONE", "EVAP_COOLING_ONSET",
                 "CLOUD_ARRIVAL_TIMING", "TRACK_CLUSTER_WEIGHT", "BANDING_SPREAD"):
        assert m[code]["status"] == "provisional" and m[code]["proven"] is False
        assert k_to_f(m[code]["cap_k"]) == pytest.approx(1.5, abs=1e-5)
    assert m["INIT_ERROR_PERSIST"]["status"] == "code_only"
    assert m["WN3_TIMING"]["hours_cap_s"] == 7200 and m["WN3_TIMING"]["active"] is False
    assert m["WN3_SURFACE_COLD"]["forms"] == []
    assert set(m["WN3_SURFACE_COLD"]["evidence_for"]) == {"CAD_COLD_BIAS", "EVAP_COOLING_ONSET"}


def test_rules():
    r = MECH["rules"]
    assert r["backstop_logodds"] == 0.4
    assert r["novel_cap_logodds"] == 0.2 and r["novel_prefix"] == "NEW_"
    assert r["reweight_lr_per_mechanism"] == 2.0 and r["reweight_lr_total"] == 3.0
    assert r["coherence_points"] == pytest.approx(0.03)
    assert r["s_other_share"] == pytest.approx(0.05)
    assert r["moves_per_memo"] == 3


def test_forms_and_names():
    forms = {"degF_shift", "hours_shift", "scenario_reweight", "spread_change"}
    for code, row in MECH["mechanisms"].items():
        assert code.isupper() and not code.startswith(MECH["rules"]["novel_prefix"])
        assert set(row["forms"]) <= forms, code
        assert row["status"] in {"literature", "provisional", "code_only", "hypothesis",
                                 "evidence_only"}
        assert set(row["night_types"]) <= NIGHT_TYPES, code


def test_memo_schema_forms_match():
    """The memo schema's move forms are the forms the registry uses."""
    schema = json.loads((config.ROOT / "schemas/memo.v1.json").read_text())
    enum = set(schema["$defs"]["move"]["properties"]["form"]["enum"])
    used = {f for row in MECH["mechanisms"].values() for f in row["forms"]}
    assert used == enum


def test_night_type_table_matches_rows():
    table = MECH["night_type_moves"]
    assert set(table) <= NIGHT_TYPES
    for nt, codes in table.items():
        for code in codes:
            assert nt in MECH["mechanisms"][code]["night_types"], (nt, code)
    for code, row in MECH["mechanisms"].items():
        if row.get("active", True):
            for nt in row["night_types"]:
                assert code in table[nt], (code, nt)


def test_kelvin_matches_units_module():
    assert MECH["mechanisms"]["CAD_COLD_BIAS"]["cap_k"] == pytest.approx(
        units.f_to_k(35.0) - units.f_to_k(32.0), abs=1e-6)


# ---- staffing.yaml -----------------------------------------------------------------------------

def test_staffing_seats_on_roster():
    for seat in STAFF["seats"]:
        assert seat in ROSTER
    names = [s for b in STAFF["lead_bands"] for k in ("before_freeze", "after_tenting",
                                                       "if_in_doubt") for s in b.get(k, [])]
    names += STAFF["night_desk"] + STAFF["flight_seats"]
    names += [s for t in STAFF["tiers"].values() for s in t.get("add", [])]
    assert set(names) <= set(STAFF["seats"])


def test_seat_models_match_manual():
    s = STAFF["seats"]
    assert (s["mesoscale-analyst"]["model"], s["mesoscale-analyst"]["effort"]) == ("opus", "high")
    assert (s["local-analyst"]["model"], s["local-analyst"]["effort"]) == ("opus", "medium")
    assert (s["ensemble-analyst"]["model"], s["observations-analyst"]["model"]) == ("sonnet", "sonnet")
    assert (s["wildcard"]["model"], s["wildcard"]["effort"]) == ("sonnet", "high")
    assert (s["standards-editor"]["model"], s["scout"]["effort"]) == ("sonnet", "low")
    assert STAFF["red_team_fable"]["model"] == "claude-fable-5-2"


def test_bands_cover_every_lead():
    for h in (-5, 0, 47.99, 48, 71.9, 72, 167, 168, 900):
        staff.band_for(h, STAFF)


# ---- bb staff ----------------------------------------------------------------------------------

def q(tier="standard", lead_h=100.0, playbook="winter_storm", n_events=1):
    from datetime import datetime, timedelta, timezone
    asked = datetime(2027, 1, 10, 12, tzinfo=timezone.utc)
    start = asked + timedelta(hours=lead_h)
    iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
    ev = {"id": "E1", "window": {"start_utc": iso(start), "end_utc": iso(start + timedelta(hours=24)),
                                 "tz": "America/New_York"}}
    evs = [dict(ev, id=f"E{i + 1}") for i in range(n_events)]
    return {"case": "t1", "asked_utc": iso(asked), "tier": tier, "playbook": playbook,
            "events": evs}


@pytest.fixture
def all_built(tmp_path):
    for seat in STAFF["seats"]:
        (tmp_path / f"{seat}.md").write_text("x")
    return tmp_path


def seats_of(rec):
    return {r["seat"]: r["model"] for r in rec["seats"]}


def test_lead_bands_before_freeze(all_built):
    run = lambda h: seats_of(staff.staff(q("standard", h), agents_dir=all_built))
    assert set(run(200)) == {"ensemble-analyst", "red-team"}
    assert set(run(100)) == {"ensemble-analyst", "local-analyst", "red-team"}
    assert set(run(60)) == {"mesoscale-analyst", "ensemble-analyst", "local-analyst", "red-team"}
    # under 2 days, no baseline yet: Ensemble joins (in doubt)
    assert set(run(10)) == {"mesoscale-analyst", "observations-analyst", "local-analyst",
                            "ensemble-analyst", "red-team"}


def test_under_2d_doubt_band(all_built):
    out = lambda p: seats_of(staff.staff(q("standard", 10), p_base=p, agents_dir=all_built))
    assert "ensemble-analyst" not in out([0.05])
    assert "ensemble-analyst" not in out([0.95, 0.9])
    assert "ensemble-analyst" in out([0.95, 0.5])
    assert "ensemble-analyst" in out([0.15])


def test_quick_has_no_seats(all_built):
    assert staff.staff(q("quick", 10), agents_dir=all_built)["seats"] == []


def test_standard_red_team_on_opus(all_built):
    m = seats_of(staff.staff(q("standard", 30), agents_dir=all_built))
    assert m["red-team"] == "opus" and m["ensemble-analyst"] == "sonnet"
    assert "wildcard" not in m and "standards-editor" not in m


def test_standard_at_most_four_analysts(all_built):
    rec = staff.staff(q("standard", 10), agents_dir=all_built)
    analysts = [s for s in rec["seats"] if s["seat"].endswith("-analyst")]
    assert len(analysts) <= 4


def test_full_tier_fable_and_extras(all_built):
    m = seats_of(staff.staff(q("full", 100), agents_dir=all_built))
    assert m["red-team"] == "claude-fable-5-2"
    assert {"wildcard", "standards-editor"} <= set(m)
    assert m["scout"] == "sonnet"                 # shipped in level 4.4b
    assert m["ensemble-analyst"] == "sonnet"      # 100 h: no escalation


def test_fable_fallback(all_built):
    m = seats_of(staff.staff(q("full", 100), fable_ok=False, agents_dir=all_built))
    assert m["red-team"] == "opus"


def test_escalation_inside_72h_only(all_built):
    assert seats_of(staff.staff(q("full", 71), agents_dir=all_built))["ensemble-analyst"] == "opus"
    assert seats_of(staff.staff(q("full", 72), agents_dir=all_built))["ensemble-analyst"] == "sonnet"
    assert seats_of(staff.staff(q("standard", 30), agents_dir=all_built))["ensemble-analyst"] == "sonnet"
    # nothing else escalates
    m = seats_of(staff.staff(q("full", 30), agents_dir=all_built))
    assert m["observations-analyst"] == "sonnet" and m["wildcard"] == "sonnet"


def test_night_desk(all_built):
    rec = staff.staff(None, night_desk=True, agents_dir=all_built)
    assert seats_of(rec) == {"local-analyst": "opus", "red-team": "opus",
                             "observations-analyst": "sonnet", "wildcard": "sonnet"}


def test_after_tenting_seats_wait(all_built):
    rec = staff.staff(q("standard", 200), agents_dir=all_built)
    assert "pattern-analyst" not in seats_of(rec)
    rec = staff.staff(q("standard", 100, playbook="flight"), agents_dir=all_built)
    assert "aviation-analyst" not in seats_of(rec)


def test_after_tenting_stage(all_built):
    cfg = copy.deepcopy(STAFF)
    cfg["stage"] = "after_tenting"
    m = seats_of(staff.staff(q("standard", 200), cfg, agents_dir=all_built))
    assert {"climatologist", "pattern-analyst"} <= set(m)
    m = seats_of(staff.staff(q("full", 100, playbook="flight"), cfg, agents_dir=all_built))
    assert "aviation-analyst" in m


def test_unbuilt_seats_reported(tmp_path):
    (tmp_path / "local-analyst.md").write_text("x")
    rec = staff.staff(q("full", 100), agents_dir=tmp_path)
    assert seats_of(rec) == {"local-analyst": "opus"}
    assert {"ensemble-analyst", "red-team", "wildcard", "standards-editor"} <= set(rec["not_built"])
    assert "scout" in rec["not_built"]                # shipped (4.4b), but no agent file in this tree


def test_real_repo_staffs_only_built_seats():
    """Staffing uses only seats whose agent file exists in the repo; the rest are reported as not built."""
    from pathlib import Path
    agents = Path(config.ROOT) / ".claude" / "agents"
    rec = staff.staff(q("standard", 100))
    for row in rec["seats"]:
        assert (agents / f"{row['seat']}.md").exists()
    for name in rec["not_built"]:
        assert not (agents / f"{name}.md").exists()
    assert "ensemble-analyst" in seats_of(rec)


def test_cli_writes_run_record(tmp_path, monkeypatch, capsys):
    from bb import case as bbcase
    monkeypatch.setattr(bbcase, "cases_root", lambda root=None: tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    d = tmp_path / "t1"
    d.mkdir()
    (d / "question.json").write_text(json.dumps(q("standard", 100)))
    assert staff.main(["--case", "t1", "--run", "r20270110T120000Z"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["lead_band"] == "3_to_7d"
    assert (tmp_path / out["path"]).is_file()


def test_cli_refuses_without_case(capsys):
    assert staff.main([]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_long_window_staffs_the_later_bands_too(all_built):
    """JC-89: 'snow in December?' asked today starts now but runs three weeks; the Ensemble seat
    joins even though the event is not in doubt."""
    from datetime import datetime, timedelta, timezone
    rec = q("standard", 1)
    end = datetime(2027, 1, 10, 13, tzinfo=timezone.utc) + timedelta(days=21)
    rec["events"][0]["window"]["end_utc"] = end.strftime("%Y-%m-%dT%H:%M:%SZ")
    seats = staff.staff(rec, p_base=[0.03], agents_dir=all_built)["seats"]
    assert "ensemble-analyst" in {s["seat"] for s in seats}
    assert any(s["why"].startswith("window reaches") for s in seats)
