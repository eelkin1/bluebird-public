"""The past-mornings pull of WeatherNext 3 (bb/wn3history.py), offline on made-up stores."""
import io
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from bb import config, wn3, wn3history, zarr3
from bb.tests import wn3_synth as syn

INIT = datetime(2026, 7, 1, tzinfo=UTC)
CFG = {**config.load("wn3history"), "days": [1], "also": [], "workers": 2}
PTS = np.array([[35.86, -78.79], [35.93, -78.86]])


def store(init=INIT):
    """One run whose temperature is 290 K plus the hour, a tenth of a degree more per station column; rain falls in hour 20 alone, at the second place's row."""
    files, url = {}, wn3.store_url(init)
    s_lat, s_lon = np.arange(35.7, 36.05, .05), np.arange(281., 281.4, .05)
    r_lat, r_lon = np.arange(35.7, 36.05, .1), np.arange(281., 281.4, .1)
    lead = np.arange(1, 61, dtype="i8")
    files[f"{url}/zarr.json"] = b'{"zarr_format":3,"node_type":"group","attributes":{"made":"for a test"}}'
    for n, v in (("lat_0p05", s_lat), ("lon_0p05", s_lon), ("lat_0p1", r_lat), ("lon_0p1", r_lon)):
        syn.put_array(files, f"{url}/{n}", v, v.shape, (n,))
    syn.put_array(files, f"{url}/lead_time", lead, lead.shape, ("lead_time",), {"units": "hours"})
    syn.put_array(files, f"{url}/init_time", np.zeros(1, "i8"), (1,), ("init_time",), {"units": f"hours since {init:%Y-%m-%d %H:%M:%S}"})
    for s, off in (("p10", -2), ("p50", 0), ("p90", 2)):
        a = (220 + lead[:, None, None] + off + .1 * np.arange(len(s_lon))[None, None] + np.zeros((60, len(s_lat), 1))).astype("f4")
        syn.put_array(files, f"{url}/{CFG['temperature']}_{s}", a, (1, *a.shape[1:]), ("lead_time", "lat_0p05", "lon_0p05"))
    for v, S in CFG["rain"]["maps"].items():
        for s in S:
            a = np.zeros((60, len(r_lat), len(r_lon)), "f4")
            a[43, 2] = {"mean": .001, "p50": .0005, "p75": .002, "p90": .004}[s]                # hour 44 is 20Z tomorrow
            syn.put_array(files, f"{url}/{v}_{s}", a, (1, *a.shape[1:]), ("lead_time", "lat_0p1", "lon_0p1"))

    def get(u, rng=None):
        if u not in files:
            raise FileNotFoundError(u)
        return files[u]
    return zarr3.Group(url, get)


def read(files, st):
    return np.load(io.BytesIO(files[f"{st}.npz"]))


class Branch:
    def __init__(self):
        self.files = {}

    def names(self):
        return list(self.files)

    def add(self, files, message):
        assert not set(files) & set(self.files)
        self.files |= files


def test_a_morning_is_read_at_the_right_hours_and_places():
    base = config.load("wn3")
    with ThreadPoolExecutor(2) as pool:
        out = wn3history.morning(wn3history.Run(store(), PTS, INIT, base), CFG, pool)
    hours = np.array(CFG["hours"]["high"]["p50"]) + 24
    cols = [4, 3]                                                                 # 281.21 and 281.14 east: the cells at .20 and .15
    np.testing.assert_allclose(out["high_p50_1"] / 100, 220 + hours[:, None] + .1 * np.array(cols) - 273.15, atol=.006)
    assert out["low_p10_1"].shape == (2, 2)
    np.testing.assert_allclose(out["experimental_tp_1hr_sum_mean_1"], [1, 1], atol=1e-5)      # 35.86 and 35.93 are both nearest 35.9
    np.testing.assert_allclose(out["experimental_tp_1hr_top_1"], [.5 + .5 * (1 - .254 / .5)] * 2, atol=1e-5)
    np.testing.assert_allclose(out["experimental_tp_1hr_any_1"], out["experimental_tp_1hr_top_1"], atol=1e-6)
    assert "imerg_tp_1hr_sum_p90_1" in out and "imerg_tp_1hr_any_1" not in out


