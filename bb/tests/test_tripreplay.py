"""bb.tripreplay part 1: truth per place and day from ACIS, IEM ASOS and IEM storm reports (2.6)."""

import json
from datetime import date

import pytest

from bb import tripreplay as tr

ACIS = json.dumps({"meta": {}, "data": [["2025-01-21", "19", "0.08", "1.5"], ["2025-01-22", "19", "T", "T"],
                                        ["2025-01-23", "M", "2.10", "M"]]})
ASOS = ("station,valid,gust,wxcodes\n"
        "RDU,2025-01-21 03:00,,-SN\n"
        "RDU,2025-01-21 04:00,41,FZRA BR\n"
        "RDU,2025-01-21 23:55,20,\n"
        "RDU,2025-01-22 00:05,,\n")
LSR = json.dumps({"features": [
    {"properties": {"typetext": "TSTM WND DMG", "valid": "2025-01-22T03:30:00Z"}, "geometry": {"coordinates": [-78.80, 35.90]}},
    {"properties": {"typetext": "SNOW", "valid": "2025-01-21T15:00:00Z"}, "geometry": {"coordinates": [-78.80, 35.90]}},
    {"properties": {"typetext": "HAIL", "valid": "2025-01-23T18:00:00Z"}, "geometry": {"coordinates": [-80.5, 35.2]}}]})


def test_acis_units_trace_and_missing():
    a = tr.parse_acis(ACIS)
    assert a["2025-01-21"] == {"min_k": round((19 - 32) * 5 / 9 + 273.15, 3), "precip_m": round(0.08 * 0.0254, 5),
                               "snow_m": round(1.5 * 0.0254, 4)}
    assert a["2025-01-22"]["snow_m"] == 0.0 and a["2025-01-22"]["precip_m"] == 0.0
    assert a["2025-01-23"]["min_k"] is None and a["2025-01-23"]["snow_m"] is None


def test_asos_gust_in_ms_and_freezing_rain():
    o = tr.parse_asos(ASOS)
    assert o["2025-01-21"]["gust_ms"] == round(41 * 0.514444, 2) and o["2025-01-21"]["fzra"]
    assert o["2025-01-22"] == {"gust_ms": None, "fzra": False, "obs": 1, "hi_max_k": None}


def test_storm_reports_by_type_distance_and_local_day():
    assert tr.parse_lsr(LSR, 35.8776, -78.7875, 40000, ["TSTM WND DMG", "HAIL"]) == {"2025-01-21"}


def test_truth_rows_and_events():
    def getter(url):
        if "rcc-acis" in url:
            return ACIS.encode()
        return (ASOS if "asos.py" in url else LSR).encode()

    import bb.tripreplay as m
    orig = m.winter_dates
    m.winter_dates = lambda w: (date(2025, 1, 21), date(2025, 1, 23))
    try:
        rows = tr.truth_rows("krdu", "2024-25", getter)
    finally:
        m.winter_dates = orig
    assert [r["date"] for r in rows] == ["2025-01-21", "2025-01-22", "2025-01-23"]
    e = [tr.events(r, "krdu") for r in rows]  # 41 kt = 47 mph: over 45
    assert e[0] == {"snow": True, "snow_major": False, "ice": True, "wind": True, "cold": False, "rain": False, "severe": True}
    assert e[2]["snow"] is None and e[2]["rain"] is True and e[2]["cold"] is None and e[2]["wind"] is None


def test_snow_is_one_inch_and_a_major_storm_four_inches_everywhere():
    row = {"snow_m": 0.0762, "precip_m": 0.0, "min_k": 270.0, "gust_ms": 10.0, "fzra": False, "severe": False}
    for place in ("krdu", "kbos"):
        e = tr.events(row, place)
        assert e["snow"] is True and e["snow_major"] is False
    assert tr.events(dict(row, snow_m=0.1016), "kbos")["snow_major"] is True


def test_committed_truth_files_read_back():
    rows = tr.read_truth("krdu", "2025-26")
    assert len(rows) == 121 and rows[0]["date"] == "2025-12-01"


