"""bb.tripgefs: GEFS days 3-7 snow sample, recipe JC-36 (level 2.6, option B)."""

from datetime import date, datetime, timezone

from bb import tripgefs

D = date(2025, 1, 20)
C = datetime(2025, 1, 20, 0, tzinfo=timezone.utc)


def test_day_buckets_cover_06z_to_06z_with_native_6h_buckets():
    assert tripgefs.day_buckets(3, C) == [60, 66, 72, 78]
    assert tripgefs.day_buckets(7, C) == [156, 162, 168, 174]
    assert tripgefs.labels(78) == {"APCP": "72-78 hour acc fcst", "CSNOW": "72-78 hour ave fcst"}


def test_urls_name_member_and_control():
    assert tripgefs.url("gep07", C, 78).endswith("gefs.20250120/00/atmos/pgrb2sp25/gep07.t00z.pgrb2s.0p25.f078")
    assert tripgefs.members()[0] == "gec00" and len(tripgefs.members()) == 31


def test_issuances_are_mondays():
    ds = tripgefs.issuances("2024-25")
    assert ds[0] == date(2024, 12, 2) and all(d.weekday() == 0 for d in ds) and len(ds) == 18


def test_snowfall_recipe_10_to_1_times_snow_fraction():
    assert abs(tripgefs.snowfall_m(10.0, 1.0) - 0.1) < 1e-12        # 10 mm liquid, all snow -> 10 cm
    assert abs(tripgefs.snowfall_m(10.0, 0.5) - 0.05) < 1e-12
    assert tripgefs.snowfall_m(-0.1, 1.0) == 0.0


def test_reduce_counts_members_at_or_above_threshold():
    by_m = {f"m{i}": (0.12 if i < 8 else 0.03) for i in range(31)}
    rows = tripgefs.reduce(D, C, {(3, "kbos"): by_m})
    p = {r["hazard"]: r["p"] for r in rows}
    assert p["snow_hi"] == round(8 / 31, 4) and p["snow_lo"] == 1.0
    assert rows[0]["date"] == "2025-01-22" and rows[0]["cycle"] == "gefs 20250120T00Z n=31"


class _Idx:
    def __init__(self, missing):
        self.missing = missing

    def __call__(self, u):
        if self.missing in u:
            raise OSError("404")
        f = int(u.split(".f")[-1][:3])
        ens = "ENS=low-res ctl" if "gec00" in u else "ENS=+1"
        return (f"1:0:d=2025012000:APCP:surface:{f-6}-{f} hour acc fcst:{ens}\n"
                f"2:100:d=2025012000:CSNOW:surface:{f-6}-{f} hour ave fcst:{ens}\n"
                f"3:200:d=2025012000:WEASD:surface:{f} hour fcst:{ens}\n").encode()


def test_resolve_drops_a_member_with_a_missing_file():
    jobs = tripgefs.resolve(D, _Idx("gep05.t00z.pgrb2s.0p25.f174"))
    ms = {k[0] for k, _, _ in jobs}
    assert "gep05" not in ms and len(ms) == 30
    assert len(jobs) == 30 * 20 * 2
