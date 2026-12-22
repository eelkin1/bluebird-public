"""bb.btgrace: issuance-time ice/snow probabilities and storm warnings for the labelled nights."""

from datetime import date, datetime, timezone

import pytest

from bb import btgrace

UTC = timezone.utc


def idx(cycle: str, f: int, ice=True) -> str:
    lines = [f"1:0:d={cycle}:TMP:2 m above ground:{f} hour fcst:",
             f"2:100:d={cycle}:ASNOW:surface:{f-1}-{f} hour acc fcst:prob >0.0508:prob fcst 255/255",
             f"3:200:d={cycle}:ASNOW:surface:{f-6}-{f} hour acc fcst:prob >0.0508:prob fcst 255/255"]
    if ice:
        lines.append(f"4:300:d={cycle}:FICEAC:surface:{f-6}-{f} hour acc fcst:prob >0.254:prob fcst 255/255")
    lines.append(f"5:400:d={cycle}:APCP:surface:{f-6}-{f} hour acc fcst:prob >0.254:prob fcst 255/255")
    return "\n".join(lines) + "\n"


def test_window_hours_overlap_the_night():
    c = datetime(2026, 1, 23, 12, tzinfo=UTC)
    start, end = datetime(2026, 1, 23, 23, tzinfo=UTC), datetime(2026, 1, 24, 6, tzinfo=UTC)
    assert btgrace.window_hours(c, start, end) == [12, 18]          # 18-00Z, 00-06Z
    end_sat = datetime(2026, 1, 24, 7, 30, tzinfo=UTC)               # Fri-Sat S = 02:30 EST
    assert btgrace.window_hours(c, start, end_sat) == [12, 18, 24]


def test_jobs_pick_the_six_hour_windows():
    c = datetime(2026, 1, 23, 12, tzinfo=UTC)
    jobs = btgrace.jobs_for(c, {12: idx("2026012312", 12), 18: idx("2026012312", 18)},
                            {"nbm": {"bucket": "b"}, "nbm_core_path": "p{ymd}{hh}{fff}"})
    assert [(n, f, e.offset) for n, f, _, e in jobs] == [("ice", 12, 300), ("snow", 12, 200),
                                                        ("ice", 18, 300), ("snow", 18, 200)]
    with pytest.raises(LookupError):
        btgrace.jobs_for(c, {12: idx("2026012312", 12, ice=False)}, {"nbm": {"bucket": "b"}, "nbm_core_path": "p"})


def test_warnings_begun_by_issuance_and_in_effect():
    iss = datetime(2026, 1, 23, 21, 22, tzinfo=UTC)
    start = datetime(2026, 1, 23, 23, tzinfo=UTC)
    ev = lambda ph, sig, a, b: {"phenomena": ph, "significance": sig, "issue_utc": a, "expire_utc": b}
    evts = [ev("WS", "W", datetime(2026, 1, 23, 10, tzinfo=UTC), datetime(2026, 1, 25, tzinfo=UTC)),
            ev("WW", "Y", datetime(2026, 1, 23, 10, tzinfo=UTC), datetime(2026, 1, 25, tzinfo=UTC)),
            ev("IS", "W", datetime(2026, 1, 23, 22, tzinfo=UTC), datetime(2026, 1, 25, tzinfo=UTC)),  # after issuance
            ev("BZ", "W", datetime(2026, 1, 22, tzinfo=UTC), datetime(2026, 1, 23, 20, tzinfo=UTC)),  # expired
            ev("WS", "A", datetime(2026, 1, 22, tzinfo=UTC), datetime(2026, 1, 25, tzinfo=UTC))]      # watch
    assert btgrace.warnings_for(evts, iss, start, ["WS", "IS", "BZ"]) == ["WS"]


