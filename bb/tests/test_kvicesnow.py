"""Ice and snow member shares for K-ville nights 3-7 (fix thread t20261212T124720Z, JC-F1)."""

from datetime import datetime, timezone
from pathlib import Path

from bb import grib, kvicesnow as ks

FIX = Path(__file__).parent / "fixtures" / "kvicesnow"


def _sized(rng):
    lo, hi = (int(x) for x in rng.split("=")[1].split("-"))
    return b"GRIB" + b"x" * (hi - lo - 7) + b"7777"


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


# A Sun-Thu night in January (EST): W = 18:00 to 01:00 local = 23Z to 06Z.
A, B = utc(2025, 1, 23, 23), utc(2025, 1, 24, 6)
INIT = utc(2025, 1, 20, 12)


def test_gefs_pieces_are_native_3_hour_steps_overlapping_the_night():
    # pieces ending 81 (18-21Z: no), 84 (21-00Z: 1 h), 87, 90 (03-06Z), 93 (06-09Z: 0 h)
    assert ks.gefs_buckets(INIT, A, B) == [84, 87, 90]
    assert ks.gefs_files([84, 87, 90]) == [81, 84, 87, 90]      # 6-hour files need the 3-hour file before
    fri = ks.gefs_buckets(INIT, utc(2025, 1, 24, 23), utc(2025, 1, 25, 7, 30))   # Fri: S = 02:30 EST
    assert fri == [108, 111, 114, 117]


def test_second_half_of_a_6_hour_bucket_is_differenced():
    by_f = {81: {"APCP": 2.0, "CSNOW": 1.0, "CFRZR": 0.0}, 84: {"APCP": 5.0, "CSNOW": 0.5, "CFRZR": 0.5}}
    p = ks.piece(by_f, 84)                       # 6-h: 5 mm, half snow; first 3 h: 2 mm all snow
    assert p == {"APCP": 3.0, "CSNOW": 0.0, "CFRZR": 1.0}
    assert ks.piece({84: by_f[84]}, 84) is None  # the earlier 3-hour file is missing: no piece


def test_ecmwf_steps_and_pairs():
    s = ks.ecmwf_steps()
    assert s[:3] == [3, 6, 9] and 144 in s and 147 not in s and 150 in s and s[-1] == 360
    # 3-h steps (prev, step]: 81-84 (21Z-00Z: 1 h), 84-87, 87-90 (03Z-06Z); 90-93 starts at W's end
    assert ks.ecmwf_buckets(INIT, A, B) == [(81, 84), (84, 87), (87, 90)]
    late = utc(2025, 1, 26, 12)
    assert ks.ecmwf_buckets(late, utc(2025, 2, 1, 23), utc(2025, 2, 2, 6)) == [(150, 156), (156, 162)]


def test_gefs_events_and_shares():
    def m(a3, s3, f3, a6, s6, f6, a9, s9, f9):   # files 81 (3 h), 84 (6 h), 87 (3 h)
        return {81: {"APCP": a3, "CSNOW": s3, "CFRZR": f3}, 84: {"APCP": a6, "CSNOW": s6, "CFRZR": f6},
                87: {"APCP": a9, "CSNOW": s9, "CFRZR": f9}}
    vals = {
        "gec00": m(0, 0, 0, 30.0, 1.0, 0, 30.0, 1.0, 0),      # piece 84: 30 mm snow; piece 87: 30 mm -> 600 mm
        "gep01": m(0, 0, 0, 0.3, 0, 1.0, 0, 0, 0),            # 0.3 mm freezing in piece 84
        "gep02": m(0, 0, 0, 0.2, 0, 1.0, 0, 0, 0),            # 0.2 mm: under 0.254
        "gep03": {84: {"APCP": 5.0, "CSNOW": 1.0, "CFRZR": 0.0}},   # missing file 81 and 87
    }
    ev = ks.gefs_events(vals, [84, 87])
    assert set(ev) == {"gec00", "gep01", "gep02"}
    assert abs(ev["gec00"]["snow_m"] - 0.6) < 1e-9 and ev["gep01"]["ice"] and not ev["gep02"]["ice"]
    assert ks.shares(ev) == {"p_snow_2in": 1 / 3, "p_ice_001in": 1 / 3, "n": 3}


