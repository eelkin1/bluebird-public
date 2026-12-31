"""V7 the maps drawn for each way: water is read as what fell in six hours, whichever way the file counts it."""

import base64
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from bb import stormfields as F, stormtrack

T0 = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)


def _no(*_):
    raise OSError("no server here")


def test_span_reads_hours_and_days():
    assert F.span("114-120 hour acc fcst") == 6 and F.span("0-120 hour acc fcst") == 120 and F.span("0-5 day acc fcst") == 120


def _fake(monkeypatch, fam, water):
    """Fields of one value each: `water(step)` -> (hours counted, amount)."""
    def jobs(f_, member, init, f, c, get):
        return [("p", 0, "u", ("p", f)), ("r", water(f)[0], "u", ("r", f)), ("t", 0, "u", ("t", f))]
    val = {"p": lambda f: 99000.0, "r": lambda f: water(f)[1], "t": lambda f: 271.0 if f < 120 else 280.0}
    monkeypatch.setattr(F, "jobs", jobs)
    monkeypatch.setattr(F.grib, "fetch_one", lambda j, get: j[1])
    lats, lons = np.arange(66, 19.9, -0.5), np.arange(-112, -41.9, 0.5)
    monkeypatch.setattr(F.stormtrack, "decode", lambda msg, area, stride: (lats, lons, np.full((len(lats), len(lons)), val[msg[0]](msg[1]))))
    return F.one(fam, "x", T0, [114, 120, 126], F.Flat(40.0, -83.0, 9, 3600), (66, 20, -112, -42), stormtrack.cfg(), _no)


def test_canadian_and_american_water_is_already_six_hours(monkeypatch):
    q = _fake(monkeypatch, "geps", lambda f: (6, float(f)))
    assert [round(float(x[4, 4])) for x in q["r"]] == [114, 120, 126]


def test_european_water_counts_from_the_start_in_metres(monkeypatch):
    q = _fake(monkeypatch, "ecmwf", lambda f: (f, f * 0.001))
    assert [round(float(x[4, 4]), 3) for x in q["r"]] == [6.0, 6.0, 6.0]


def test_an_unexpected_water_count_is_refused(monkeypatch):
    with pytest.raises(ValueError, match="3 h of water"):
        _fake(monkeypatch, "gefs", lambda f: (3, 1.0))


def test_cold_air_makes_it_snow(monkeypatch):
    q = _fake(monkeypatch, "geps", lambda f: (6, 1.0))
    assert [round(float(x[4, 4]), 2) for x in q["s"]] == [1.0, 0.0, 0.0]


def test_the_flat_map_is_north_up():
    f = F.Flat(40.0, -83.0, 9, 3600)
    lats, lons = np.arange(66, 19.9, -0.5), np.arange(-112, -41.9, 0.5)
    g = f(lats, lons, np.repeat(lats[:, None], len(lons), 1))
    assert g[0, 4] > g[8, 4] and g[4, 4] == pytest.approx(40.0, abs=0.01)


def test_hours_before_the_run_began_come_from_the_run_before_them():
    c, run = stormtrack.cfg(), T0 + timedelta(hours=6)                         # 18Z
    assert F.source("gefs", run, 12, c) == (run, 12) and F.source("gefs", run, 6, c) == (run, 6)
    assert F.source("gefs", run, 0, c) == (T0, 6) and F.source("gefs", run, -6, c) == (T0 - timedelta(hours=6), 6)
    assert F.source("geps", T0, 0, c) == (T0 - timedelta(hours=12), 12)          # the Canadian model runs only at 0 and 12Z


def test_a_picture_reads_no_step_that_does_not_exist(monkeypatch):
    asked = []

    def jobs(fam, member, init, f, c, get):
        asked.append((init, f))
        assert f >= 0
        return [("p", 0, "u", ("p", f))] + ([("r", 6, "u", ("r", f))] if f else []) + [("t", 0, "u", ("t", f))]
    monkeypatch.setattr(F, "jobs", jobs)
    monkeypatch.setattr(F.grib, "fetch_one", lambda j, get: j[1])
    lats, lons = np.arange(66, 19.9, -0.5), np.arange(-112, -41.9, 0.5)
    monkeypatch.setattr(F.stormtrack, "decode", lambda msg, area, stride: (lats, lons, np.full((len(lats), len(lons)), {"p": 99000.0, "r": 2.0, "t": 280.0}[msg[0]])))
    q = F.one("gefs", "x", T0, [-6, 0, 6, 12], F.Flat(40.0, -83.0, 9, 3600), (66, 20, -112, -42), stormtrack.cfg(), _no)
    assert q["r"].shape == (4, 9, 9) and (q["r"] == 2).all() and (T0 - timedelta(hours=12), 6) in asked


def _table(fam, init, a, b, ways):
    text = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")                             # noqa: E731
    return {"start_utc": text(init), "model_runs": [{"model": f, "cycle_utc": text(init)} for f in fam], "window_utc": [text(init + timedelta(hours=h)) for h in (a, b)],
            "lat": 40.0, "lon": -83.0, "ways": ways}