def test_night_row_takes_the_largest_window_in_percent():
    night = date(2026, 1, 23)   # Friday: S = 02:30
    def idx_get(url, rng=None):
        f = int(url.split("f")[-1].split(".")[0])
        return idx("2026012312", f).encode()

    vals = iter([10.0, 0.0, 35.0, 80.0, 5.0, 60.0])   # ice/snow per window, percent

    def decode(msg, pts):
        return "202601240000", [(next(vals), 1.0)]

    def msg_get(url, rng):
        a, b = rng.split("=")[1].split("-")
        return b"GRIB" + b"x" * (int(b) - int(a) - 3)

    row = btgrace.night_row(night, idx_getter=idx_get, msg_getter=msg_get, decode=decode,
                            evts=[{"phenomena": "WS", "significance": "W",
                                   "issue_utc": datetime(2026, 1, 23, 9, tzinfo=UTC), "expire_utc": None}])
    assert row["s_local"] == "02:30" and row["status"] == "ok"
    assert row["cycle"] == "20260123T12Z" and row["windows"] == "f006-f012 f012-f018 f018-f024"
    assert row["p_ice_001in"] == 0.35 and row["p_snow_2in"] == 0.8
    assert row["storm_warnings"] == "WS"


def test_night_row_records_a_gap():
    def boom(url, rng=None):
        raise OSError("404")
    row = btgrace.night_row(date(2025, 1, 13), idx_getter=boom, msg_getter=boom, decode=None, evts=[])
    assert row["status"].startswith("gap") and row["p_ice_001in"] == ""


def test_warning_known_from_its_product_time_not_its_start():
    """Review JC-20-1"""
    e = {"phenomena": "WS", "significance": "W", "issue_utc": datetime(2026, 1, 25, 0, tzinfo=UTC),
         "expire_utc": datetime(2026, 1, 26, 17, tzinfo=UTC), "product_utc": datetime(2026, 1, 23, 17, 59, tzinfo=UTC)}
    iss23 = datetime(2026, 1, 23, 21, 22, tzinfo=UTC)
    n23 = (datetime(2026, 1, 23, 23, tzinfo=UTC), datetime(2026, 1, 24, 7, 30, tzinfo=UTC))
    n24 = (datetime(2026, 1, 24, 23, tzinfo=UTC), datetime(2026, 1, 25, 7, 30, tzinfo=UTC))
    assert btgrace.warnings_for([e], iss23, n23[0], ["WS"], n23[1]) == []
    assert btgrace.warnings_for([e], iss23, n24[0], ["WS"], n24[1]) == ["WS"]          # a day ahead
    old = dict(e, product_utc=None)                                                    # start-time clock
    assert btgrace.warnings_for([old], iss23, n24[0], ["WS"], n24[1]) == []


def test_nws_products_tonight_and_tomorrow_by_issue_time():
    """Segment 18"""
    ev = lambda ph, sig, prod, a, b: {"phenomena": ph, "significance": sig, "product_utc": prod,
                                      "issue_utc": a, "expire_utc": b}
    iss = datetime(2026, 2, 4, 21, 22, tzinfo=UTC)
    start, s = datetime(2026, 2, 4, 23, tzinfo=UTC), datetime(2026, 2, 5, 6, tzinfo=UTC)
    evts = [ev("WW", "Y", datetime(2026, 2, 4, 6, 37, tzinfo=UTC), datetime(2026, 2, 4, 23, tzinfo=UTC),
               datetime(2026, 2, 5, 15, tzinfo=UTC)),
            ev("WS", "A", datetime(2026, 2, 4, 9, tzinfo=UTC), datetime(2026, 2, 5, 20, tzinfo=UTC),
               datetime(2026, 2, 6, 12, tzinfo=UTC)),
            ev("WS", "W", datetime(2026, 2, 4, 22, tzinfo=UTC), datetime(2026, 2, 5, 0, tzinfo=UTC), None),   # after 16:22
            ev("WW", "Y", datetime(2026, 2, 3, 9, tzinfo=UTC), datetime(2026, 2, 3, 12, tzinfo=UTC),
               datetime(2026, 2, 4, 18, tzinfo=UTC)),                                                      # over by 18:00
            ev("FG", "Y", datetime(2026, 2, 4, 9, tzinfo=UTC), datetime(2026, 2, 4, 23, tzinfo=UTC), None)]   # not winter
    assert btgrace.nws_products(evts, iss, start, s) == ["WS.A:tomorrow", "WW.Y:tonight"]


def test_p_nws_floor_and_no_double_count():
    from bb import grace
    assert grace.p_nws(["WW.Y:tonight"]) == 0.5 and grace.p_nws(["WS.W:tomorrow"]) == 0.5
    assert grace.p_nws([]) == 0.0
    assert grace.p_nws(["WS.W:tonight", "WS.A:tomorrow"]) == 0.0     # the snow path holds 0.8
