"""V7: the cone around each way's path holds the share of runs it says, and says nothing when it can't."""

from datetime import datetime, timezone

import numpy as np
import pytest

from bb import stormcone as C, stormfields, stormtable as T

LAT, LON = 40.0, -72.0


def run(side_km, hour=72, spread=0.0, first=-30, last=36, wobble=None):
    """A storm heading north, `side_km` east of the place as it passes, leaning `spread` km more to that side each hour after."""
    out = []
    for i, h in enumerate(range(hour + first, hour + last + 1, 6)):
        x = side_km + spread * max(0, h - hour) + (wobble[i % len(wobble)] if wobble is not None else 0)
        la = LAT + (h - hour) * 0.35
        out.append((h, la, LON + x / 111.2 / np.cos(np.radians(la)), 98500.0))
    return out


def fan(n=40, seed=5, wide=90.0):
    rng = np.random.default_rng(seed)
    z = rng.normal(0, 1, n)
    return [run(200 + wide * a, spread=5 * a, wobble=rng.normal(0, 12, 12)) for a in z]


def inside(q, tracks, passes):
    band, n = np.array(q["band"], float), 0
    for t, h in zip(tracks, passes):
        path = C.dense(C.flat([f for f in t if q["hours"][0] <= f[0] - h <= q["hours"][1]], LAT, LON), 10)
        n += C.stays(path, band)
    return n


@pytest.mark.parametrize("seed", range(6))
def test_the_cone_holds_the_share_it_says_and_the_count_is_true(seed):
    ts = fan(seed=seed)
    q = C.cone(ts, [72] * 40, [1 / 40] * 40, 0, 200, LAT, LON)
    assert 32 <= q["inside"] <= 38 and q["of"] == 40, "eight in ten, and not far more"
    assert abs(inside(q, ts, [72] * 40) - q["inside"]) <= 1            # told again on finer points


def test_it_widens_with_the_doubt_and_its_middle_is_the_runs_middle():
    q = np.array(C.cone(fan(), [72] * 40, [1 / 40] * 40, 0, 200, LAT, LON)["band"], float)
    assert q[-1, 2] > 1.4 * q[2, 2]
    at = q[np.abs(q[:, 1]).argmin()]
    assert at[0] == pytest.approx(200, abs=45)


def test_every_centre_counts_the_same_however_many_runs_it_has():
    ts = [run(100 + i) for i in range(30)] + [run(500 + i) for i in range(10)]
    w = [0.5 / 30] * 30 + [0.5 / 10] * 10
    q = C.cone(ts, [72] * 40, w, 0, 200, LAT, LON)
    paths = [C.dense(C.flat(t, LAT, LON), 20) for t in ts]
    ok = [C.stays(p, np.array(q["band"], float)) for p in paths]
    assert sum(k for k, y in zip(w, ok) if y) >= 0.8 - 1e-9 and sum(ok[30:]) >= 6, "thirty close together don't outvote ten"


def test_too_few_runs_or_runs_all_over_the_place_have_none():
    assert C.cone([run(100 + i) for i in range(4)], [72] * 4, [0.25] * 4, 0, 200, LAT, LON) is None
    wild = [run(-2400 + 480 * i) for i in range(11)]
    assert C.cone(wild, [72] * 11, [1 / 11] * 11, 0, 200, LAT, LON) is None


def test_an_early_low_that_only_some_runs_follow_does_not_widen_it():
    """"""
    ts = fan(30, wide=40)
    west = [[(h, LAT - 1, LON - 6 + 3 * (i - 2), 99500.0) if i < 3 else (h, *q) for i, (h, *q) in enumerate(t)] for t in ts[:14]]
    q = C.cone(west + ts[14:], [72] * 30, [1 / 30] * 30, 0, 200, LAT, LON)
    assert max(b[2] for b in q["band"]) < 330 and min(b[0] for b in q["band"]) > -100


def test_a_storm_that_hardly_moves_still_has_one():
    ts = [[(h, LAT + 0.02 * (h - 60) / 6 + 0.1 * a, LON + 1 + 0.1 * a, 98000.0) for h in range(48, 85, 6)] for a in np.linspace(-1, 1, 12)]
    assert C.cone(ts, [66] * 12, [1 / 12] * 12, 0, 200, LAT, LON)["inside"] >= 10


