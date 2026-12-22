"""config/wn3.yaml matches the pre-registered WN3 entry test and the free-only rule."""
from pathlib import Path

from bb import config

ROOT = Path(__file__).resolve().parents[2]


def test_free_summary_layer_only():
    c = config.load("wn3")
    assert c["summary"]["requester_pays"] is False
    assert c["summary"]["bucket"] == "weathernext3_statistics_spatial"
    assert c["version"] == "weathernext_3_0_0"
    assert c["summary"]["prefix"].startswith(c["version"])


def test_kville_inputs_match_prereg():
    k = config.load("wn3")["kville"]
    shipped = config.load("backtest")["fit"]["shipped"]
    assert k["weight"] == (1 if shipped in ("C", "S") else 0)   # on only once WN3 entered and a WN3 model ships
    assert k["run_hour_utc"] == 12 and k["fallback_run_hours_utc"] == [6]
    assert k["point"] == "krdu"
    assert k["sigma_floor_k"] == 0.5
    pre = (ROOT / "ops/prereg/wn3-entry.md").read_text()
    for needle in ("**12Z** run", "floored at 0.5 K", "2 x 1.2816", "x_wn3 = L(max_h P_h)"):
        assert needle in pre


def test_points_and_cycles_are_sane():
    c = config.load("wn3")
    places = config.load("places")["places"]
    assert all(p in places for p in c["points"])
    assert c["cycles"]["main_hours_utc"] == [0, 6, 12, 18]
    assert c["cycles"]["late_after_s"] == 90 * 60


def test_member_layer_stays_off_in_policy():
    import json
    seats = json.loads((ROOT / "ops/policy/seats.json").read_text())
    assert seats["wn3_member_layer"] is False
