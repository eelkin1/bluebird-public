"""Step 4 W1 segment 6: two real Durham afternoons replayed from recorded data (reports/stormreplay.md).

Picked by rule from summer 2025: the likeliest afternoon that stormed (10 July) and the likeliest that didn't (14 June).
NBM chances and HRRR profiles were read from the AWS archives, present weather from NOAA's station file.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bb import assemble, baseline, config, outcomes, pushwords, sounding, storm

FX = Path(__file__).parent / "fixtures" / "storm"
NBM = json.loads((FX / "replay_nbm.json").read_text())
SND = json.loads((FX / "replay_soundings.json").read_text())
WX = (FX / "replay_wx.csv").read_bytes()


def event(day):
    d = datetime.fromisoformat(day)
    return {"id": "E1", "place": {"kind": "station", "station": "KRDU", "name": "Durham", "lat": 35.8776, "lon": -78.7875},
            "variable": "thunderstorm", "statistic": "any", "threshold": {"op": ">=", "value": 1, "units": "1"},
            "window": {"start_utc": f"{day}T18:00:00Z", "end_utc": f"{d.year}-{d.month:02d}-{d.day + 1:02d}T00:00:00Z",
                       "tz": "America/New_York"}}


def morning(day):
    return next(x["r"] for x in NBM if x["day"] == day and x["days_before"] == 0)


def move(code, target):
    return assemble.check_move({"seat": "mesoscale-analyst", "event": "E1", "mechanism_code": code, "form": "scenario_reweight",
                                "target": target, "magnitude": 2.0, "accepted": True, "reason": "ok", "check": "sounding"})


@pytest.mark.parametrize("day,p,hit", [("2025-07-10", 0.87, True), ("2025-06-14", 0.76, False)])
def test_question_to_outcome(day, p, hit):
    ev = event(day)
    b = baseline.event_baseline(ev, [], morning(day))
    assert b["p_base"] == pytest.approx(p, abs=0.01) and b["label"] == "calibrated"
    o = outcomes.decide(ev, "thunder", datetime(2025, 8, 1, tzinfo=timezone.utc), lambda u, r=None: WX)
    assert o["status"] == "verified" and o["hit"] is hit
    assert pushwords.phrase(ev) == "a thunderstorm"


def test_the_likeliest_three_hours_held_the_first_thunder():
    blocks = morning("2025-07-10")["blocks"]
    best = max(blocks, key=lambda b: b["p"])
    assert best["start_utc"] == "2025-07-10T21:00:00Z"            # 5 to 8 pm; first thunder was at 6:01 pm
    first = next(r for r in outcomes.parse_wx(WX.decode()) if r["ts"])
    assert first["t"] == datetime(2025, 7, 10, 22, 1, tzinfo=timezone.utc)


def test_on_the_bust_no_cap_was_there_to_argue_and_the_limit_holds():
    cfg = config.load("sounding")["storm"]
    late = [storm.ingredients(s["levels"], cfg) for s in SND if s["valid_utc"][:13] in ("2025-06-14T18", "2025-06-14T21")]
    assert len(late) == 2 and all(d["mlcin"] > -10 and d["mlcape"] > 1000 for d in late)
    team = assemble.assemble_event(event("2025-06-14"), [], morning("2025-06-14"),
                                   [move("CAP_HOLDS", "S-under"), move("BOUNDARY_TRIGGER", "S-under")])
    assert 0.67 < team["p_team"] < 0.70                           # from 76%, the most the team can take off


def test_the_table_reads_as_printed():
    info = {"soundings": [{"valid_utc": s["valid_utc"], "storm": storm.ingredients(s["levels"], config.load("sounding")["storm"])}
                          for s in SND if s["valid_utc"].startswith("2025-07-10")]}
    text = "\n".join(sounding.storm_lines(info))
    assert "fuel" in text and "mph" in text and text.count("07-10") == 3