def test_the_chance_of_an_hour_with_rain():
    P = {"p50": np.array([0., 0., 0., 1.]), "p75": np.array([0., 0., 1., 2.]), "p90": np.array([0., 1., 2., 3.])}
    np.testing.assert_allclose(wn3history.wet(P, .25), [0, .25 - .15 * .25, .5 - .25 * .25, 1 - .5 * .25])


def test_the_wrong_run_is_refused():
    with pytest.raises(ValueError):
        wn3history.Run(store(), PTS, datetime(2026, 7, 2, tzinfo=UTC), config.load("wn3"))


def test_the_pull_saves_each_morning_once_and_says_when_it_is_done(monkeypatch):
    monkeypatch.setattr(wn3history, "_cfg", lambda: CFG)
    monkeypatch.setattr(wn3history, "places", lambda: PTS)
    monkeypatch.setattr(wn3history, "mornings", lambda cfg: ["20260701T1015", "20260702T1015"])
    b, said = Branch(), []

    def opener(url):
        d = datetime.strptime(re.search(r"/(\d{8})_00hr", url)[1], "%Y%m%d").replace(tzinfo=UTC)
        if d.day == 2 and not said:
            raise FileNotFoundError(url)
        return store(d)
    assert wn3history.pull(9, b, opener, say=lambda s: said.append(s) if "NOT" in s else None).startswith("MORE: 1 saved now, 1 to go")
    assert wn3history.pull(9, b, opener, say=lambda s: None).startswith("DONE: every")
    assert sorted(b.files) == ["20260701T1015.npz", "20260702T1015.npz", "meta/20260701T1015.json", "meta/20260702T1015.json"]
    assert read(b.files, "20260702T1015")["high_p50_1"].shape == (5, 2)
    assert wn3history.pull(0, b, opener).startswith("DONE")


def test_the_second_pass_adds_other_days_beside_the_first(monkeypatch):
    monkeypatch.setattr(wn3history, "_cfg", lambda: {**CFG, "also": [0]})
    monkeypatch.setattr(wn3history, "places", lambda: PTS)
    monkeypatch.setattr(wn3history, "mornings", lambda cfg: ["20260701T1015"])
    b = Branch()
    b.files["20260701T1015.npz"] = b"kept"
    assert wn3history.pull(9, b, lambda url: store(), say=lambda s: None).startswith("DONE: every")
    assert sorted(b.files) == ["20260701T1015.npz", "also/20260701T1015.npz"] and b.files["20260701T1015.npz"] == b"kept"
    hours = np.array(CFG["hours"]["high"]["p50"])
    np.testing.assert_allclose(read(b.files, "also/20260701T1015")["high_p50_0"][:, 0] / 100, 220 + hours + .4 - 273.15, atol=.006)


def test_the_places_are_the_town_tests_and_clean_mornings_go_first():
    assert len(wn3history.places()) == 2726
    m = wn3history.mornings(wn3history._cfg())
    assert len(m) == 218 and m[0] == "20260701T1015" and m[-1] < "20260701"


