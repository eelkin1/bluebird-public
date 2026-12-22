"""Level 3.2 segment 5: bb assemble part 2. The level's done-when lives here: the caps hold, and a
novel move above 0.2 log-odds is refused (the untraced-number check is bb lint, segment 6)."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone

import pytest

from bb import assemble, config, events, units

UTC = timezone.utc
INIT = datetime(2027, 1, 14, 0, tzinfo=UTC)
T32 = units.f_to_k(32.0)
MCFG = config.load("mechanisms")


def ev(id_="E1", variable="air_temperature", statistic="min", op="<=", value=T32, units_="K"):
    return {"id": id_, "variable": variable, "statistic": statistic,
            "threshold": {"op": op, "value": value, "units": units_},
            "window": {"start_utc": "2027-01-15T00:00:00Z", "end_utc": "2027-01-15T12:00:00Z",
                       "tz": "America/New_York"},
            "place": {"kind": "station", "name": "Durham", "station": "KRDU"},
            "verifying_source": "KRDU ASOS", "wording": "t"}


def move(code, form, mag, event="E1", **kw):
    return {"seat": "local-analyst", "event": event, "mechanism_code": code, "form": form,
            "target": kw.pop("target", "t"), "magnitude": mag, "accepted": True,
            "reason": "accepted", **kw}


def ens_rec(src, vals: list[float]):
    return {"source": src, "init_utc": "2027-01-14T00:00:00Z", "native_step_h": 3,
            "inst": {f"m{i}": {"2027-01-15T06:00:00Z": v} for i, v in enumerate(vals)}}


def spread_members(n=20, centre=T32, width=3.0):
    return [centre - width + 2 * width * i / (n - 1) for i in range(n)]


NBM = {"product": "NBM MinT", "start_utc": "2027-01-15T00:00:00Z", "end_utc": "2027-01-15T12:00:00Z",
       "pcts": {5: T32 - 3, 10: T32 - 2.3, 25: T32 - 1.2, 50: T32, 75: T32 + 1.2, 90: T32 + 2.3, 95: T32 + 3}}


def inputs(vals=None):
    vals = vals or spread_members()
    return {"members": [ens_rec(s, vals) for s in ("gefs", "ecmwf", "geps")], "nbm": {"E1": NBM}}


def run(moves, scen=None, q_events=None, inp=None):
    q = {"case": "c", "events": q_events or [ev()]}
    return assemble.assemble(q, inp or inputs(), {"moves": moves}, scen)["events"][0]


# ---- the backstop (1.2 on these uncalibrated baselines since level BQ, JC-117) ------------------
CAP = float(__import__("bb.config", fromlist=["load"]).load("mechanisms")["rules"]["backstop_logodds_uncalibrated"])


def test_calibrated_baseline_keeps_the_narrow_limit(monkeypatch):
    monkeypatch.setattr(assemble.bl, "LABEL", "calibrated")
    r = run([move("CAD_COLD_BIAS", "degF_shift", -3.0), move("CAD_EROSION_LATE", "degF_shift", -1.5),
             move("EVAP_COOLING_ONSET", "degF_shift", -1.5)])
    assert abs(assemble.logit(r["p_team"]) - assemble.logit(r["p_base"])) == pytest.approx(0.4)


def test_backstop_holds_and_scales_proportionally():
    r = run([move("CAD_COLD_BIAS", "degF_shift", -3.0),
             move("CAD_EROSION_LATE", "degF_shift", -1.5),
             move("EVAP_COOLING_ONSET", "degF_shift", -1.5)])
    assert r["backstop_hit"] and r["backstop_scale"] < 1
    assert abs(assemble.logit(r["p_team"]) - assemble.logit(r["p_base"])) == pytest.approx(CAP)
    applied = [m for m in r["moves"] if m["status"] == "applied"]
    ratios = {m["logodds_scaled"] / m["logodds_alone"] for m in applied}
    assert max(ratios) - min(ratios) < 1e-9            # every move scaled by the same factor


def test_full_and_flat_limit_numbers_kept_for_the_ledger():
    r = run([move("CAD_COLD_BIAS", "degF_shift", -3.0), move("CAD_EROSION_LATE", "degF_shift", -1.5),
             move("EVAP_COOLING_ONSET", "degF_shift", -1.5)])
    lo = assemble.logit
    full = lo(r["p_before_backstop"]) - lo(r["p_base"])
    assert abs(full) > CAP
    assert r["flat_limit_logodds"] == pytest.approx(float(MCFG["rules"]["backstop_logodds"]))
    assert lo(r["p_team_flat_limit"]) - lo(r["p_base"]) == pytest.approx(math.copysign(r["flat_limit_logodds"], full))
    quiet = run([])
    assert quiet["p_team_flat_limit"] == quiet["p_before_backstop"] == quiet["p_base"]


def test_backstop_both_directions():
    r = run([move("CAD_COLD_BIAS", "degF_shift", 3.0), move("CAD_EROSION_LATE", "degF_shift", 1.5)])
    assert assemble.logit(r["p_team"]) - assemble.logit(r["p_base"]) == pytest.approx(-CAP)


def test_small_move_inside_backstop_untouched():
    r = run([move("CAD_EROSION_LATE", "degF_shift", -0.2)])
    assert not r["backstop_hit"] and r["p_team"] == pytest.approx(r["p_before_backstop"])


def test_agreement_never_raises_a_cap():
    one = run([move("CAD_COLD_BIAS", "degF_shift", -5.0)])
    many = run([move("CAD_COLD_BIAS", "degF_shift", -5.0, seat=s)
                for s in ("local-analyst", "red-team", "ensemble-analyst")])
    assert abs(assemble.logit(many["p_team"]) - assemble.logit(many["p_base"])) <= CAP + 1e-9
    assert one["moves"][0]["capped"]


# ---- novel moves -------------------------------------------------------------------------------

def test_novel_above_02_cut_back_to_02():
    """"""
    r = run([move("NEW_ONSHORE_COASTAL_WARMING", "degF_shift", 1.5, check="bb obs NDBC 44013")])
    (m,) = r["moves"]
    assert abs(m["logodds_before_cut"]) > 0.2
    assert m["status"] == "novel" and m["capped"] and 0 < m["novel_scale"] < 1
    assert abs(m["logodds_alone"]) == pytest.approx(0.2, abs=1e-3)
    assert abs(assemble.logit(r["p_team"]) - assemble.logit(r["p_base"])) == pytest.approx(0.2, abs=1e-3)
    assert r["p_team_without_novel"] == pytest.approx(r["p_base"])


def test_novel_cut_still_counts_toward_backstop():
    r = run([move("CAD_COLD_BIAS", "degF_shift", -3.0),
             move("NEW_X", "degF_shift", -1.5, check="bb sounding")])
    assert abs(assemble.logit(r["p_team"]) - assemble.logit(r["p_base"])) == pytest.approx(CAP)



def test_degF_move_refused_on_snow_and_gust_events():
    snow = ev(variable="snow_depth_new", statistic="total", op=">=", value=0.1524, units_="m")
    inp = {"nbm": {"E1": dict(NBM, pcts={10: 0.0, 50: 0.05, 90: 0.20})}}
    r = run([move("CAD_COLD_BIAS", "degF_shift", 3.0)], q_events=[snow], inp=inp)
    assert r["moves"][0]["status"] == "refused" and "temperature" in r["moves"][0]["why"]
    assert r["p_team"] == pytest.approx(r["p_base"])
    gust = ev(variable="wind_gust", statistic="max", op=">=", value=15.6, units_="m s-1")
    inp = {"nbm": {"E1": dict(NBM, pcts={10: 8.0, 50: 12.0, 90: 18.0})}}
    r = run([move("CAD_COLD_BIAS", "degF_shift", -3.0)], q_events=[gust], inp=inp)
    assert r["moves"][0]["status"] == "refused"


def test_spread_member_change_clipped_to_cap():
    wide = [T32 - 6 + 12 * i / 19 for i in range(20)]           # members ±6 K around 32 °F
    paths = []
    for rec in inputs(wide)["members"]:
        paths += events.from_ens(rec)
    e = events.parse(ev())
    m = assemble.check_move(move("BANDING_SPREAD", "spread_change", 1.5))
    before = assemble.member_values(paths, e, [])
    after = assemble.member_values(paths, e, [m])
    worst = max(abs(after[k] - before[k]) for k in before)
    assert worst == pytest.approx(1.5 * 5 / 9, abs=1e-5)        # not 3 K (cap_k is 0.833333)


def test_same_mechanism_moves_dont_stack_past_cap():
    ms = [assemble.check_move(move("CAD_COLD_BIAS", "degF_shift", -3.0, seat=s))
          for s in ("local-analyst", "red-team")]
    assemble.cap_sums(ms)
    assert sum(m["delta_k"] for m in ms) == pytest.approx(-3.0 * 5 / 9)
    other = [assemble.check_move(move("CAD_COLD_BIAS", "degF_shift", -1.0)),
             assemble.check_move(move("CAD_EROSION_LATE", "degF_shift", -1.0))]
    assemble.cap_sums(other)                                     # different mechanisms: untouched
    assert [m["delta_k"] for m in other] == pytest.approx([-5 / 9, -5 / 9])


def test_novel_within_02_enters_and_counts_toward_backstop():
    r = run([move("NEW_ONSHORE_COASTAL_WARMING", "degF_shift", 0.15, check="bb obs NDBC 44013")])
    (m,) = r["moves"]
    assert m["status"] == "novel" and abs(m["logodds_alone"]) <= 0.2
    assert r["p_team"] != pytest.approx(r["p_base"])
    assert r["p_team_without_novel"] == pytest.approx(r["p_base"])


def test_novel_needs_check_and_written_acceptance_if_rebutted():
    r = run([move("NEW_X", "degF_shift", 0.1)])
    assert r["moves"][0]["status"] == "refused" and "check" in r["moves"][0]["why"]
    r = run([move("NEW_X", "degF_shift", 0.1, check="bb sounding", rebutted=True, reason="")])
    assert r["moves"][0]["status"] == "refused" and "rebutted" in r["moves"][0]["why"]
    r = run([move("NEW_X", "degF_shift", 0.1, check="bb sounding", rebutted=True,
                  reason="cloud tops checked")])
    assert r["moves"][0]["status"] == "novel"


def test_team_without_novel_logged_beside_team():
    r = run([move("CAD_EROSION_LATE", "degF_shift", -0.3),
             move("NEW_X", "degF_shift", -0.1, check="bb sounding")])
    assert r["p_team"] > r["p_team_without_novel"] > r["p_base"]


# ---- spread ------------------------------------------------------------------------------------

def test_spread_widens_tails_and_is_bounded():
    q_ev = ev(value=T32 - 2.0)                         # an event in the cold tail
    r = run([move("BANDING_SPREAD", "spread_change", 1.4)], q_events=[q_ev])
    assert r["p_before_backstop"] > r["p_base"]
    m = assemble.check_move(move("BANDING_SPREAD", "spread_change", 4.0))
    assert m["capped"] and m["factor"] == pytest.approx(1.5)
    m = assemble.check_move(move("BANDING_SPREAD", "spread_change", 0.1))
    assert m["factor"] == pytest.approx(0.6667)
    with pytest.raises(assemble.MoveError):
        assemble.check_move(move("BANDING_SPREAD", "spread_change", 0.0))


def test_spread_on_snow_moves_nbm_and_never_goes_negative():
    snow = ev(variable="snow_depth_new", statistic="total", op=">=", value=0.1524, units_="m")
    inp = {"nbm": {"E1": dict(NBM, product="NBM snow", pcts={10: 0.0, 25: 0.01, 50: 0.05,
                                                             75: 0.10, 90: 0.16})}}
    r = run([move("BANDING_SPREAD", "spread_change", 1.5)], q_events=[snow], inp=inp)
    assert r["p_before_backstop"] > r["p_base"]
    vals = assemble.member_values([], events.parse(snow), [{"factor": 1.5}])
    assert vals == {}


# ---- scenario reweighting ----------------------------------------------------------------------

def scen():
    cold = [f"{s}:m{i}" for s in ("gefs", "ecmwf", "geps") for i in range(10)]
    warm = [f"{s}:m{i}" for s in ("gefs", "ecmwf", "geps") for i in range(10, 20)]
    return {"E1": [{"id": "S1", "members": cold}, {"id": "S2", "members": warm}]}


def test_reweight_toward_cold_cluster_raises_cold_odds():
    r = run([move("TRACK_CLUSTER_WEIGHT", "scenario_reweight", 1.5, target="S1")], scen())
    assert r["p_before_backstop"] > r["p_base"]
    s1 = next(x for x in r["scenarios"] if x["id"] == "S1")
    assert s1["moved"] > s1["share"]


def test_reweight_caps_per_mechanism_and_total():
    ms = [assemble.check_move(move("TRACK_CLUSTER_WEIGHT", "scenario_reweight", 1.9, target="S1"), MCFG),
          assemble.check_move(move("TRACK_CLUSTER_WEIGHT", "scenario_reweight", 1.9, target="S1"), MCFG)]
    assemble.cap_ratios(ms, MCFG)
    assert math.prod(m["ratio"] for m in ms) == pytest.approx(2.0)
    big = [dict(assemble.check_move(move("TRACK_CLUSTER_WEIGHT", "scenario_reweight", 2.0, target="S1"), MCFG)),
           dict(assemble.check_move(move("NEW_A", "scenario_reweight", 2.0, target="S1", check="x"), MCFG))]
    assemble.cap_ratios(big, MCFG)
    assert math.prod(m["ratio"] for m in big) == pytest.approx(3.0)
    m = assemble.check_move(move("TRACK_CLUSTER_WEIGHT", "scenario_reweight", 9.0), MCFG)
    assert m["ratio"] == 2.0 and m["capped"]


def test_reweight_without_scenarios_refused():
    r = run([move("TRACK_CLUSTER_WEIGHT", "scenario_reweight", 1.5, target="S1")])
    assert r["moves"][0]["status"] == "refused" and r["p_team"] == pytest.approx(r["p_base"])


# ---- coherence ---------------------------------------------------------------------------------

def test_coherence_rescales_scenarios_to_team_number():
    r = run([move("CAD_COLD_BIAS", "degF_shift", -3.0)], scen())
    c = r["coherence"]
    assert c["s_other"] == 0.05
    if c["rescaled"]:
        assert abs(c["sum_after"] - r["p_team"]) <= 0.03
    assert sum(c["shares"].values()) == pytest.approx(0.95)


def test_coherence_left_alone_when_within_3_points():
    r = run([], scen())
    assert r["coherence"]["rescaled"] is False


def test_coherence_function_directly():
    rows = [{"id": "S1", "moved": 0.5, "p_e": 0.9}, {"id": "S2", "moved": 0.5, "p_e": 0.1}]
    c = assemble.coherence(rows, 0.7, MCFG)
    assert c["rescaled"] and abs(c["sum_after"] - 0.7) <= 0.03
    assert c["shares"]["S1"] > c["shares"]["S2"]


# ---- refusals and the command ------------------------------------------------------------------

def test_move_on_unframed_event_refused():
    with pytest.raises(assemble.MoveError):
        run([move("CAD_COLD_BIAS", "degF_shift", -1.0, event="E2")])


def test_cli_writes_once(tmp_path, monkeypatch, capsys):
    from bb import case as bbcase
    monkeypatch.setattr(bbcase, "cases_root", lambda root=None: tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    run_id = "r20270114T120000Z"
    rdir = tmp_path / "c1" / "runs" / run_id
    rdir.mkdir(parents=True)
    (tmp_path / "c1" / "question.json").write_text(json.dumps({"case": "c1", "events": [ev()]}))
    (rdir / "baseline_inputs.json").write_text(json.dumps(inputs()))
    (rdir / "accept.json").write_text(json.dumps({"moves": [move("CAD_COLD_BIAS", "degF_shift", -1.0)]}))
    assert assemble.main(["--case", "c1", "--run", run_id]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["events"][0]["p_team"] > out["events"][0]["p_base"]
    assert out["label"] == "uncalibrated" and out["desk_version"] == 3
    assert assemble.main(["--case", "c1", "--run", run_id]) == 1
    assert "already" in json.loads(capsys.readouterr().out)["error"]