def test_the_run_drawn_passes_where_the_way_does_and_keeps_to_the_middle():
    """"""
    from bb import stormcamps
    ts = fan(30) + [run(0)]
    ms = {("gefs", f"m{i}"): stormcamps.passing(t, LAT, LON) | {"track": t} for i, t in enumerate(ts)}
    mid, q = C.way(ms, {m: 1 / 31 for m in ms}, list(ms), 0, 200, LAT, LON)
    assert 130 < ms[mid]["side"] < 270 and C.strays(q, ms[mid]["track"], ms[mid]["h"], LAT, LON) < 0.35


# ----- what each centre says by itself -----------------------------------------------------------------------------------
def _split():
    """The European takes it close by, the American out to sea; two of the American's runs side with the European."""
    e = {f"pf{i:02d}": [run(100 + 3 * i, 66)] for i in range(20)}
    a = {f"gep{i:02d}": [run(100 + 3 * i, 66)] if i < 2 else [run(520 + 3 * i, 84)] for i in range(20)}
    return {"lat": LAT, "lon": LON, "gaps": [], "families": {"gefs": {"init_utc": "2026-12-23T12:00:00Z", "members": a}, "ecmwf": {"init_utc": "2026-12-23T12:00:00Z", "members": e}}}


def _table(wx=None):
    return T.table(_split(), datetime(2026, 12, 23, 18, tzinfo=timezone.utc), "America/New_York", wx, lambda x, y: True)


def test_each_centres_runs_are_counted_and_too_few_have_no_cone_and_no_numbers():
    rain = {(f, f"_member{i:02d}"): 0.03 if f == "ecmwf" or i < 2 else 0.0 for f in ("ecmwf", "gefs") for i in range(20)}
    d = _table({"rain": rain, "snow": {}, "gust": {}, "six": []})
    near, out = d["ways"]
    assert (near["by"]["ecmwf"]["runs"], near["by"]["gefs"]["runs"], out["by"]["ecmwf"]["runs"], out["by"]["gefs"]["runs"]) == (20, 2, 0, 18)
    assert near["by"]["ecmwf"]["cone"]["of"] == 20 and near["by"]["ecmwf"]["here"]["rain"]["p50"] == pytest.approx(0.03)
    assert near["by"]["gefs"]["cone"] is None and "here" not in near["by"]["gefs"] and near["by"]["gefs"]["middle"][0] == "gefs"
    assert out["by"]["ecmwf"] == {"runs": 0}
    assert d["models"] == [{"model": "ecmwf", "runs": 20, "never": 0, "most": 0}, {"model": "gefs", "runs": 20, "never": 0, "most": 1}]


def test_a_centre_that_is_split_is_said_to_be():
    way = lambda a, b: {"runs": a + b, "by": {"ecmwf": {"runs": a}, "gefs": {"runs": b}}}            # noqa: E731
    fams = {f: {"members": dict.fromkeys(range(20))} for f in ("gefs", "ecmwf")}
    got = T.says(fams, [way(10, 2), way(9, 3)], {"members": [("ecmwf", 1)] + [("gefs", i) for i in range(15)]})
    assert [(q["model"], q["most"], q["never"]) for q in got] == [("ecmwf", None, 1), ("gefs", "far", 15)]


def test_only_the_weather_the_page_does_not_have_is_drawn(monkeypatch):
    asked = []
    monkeypatch.setattr(stormfields, "_drawer", lambda table, get: ({"steps": [], "gaps": []}, lambda mid, name: asked.append(tuple(mid)) or {"p": ""}, lambda fam: True))
    by = lambda n, m: {"runs": n, "middle": m}                                                       # noqa: E731
    d = {"ways": [{"name": "a", "middle": ["ecmwf", "pf01"], "by": {"ecmwf": by(20, ["ecmwf", "pf01"]), "gefs": by(2, ["gefs", "gep01"]), "geps": by(9, ["geps", "gep07"])}},
                  {"name": "b", "away": True, "by": {"ecmwf": {"runs": 6}, "gefs": {"runs": 9}, "geps": {"runs": 1}}}]}
    got = stormfields.models(d)
    assert asked == [("geps", "gep07"), ("gefs", "gep01")] and got["by"]["geps"] == got["by"]["gefs"] == [{"p": ""}, None] and got["by"]["ecmwf"] == [None, None]
    assert stormfields.models(d, left=lambda fam: False)["short"] is True
