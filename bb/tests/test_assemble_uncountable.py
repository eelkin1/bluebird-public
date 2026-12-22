"""A case whose event code can't count (precip type) still assembles (level BQ seg 8 find, JC-121).

Before this fix `bb assemble` raised on any uncounted event, so a case like "could it start as snow?"
(E1 in words, E2 numbered) failed at the assemble step instead of giving E2 its number."""

from bb import assemble

PTYPE = {"id": "E1", "place": {"kind": "station", "station": "KBOS", "name": "KBOS", "lat": 42.36, "lon": -71.01},
         "variable": "precip_type", "statistic": "any", "threshold": {"op": ">=", "units": "1", "value": 1},
         "window": {"start_utc": "2026-12-14T17:00:00Z", "end_utc": "2026-12-15T17:00:00Z", "tz": "America/New_York"}}


def test_uncountable_event_gets_no_number_and_does_not_raise():
    mv = assemble.check_move({"event": "E1", "mechanism_code": "BANDING_SPREAD", "form": "spread_change",
                              "magnitude": 1.2, "accepted": True, "seat": "local-analyst"})
    row = assemble.assemble_event(PTYPE, [], None, [mv])
    assert row["p_team"] is None and row["p_base"] is None
    assert "no baseline for this event" in row["gaps"][0]
    assert row["moves"][0]["status"] == "refused"


def test_whole_case_assembles_around_it():
    q = {"case": "x", "events": [PTYPE]}
    rec = assemble.assemble(q, {"members": []}, {"moves": []})
    assert rec["events"][0]["p_team"] is None