def test_shares_never_rise_when_the_window_narrows():
    """Review F2: dropping pieces from the window can only lower each member's totals."""
    import random
    rnd = random.Random(7)
    for _ in range(200):
        vals = {f"m{i}": {f: {"APCP": rnd.uniform(0, 8), "CSNOW": rnd.random(), "CFRZR": rnd.random() * 0.3}
                          for f in range(81, 100, 3)} for i in range(31)}
        for v in vals.values():                # a 6-hour file is at least its first 3 hours
            for f in (84, 90, 96):
                v[f]["APCP"] += v[f - 3]["APCP"]
        wide, narrow = [84, 87, 90, 93, 96, 99], [87, 90, 93]
        a, b = ks.shares(ks.gefs_events(vals, wide)), ks.shares(ks.gefs_events(vals, narrow))
        assert b["p_snow_2in"] <= a["p_snow_2in"] and b["p_ice_001in"] <= a["p_ice_001in"]


def test_ecmwf_events_use_tp_increments_and_ptype_at_step_end():
    pairs = [(81, 84), (84, 87), (87, 90)]
    vals = {
        "pf01": {81: {"tp": 0.001}, 84: {"tp": 0.003, "ptype": 5}, 87: {"tp": 0.006, "ptype": 6}, 90: {"tp": 0.007, "ptype": 1}},
        "pf02": {81: {"tp": 0.0}, 84: {"tp": 0.0003, "ptype": 3}, 87: {"tp": 0.0003, "ptype": 3}, 90: {"tp": 0.0003, "ptype": 0}},
        "pf03": {81: {"tp": 0.0}, 84: {"tp": 0.0, "ptype": 0}, 87: {"tp": 0.0, "ptype": 0}},             # missing step 90
    }
    ev = ks.ecmwf_events(vals, pairs)
    assert set(ev) == {"pf01", "pf02"}
    assert abs(ev["pf01"]["snow_m"] - (0.002 + 0.003) * 10) < 1e-9 and not ev["pf01"]["ice"]   # 50 mm < 50.8
    assert ev["pf02"]["ice"]                                    # 0.3 mm as freezing rain
    mixed = {"pf04": {81: {"tp": 0.0}, 84: {"tp": 0.0102, "ptype": 7}, 87: {"tp": 0.0102, "ptype": 0},
                      90: {"tp": 0.0102, "ptype": 0}}}
    assert abs(ks.ecmwf_events(mixed, pairs)["pf04"]["snow_m"] - 0.051) < 1e-9             # half of 10.2 mm x 10


def test_pool_and_no_members():
    assert ks.shares({}) == {"p_snow_2in": None, "p_ice_001in": None, "n": 0}
    p = ks.pool(("gefs", {"a": {"snow_m": 0.1, "ice": False}}), ("ecmwf", {"a": {"snow_m": 0.0, "ice": True}}))
    assert set(p) == {"gefs:a", "ecmwf:a"} and ks.shares(p)["n"] == 2


def test_gefs_pull_reads_the_recorded_idx():
    """"""
    idx = {"f066": (FIX / "gefs_gep01_f066.idx").read_text(), "f063": (FIX / "gefs_gep01_f063.idx").read_text()}
    init = utc(2025, 1, 20, 12)
    a, b = utc(2025, 1, 23, 1), utc(2025, 1, 23, 5)          # inside 00Z-06Z of the 23rd = bucket 60-66
    seen = []

    def get(u, rng=None):
        if u.endswith(".idx"):
            return idx[u[-8:-4]].encode() if "gep01" in u and u[-8:-4] in idx else b""
        seen.append(rng)
        return _sized(rng)

    vals = ks.gefs_pull(init, a, b, {"lat": 35.87, "lon": -78.79}, get,
                        decode=lambda m, lat, lon: grib.PointValue(1.0, lat, lon, 0.0, "x", "u", "202501230600", 66))
    assert set(vals) == {"gep01"} and set(vals["gep01"]) == {63, 66}
    assert set(vals["gep01"][66]) == {"APCP", "CSNOW", "CFRZR"} == set(vals["gep01"][63])
    assert len(seen) == 6


def test_ecmwf_pull_reads_the_recorded_index():
    text = (FIX / "ecmwf_f066.index").read_text()
    init = utc(2025, 1, 20, 12)
    a, b = utc(2025, 1, 23, 3), utc(2025, 1, 23, 6)          # step (63, 66]

    def get(u, rng=None):
        if u.endswith(".index"):
            return text.encode() if "-66h-" in u else b""
        return _sized(rng)

    vals = ks.ecmwf_pull(init, a, b, {"lat": 35.87, "lon": -78.79}, get,
                         decode=lambda m, lat, lon: grib.PointValue(0.001, lat, lon, 0.0, "x", "u", "202501230600", 66),
                         now=utc(2026, 12, 12))
    assert len(vals) == 50 and set(vals["pf01"][66]) == {"tp", "ptype"}   # control (cf) left out; 2t ignored