def test_every_place_finds_its_cell_on_the_worlds_grids():
    """The first real run stopped on a town exactly halfway between two cells, whose edges the file keeps in single precision."""
    pts = wn3history.places()
    files, url, base = {}, wn3.store_url(INIT), config.load("wn3")
    for n, step in (("0p05", .05), ("0p1", .1)):
        for k, v in (("lat", np.linspace(-90, 90, round(180 / step) + 1)), ("lon", np.arange(round(360 / step)) * step)):
            syn.put_array(files, f"{url}/{k}_{n}", v.astype("f4"), v.shape, (f"{k}_{n}",))
    syn.put_array(files, f"{url}/lead_time", np.arange(1, 61, dtype="i8"), (60,), ("lead_time",), {"units": "hours"})
    syn.put_array(files, f"{url}/init_time", np.zeros(1, "i8"), (1,), ("init_time",), {"units": f"hours since {INIT:%Y-%m-%d %H:%M:%S}"})
    files[f"{url}/zarr.json"] = b'{"zarr_format":3,"node_type":"group","attributes":{}}'
    at = wn3history.Run(zarr3.Group(url, lambda u, rng=None: files[u]), pts, INIT, base).at
    for name, step in (("station", .05), ("surface", .1)):
        i, j = at[name]
        assert np.abs(i * step - 90 - pts[:, 0]).max() <= step / 2 + 1e-4
        assert np.abs((j * step - pts[:, 1] + 180) % 360 - 180).max() <= step / 2 + 1e-4


def test_rain_is_read_in_the_files_own_unit():
    assert wn3history.to_mm({}) == wn3history.to_mm({"units": "m"}) == 1000 and wn3history.to_mm({"units": "mm"}) == 1
    with pytest.raises(ValueError):
        wn3history.to_mm({"units": "inches"})


# ----- every morning --------------------------------------------------------------------------------------------------------------
class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += timedelta(seconds=s)


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(wn3history, "_cfg", lambda: {**CFG, "daily": {"from_day": "2026-12-25", "days": [0, 1], "until": "05:55", "tz": "America/New_York"}})
    monkeypatch.setattr(wn3history, "places", lambda: PTS)
    day = lambda url: datetime.strptime(re.search(r"/(\d{8})_00hr", url)[1], "%Y%m%d").replace(tzinfo=UTC)      # noqa: E731
    return Branch(), day


def test_a_run_still_being_posted_is_waited_for_and_missed_mornings_are_filled(live):
    b, day = live
    c = Clock(datetime(2026, 12, 27, 9, 45, tzinfo=UTC))

    def opener(url):
        if day(url).day == 27 and c.t < datetime(2026, 12, 27, 9, 48, tzinfo=UTC):
            raise FileNotFoundError(url)
        return store(day(url))
    assert wn3history.daily(9, b, opener, c, c.sleep, say=lambda s: None) == "DONE: every live morning is saved"
    assert sorted(b.files) == [f"new/202612{d}.{x}" for d in (25, 26, 27) for x in ("json", "npz")]
    assert read(b.files, "new/20261227")["high_p50_0"].shape == (5, 2) and b"09:48" in b.files["new/20261227.json"]
    assert wn3history.daily(9, b, lambda url: 1 / 0, c, c.sleep) == "DONE: every live morning is saved"


def test_waiting_ends_before_the_command_does_and_before_the_engine_starts(live):
    b, _ = live

    def never(url):
        raise FileNotFoundError(url)
    c = Clock(datetime(2026, 12, 25, 9, 45, tzinfo=UTC))
    assert wn3history.daily(9, b, never, c, c.sleep).startswith("AGAIN") and c.t < datetime(2026, 12, 25, 9, 54, tzinfo=UTC)
    c = Clock(datetime(2026, 12, 25, 10, 54, tzinfo=UTC))
    assert wn3history.daily(9, b, never, c, c.sleep).startswith("LATE") and not b.files


def test_a_file_with_odd_numbers_is_named_and_not_saved(live, monkeypatch):
    b, day = live

    def odd(run, cfg, pool):
        raise ValueError("temperatures from 1 to 2 K")
    monkeypatch.setattr(wn3history, "morning", odd)
    c = Clock(datetime(2026, 12, 25, 9, 45, tzinfo=UTC))
    assert wn3history.daily(9, b, lambda url: store(day(url)), c, c.sleep).startswith("STOPPED") and not b.files
