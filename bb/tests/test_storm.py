"""Step 4 W1: storm ingredients, checked against the HRRR's own values for seven real profiles at KRDU
(fixtures/storm/hrrr_krdu.json, wrfprs files on AWS: levels, plus the model's CAPE, cap and 0-6 km shear)."""

import json
from pathlib import Path

import pytest

from bb import config, sounding, storm

CASES = json.loads((Path(__file__).parent / "fixtures" / "storm" / "hrrr_krdu.json").read_text())
CFG = config.load("sounding")["storm"]


@pytest.mark.parametrize("c", CASES, ids=[c["valid_utc"] for c in CASES])
def test_close_to_the_models_own_values(c):
    d = storm.ingredients(c["levels"], CFG)
    m = c["model"]
    assert d["mlcape"] == pytest.approx(m["mlcape_90"], abs=max(60, 0.16 * m["mlcape_90"]))
    assert d["mlcin"] == pytest.approx(m["mlcin_90"], abs=10)
    assert d["shear_0_6km_ms"] == pytest.approx(m["shear_0_6km_ms"], abs=5)


def test_a_cap_stops_the_parcel():
    c = next(c for c in CASES if c["model"]["mlcape_90"] > 2000)
    capped = [l | ({"t": l["t"] + 5, } if 80000 <= l["p"] <= 86000 else {}) for l in c["levels"]]
    assert storm.ingredients(capped, CFG)["mlcin"] < storm.ingredients(c["levels"], CFG)["mlcin"] - 30


def test_cool_season_check_needs_some_fuel_and_strong_shear():
    winter = next(c for c in CASES if c["valid_utc"].startswith("2025-01"))
    assert storm.ingredients(winter["levels"], CFG)["high_shear_low_cape"] is False      # no fuel at all
    summer = next(c for c in CASES if c["valid_utc"].startswith("2026-07-10"))
    windy = [l | {"u": l["u"] + min(l["z"], 6000) / 6000 * 25} for l in summer["levels"]]
    d = storm.ingredients(windy, CFG)
    assert d["high_shear_low_cape"] and d["sherbs3"] > 0


def test_short_profile_has_no_answer():
    assert storm.ingredients(CASES[0]["levels"][:8], CFG) is None


def test_printed_only_when_there_is_something_to_say():
    def info(c):
        return {"soundings": [{"valid_utc": c["valid_utc"], "storm": storm.ingredients(c["levels"], CFG)}]}
    winter = next(c for c in CASES if c["valid_utc"].startswith("2025-01"))
    assert sounding.storm_lines(info(winter)) == []
    assert any("mph" in x for x in sounding.storm_lines(info(CASES[-1])))


def test_fuel_above_a_cool_surface_is_seen_and_named():
    """Review W1: over trapped cold air the ground and the mixed layer both read zero."""
    c = max(CASES, key=lambda c: c["model"]["mlcape_90"])
    cool = [l | ({"t": l["t"] - 14 * (1 - l["z"] / 1200), "td": min(l["td"], l["t"] - 14 * (1 - l["z"] / 1200))} if l["z"] < 1200 else {})
            for l in c["levels"]]
    d = storm.ingredients(cool, CFG)
    assert d["mu_from_m"] > 0 and d["mucape"] > max(d["mlcape"], d["sbcape"]) + 100
    text = "\n".join(sounding.storm_lines({"soundings": [{"valid_utc": c["valid_utc"], "storm": d}]}))
    assert "raised fuel" in text and "from" in text
    plain = storm.ingredients(c["levels"], CFG)
    assert plain["mucape"] >= plain["mlcape"]


def test_raised_fuel_column_is_absent_when_the_ground_says_it_all():
    d = storm.ingredients(CASES[-1]["levels"], CFG) | {"mu_from_m": 0.0}
    assert "raised" not in "\n".join(sounding.storm_lines({"soundings": [{"valid_utc": CASES[-1]["valid_utc"], "storm": d}]}))
