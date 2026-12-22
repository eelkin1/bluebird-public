"""bb.snowfield: the 06Z-06Z day from whole 3-hour blocks, both routes, the pass rule (JC-S3-18)."""

from datetime import datetime, timedelta, timezone

from bb import snowfield as sf


def _hourly(n_days=3, snow_cm=0.7, precip_mm=1.0, temp=-2.0, lead=1):
    t0 = datetime(2025, 1, 1, 0, tzinfo=timezone.utc)
    times = [(t0 + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(24 * n_days)]
    k = lambda v: sf._key(v, lead)
    return {"time": times, k("snowfall"): [snow_cm] * len(times), k("precipitation"): [precip_mm] * len(times),
            k("temperature_2m"): [temp] * len(times)}


def test_day_is_whole_blocks_06z_to_06z():
    d = sf.days(_hourly(), 1)
    assert abs(d["2025-01-01"]["field_m"] - 0.24) < 1e-9
    assert abs(d["2025-01-01"]["temp_m"] - 0.24) < 1e-9
    assert "2025-01-03" not in d          # not a whole day inside the data


def test_warm_blocks_drop_from_temp_route_only():
    d = sf.days(_hourly(temp=3.0), 1)
    assert d["2025-01-01"]["temp_m"] == 0.0
    assert d["2025-01-01"]["field_m"] > 0


def test_missing_value_leaves_day_out():
    h = _hourly()
    h[sf._key("snowfall", 1)][10] = None
    assert "2025-01-01" not in sf.days(h, 1)


def test_pass_rule():
    obs = [0.05] * 10 + [0.0] * 10
    rows = [{"obs_m": o, "field_m": o, "temp_m": 0.0} for o in obs]
    v = sf.verdict(rows)
    assert v["use"] == "field" and v["proven"] and v["field_pass"] == [True, True]
    rows = [{"obs_m": o, "field_m": 0.0, "temp_m": o} for o in obs]
    assert sf.verdict(rows)["use"] == "temp"
    rows = [{"obs_m": o, "field_m": 0.0, "temp_m": 0.0} for o in obs]
    v = sf.verdict(rows)
    assert v["use"] == "field" and not v["proven"]          # neither passes: no worse route swapped in