def test_a_run_that_ends_inside_the_storm_is_drawn_to_its_end_and_says_where(monkeypatch):
    seen = []

    def one(fam, member, init, steps, flat, *_):
        seen.append(steps)
        return {k: np.ones((len(steps), 72, 72)) * (1000 if k == "p" else 1) for k in "prs"}
    monkeypatch.setattr(F, "one", one)
    way = {"name": "Out to sea", "middle": ["ecmwf", "pf01"]}
    got = F.bake(_table(["ecmwf"], T0 + timedelta(hours=6), 126, 156, [way]))      # an 18Z European run stops at 144 h
    assert got["steps"] == [126, 132, 138, 144, 150, 156] and seen == [[126, 132, 138, 144]] and got["ways"][0]["to"] == 144 and not got["gaps"]
    rain = np.frombuffer(base64.b64decode(got["ways"][0]["r"]), "u1").reshape(6, 72, 72)
    assert rain[3].all() and not rain[4:].any()
    assert "to" not in F.bake(_table(["ecmwf"], T0, 126, 156, [way]))["ways"][0]


def test_each_centres_pictures_start_with_the_quick_ones_and_few_runs_come_last(monkeypatch):
    drawn = []
    monkeypatch.setattr(F, "one", lambda fam, member, *a: drawn.append((fam, member)) or {k: np.ones((len(a[1]), 72, 72)) for k in "prs"})
    k = lambda m, n: {"middle": m, "runs": n}                                     # noqa: E731
    ways = [{"name": "A", "middle": ["geps", "a"], "by": {"ecmwf": k(["ecmwf", "a"], 30), "gefs": k(["gefs", "a"], 17), "geps": k(["geps", "a"], 9)}},
            {"name": "B", "middle": ["ecmwf", "b"], "by": {"ecmwf": k(["ecmwf", "b"], 20), "gefs": k(["gefs", "b"], 1), "geps": {"runs": 0}}}]
    got = F.models(_table(["ecmwf", "gefs", "geps"], T0, 24, 48, ways))
    assert drawn == [("gefs", "a"), ("ecmwf", "a"), ("gefs", "b")] and got["by"]["gefs"][1] and got["by"]["geps"] == [None, None] and "short" not in got
    drawn.clear()
    got = F.models(_table(["ecmwf", "gefs", "geps"], T0, 24, 48, ways), left=lambda fam: fam != "ecmwf")
    assert drawn == [("gefs", "a"), ("gefs", "b")] and got["short"]


def test_what_should_have_been_drawn_is_counted_and_what_no_run_reaches_is_not(monkeypatch):
    def one(fam, member, *a):
        if fam == "geps":
            raise OSError("no")
        return {k: np.ones((len(a[1]), 72, 72)) for k in "prs"}
    monkeypatch.setattr(F, "one", one)
    k = lambda m: {"middle": m, "runs": 20}                                       # noqa: E731
    ways = [{"name": "A", "middle": ["gefs", "a"], "by": {"ecmwf": k(["ecmwf", "a"]), "gefs": k(["gefs", "a"]), "geps": k(["geps", "a"])}}, {"name": "B", "middle": ["geps", "b"]}]
    t = _table(["ecmwf", "gefs", "geps"], T0 + timedelta(hours=6), 150, 168, ways)            # past the end of an 18Z European run
    assert F.bake(t)["missing"] == 1 and F.models(t)["missing"] == 1
    assert F.models(t, left=lambda fam: False)["missing"] == 1


def test_a_picture_asks_a_server_as_few_times_as_it_can(monkeypatch):
    c, asked = stormtrack.cfg(), []

    def get(url, rng=None):
        asked.append(url)
        return b"GRIB"
    monkeypatch.setattr(F.natens, "split_messages", lambda b: ["p", "r", "t"])
    monkeypatch.setattr(F, "_what", lambda m: (m, (6 if m == "r" else 0, m)))
    assert F.messages("geps", "gep03", T0, 24, c, get) == {"p": (0, "p"), "r": (6, "r"), "t": (0, "t")} and len(asked) == 1 and "gep03" in asked[0]
    kept = F.remember(get)
    asked.clear()
    for _ in range(3):
        kept("a.index"), kept("a.grib2", "bytes=0-1")
    assert asked == ["a.index", "a.grib2", "a.grib2", "a.grib2"]


def test_european_fields_come_together_and_what_does_not_is_asked_for_singly(monkeypatch):
    e = type("E", (), {"offset": 0, "end": 3})
    monkeypatch.setattr(F, "jobs", lambda *a: [("p", 24, "u", e), ("r", 24, "u", e)])
    monkeypatch.setattr(F.stormtrack, "together", lambda js, c, raw, read: {("p", 24): b"joint"})
    monkeypatch.setattr(F.grib, "fetch_one", lambda j, get: b"single")
    assert F.messages("ecmwf", "pf01", T0, 24, stormtrack.cfg(), _no, _no) == {"p": (24, b"joint"), "r": (24, b"single")}