SPC = json.dumps({"outlooks": [
    {"day": 1, "utc_issue": "2025-03-05T12:00:00Z", "threshold": "ENH"},
    {"day": 1, "utc_issue": "2023-03-05T12:00:00Z", "threshold": "SLGT"}]})


def test_spc_keeps_winter_outlooks_by_convective_day():
    ws = [(date(2024, 12, 1), date(2025, 3, 31))]
    assert tr.parse_spc(SPC, 1, ws) == [{"valid": "2025-03-05", "day": 1, "threshold": "ENH"}]


def test_spc_url_names_the_category_by_day():
    assert "cat=CATEGORICAL" in tr.spc_url(35.9, -78.8, 3)
    assert "cat=ANY+SEVERE" in tr.spc_url(35.9, -78.8, 4)


# ---- level 4.5: warm season, heat index, VTEC ------------------------------------------------

def _k(f):
    return (f - 32) * 5 / 9 + 273.15


def test_heat_index_matches_nws_table():
    # NWS heat index chart: 90 °F at 50% RH -> 95 °F; 100 °F at 40% -> 109 °F; 80 °F at 40% -> 80 °F.
    # Dew points giving those humidities (Magnus): 69.6 °F, 71.9 °F, 53.6 °F.
    assert abs(tr.heat_index_k(_k(90), _k(69.6)) - _k(95)) < 0.6
    assert abs(tr.heat_index_k(_k(100), _k(71.9)) - _k(109)) < 0.6
    assert abs(tr.heat_index_k(_k(80), _k(53.6)) - _k(80)) < 0.6
    assert tr.heat_index_k(_k(60), _k(40)) < _k(60)       # cool and dry: simple formula, below T


def test_asos_heat_index_is_the_days_maximum():
    text = ("station,valid,gust,wxcodes,tmpf,dwpf\n"
            "RDU,2025-07-28 14:51,,,96.0,75.0\n"
            "RDU,2025-07-28 16:51,,,98.0,74.0\n"
            "RDU,2025-07-28 20:51,,,85.0,,\n")
    o = tr.parse_asos(text)["2025-07-28"]
    assert o["hi_max_k"] == max(tr.heat_index_k(_k(96), _k(75)), tr.heat_index_k(_k(98), _k(74)))
    assert o["hi_max_k"] > _k(105)


VTEC = json.dumps({"events": [
    {"phenomena": "HT", "significance": "Y", "issue": "2025-07-28T15:00:00Z", "expire": "2025-07-30T00:00:00Z"},
    {"phenomena": "TR", "significance": "W", "issue": "2025-09-01T02:00:00Z", "expire": "2025-09-01T03:00:00Z"},
    {"phenomena": "SV", "significance": "W", "issue": "2025-07-01T20:00:00Z", "expire": "2025-07-01T21:00:00Z"},
    {"phenomena": "EH", "significance": "W", "issue": "2025-08-10T16:00:00Z", "expire": "2025-08-09T16:00:00Z"}]})


def test_vtec_days_in_local_time():
    heat = tr.parse_vtec(VTEC, ["HT.Y", "EH.A", "EH.W", "XH.A", "XH.W"])
    assert heat == {"2025-07-28", "2025-07-29", "2025-08-10"}   # 00Z 30 Jul is 8 pm EDT on the 29th
    assert tr.parse_vtec(VTEC, ["TR.W"]) == {"2025-08-31"}      # 02Z is 10 pm EDT the day before


def test_warm_season_is_apart_from_the_winters():
    c = tr.cfg()["replay"]
    assert "2025-warm" not in c["winters"]
    assert tr.winter_dates("2025-warm") == (date(2025, 4, 1), date(2025, 11, 30))


def test_winter_truth_files_without_new_columns_still_read():
    rows = tr.read_truth("krdu", "2024-25")
    assert rows[0]["hi_max_k"] is None and rows[0]["heat_vtec"] is None
