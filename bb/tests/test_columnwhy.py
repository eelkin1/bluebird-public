"""V1 The Column: the "what will fall and why" line is written by code from the column itself."""
import datetime as dt
import re

from bb import column, columnwhy

T = dt.datetime(2026, 12, 20, 12, tzinfo=dt.timezone.utc)
LEVELS = [1000, 975, 950, 925, 900, 875, 850, 825, 800, 775, 750, 700, 650, 600, 550, 500, 400, 300]


def _col(temps_c, flags, cloud_top_hpa=None, ground_m=200.0, cover=None):
    """A column from per-level air temperatures (°C), saturated in cloud, with 2 m at the ground."""
    prof = []
    z = ground_m
    for i, (p, tc) in enumerate(zip(LEVELS, temps_c)):
        if i:
            z += 29.3 * (tc + 273.15) * __import__("math").log(LEVELS[i - 1] / p)
        wet = cloud_top_hpa is not None and p >= cloud_top_hpa
        t = tc + 273.15
        prof.append({"z_m": round(z, 1), "level": "2 m" if i == 0 else f"{p} hPa", "pres_pa": p * 100.0,
                     "t_k": t, "td_k": t - (0.2 if wet else 8.0),
                     "cloud": 2e-4 if wet else 0.0, "snow": 1e-4 if wet else 0.0, "rain": 0.0})
        if cover is not None and i:
            prof[-1]["cover"] = cover.get(p, 0.0)
    return column.column_frame(prof, flags, 1e-3 if any(flags.values()) else 0.0, T, 0, 12200)


def _starts(line, kind):
    """The line leads with the type, then HRRR's intensity word, then the reason."""
    return re.match(re.escape(kind) + r"(, [^:]+)?: ", line) is not None


NUM = re.compile(r"-?\d[\d,]*(?:\.\d+)?\s?(?:°F|ft)")


def _numbers_are_rendered(why):
    for s in [why["line"]] + why["steps"]:
        for n in re.findall(r"\d+", s):
            assert NUM.search(s), s       # every number carries its unit, rendered by bb.units


def test_snow_all_cold():
    c = _col([-4, -5, -6, -7, -8, -9, -10, -11, -12, -13, -14, -16, -19, -22, -26, -30, -40, -50],
             {"csnow": 1}, cloud_top_hpa=500)
    w = c["why"]
    assert w["falls"] == "snow"
    assert _starts(w["line"], "Snow") and "below freezing all the way down" in w["line"]
    assert w["cloud_layers"] and w["cloud_layers"][0]["base_m"] == 0.0
    assert w["doubt"] == ""
    _numbers_are_rendered(w)


def test_sleet_names_the_warm_layer_and_the_refreeze_depth():
    c = _col([-6, -6, -5, -4, -2, 2, 4, 3, 1, -2, -4, -8, -12, -16, -20, -25, -35, -48],
             {"cicep": 1}, cloud_top_hpa=500)
    w = c["why"]
    assert _starts(w["line"], "Sleet") and "snow melts in a warm layer" in w["line"]
    assert "refreezes into ice pellets" in w["line"] and "ft" in w["line"] and "°F" in w["line"]
    assert any(s.startswith("Warm layer") for s in w["steps"])
    _numbers_are_rendered(w)


def test_freezing_rain_says_the_cold_layer_is_too_shallow():
    c = _col([-2, 3, 5, 6, 5, 4, 3, 1, -1, -3, -5, -8, -12, -16, -20, -25, -35, -48],
             {"cfrzr": 1}, cloud_top_hpa=500)
    w = c["why"]
    assert _starts(w["line"], "Freezing rain") and "too shallow" in w["line"] and "freeze on contact" in w["line"]


def test_rain_gives_the_melting_line():
    c = _col([6, 5, 4, 3, 2, 1, 0.5, -1, -2, -3, -5, -8, -12, -16, -20, -25, -35, -48],
             {"crain": 1}, cloud_top_hpa=500)
    assert _starts(c["why"]["line"], "Rain") and "melts once it falls below" in c["why"]["line"]
    assert "warm enough to melt" in c["why"]["line"] and "air turns above freezing" not in c["why"]["line"]


def test_nothing_falling_with_and_without_cloud():
    temps = [-4, -5, -6, -7, -8, -9, -10, -11, -12, -13, -14, -16, -19, -22, -26, -30, -40, -50]
    assert _col(temps, {}, cover={})["why"]["line"] == "Nothing falling: HRRR has no cloud over the spot this hour."
    unknown = _col(temps, {})                                            # HRRR's cover couldn't be read: never "no cloud"
    assert "thin cloud wasn't looked at" in unknown["why"]["line"]
    cloudy = _col([-4, -5, -6, -7, -8, -9, -10, -11, -12, -13, -14, -16, -19, -22, -26, -30, -40, -50], {},
                  cloud_top_hpa=850)
    assert cloudy["why"]["line"].startswith("Nothing falling: there's cloud from 0 ft to")


def test_disagreement_is_stated():
    # HRRR calls rain at the ground, but its column is below freezing throughout
    c = _col([-4, -5, -6, -7, -8, -9, -10, -11, -12, -13, -14, -16, -19, -22, -26, -30, -40, -50],
             {"crain": 1}, cloud_top_hpa=500)
    assert c["type_agrees"] is False
    assert c["why"]["doubt"].startswith("Not certain: HRRR's own temperatures over the spot also fit")


def test_incomplete_column():
    assert columnwhy.explain({"diagnosis": {"gap": "profile incomplete"}, "profile": [], "ground_type": "snow"})["line"] \
        .startswith("No explanation this hour")


def test_two_types_at_once_lead_with_both():
    c = _col([-2, 3, 5, 6, 5, 4, 3, 1, -1, -3, -5, -8, -12, -16, -20, -25, -35, -48],
             {"cfrzr": 1, "csnow": 1}, cloud_top_hpa=500)
    assert c["why"]["falls"] == "freezing rain and snow"
    assert _starts(c["why"]["line"], "Freezing rain and snow") and "snow melts in a warm layer" in c["why"]["line"]


COLD_UP = [-8, -12, -16, -20, -25, -35, -48]       # 750 hPa and up


def test_snow_under_a_weak_warm_layer_aloft_says_aloft_not_at_the_ground():
    c = _col([-3, -3, -2.5, -1, 0.5, 0.8, 0.3, -1, -2, -3, -5] + COLD_UP, {"csnow": 1}, cloud_top_hpa=500)
    line = c["why"]["line"]
    assert _starts(line, "Snow") and "weak warm layer" in line and "too weak to melt" in line, line
    assert "last" not in line and "lowest" not in line, line            # the warm layer is aloft, not at the ground
    _numbers_are_rendered(c["why"])


def test_snow_and_rain_has_its_own_sentence():
    c = _col([1.7, 1.0, 0.4, -1, -2, -3, -4, -5, -6, -7, -8] + COLD_UP, {"crain": 1, "csnow": 1}, cloud_top_hpa=500)
    line = c["why"]["line"]
    assert "melt some flakes but not all" in line and "too shallow" not in line, line


def test_freezing_rain_under_deep_barely_cold_air_says_not_cold_enough():
    c = _col([-1, -0.5, -1, -0.8, -0.5, 3, 5, 4, 2, -1, -3] + COLD_UP, {"cfrzr": 1}, cloud_top_hpa=500)
    line = c["why"]["line"]
    assert _starts(line, "Freezing rain") and "not cold enough" in line and "too shallow" not in line, line


def test_freezing_rain_and_sleet_explains_both():
    c = _col([-1, -0.5, -1, -0.8, -0.5, 3, 5, 4, 2, -1, -3] + COLD_UP, {"cfrzr": 1, "cicep": 1}, cloud_top_hpa=500)
    line = c["why"]["line"]
    assert "on the edge" in line and "ice pellets" in line and "freeze on contact" in line, line


def test_a_rate_that_rounds_to_nothing_says_flurries_at_most():
    c = _col([-4, -5, -6, -7, -8, -9, -10, -11, -12, -13, -14, -16, -19, -22, -26, -30, -40, -50],
             {"csnow": 1}, cloud_top_hpa=500)
    c["prate_mm_h"] = 0.0
    w = columnwhy.explain(c)
    assert w["intensity"].startswith("very light") and w["line"].startswith("Snow, very light (flurries at most): "), w["line"]


def test_doubt_names_both_diagnoses_when_they_differ():
    c = _col([-4, -5, -6, -7, -8, -9, -10, -11, -12, -13, -14, -16, -19, -22, -26, -30, -40, -50],
             {"crain": 1}, cloud_top_hpa=500)
    assert c["why"]["doubt"] == "Not certain: HRRR's own temperatures over the spot also fit snow."


def test_period_line_says_what_falls_when_in_local_time():
    def fr(h, falls, word=""):
        return {"valid_utc": f"2026-12-19T{h:02d}:00Z", "column": {"why": {"falls": falls, "intensity": word}}}
    frames = [fr(h, "none") for h in range(0, 12)]
    frames[0] = fr(0, "snow", "very light")
    frames[7] = fr(7, "snow", "very light")
    line = columnwhy.period(frames, "America/New_York")
    assert line == "Snow around 7 pm and 2 am EST, very light; nothing else in these 12 hours (HRRR)."
    frames[1] = fr(1, "snow", "light")
    assert columnwhy.period(frames, "America/New_York").startswith("Snow 7 pm to 8 pm and 2 am EST, very light to light")
    assert columnwhy.period([fr(0, "none")], "America/New_York").startswith("Nothing falling")



def test_sleet_and_snow_says_some_flakes_get_through():
    c = _col([-1, -0.5, -1, -0.8, -0.5, 1.0, 1.2, 0.5, -1, -3, -5] + COLD_UP, {"cicep": 1, "csnow": 1}, cloud_top_hpa=500)
    line = c["why"]["line"]
    assert _starts(line, "Sleet and snow") and "ice pellets" in line and "the rest stay snow" in line, line


CLEAR = [-4, -5, -6, -7, -8, -9, -10, -11, -12, -13, -14, -16, -19, -22, -26, -30, -40, -50]


def test_thin_high_cloud_with_no_weight_is_said_not_missed():
    w = _col(CLEAR, {}, cover={400: 1.0, 300: 0.5})["why"]
    assert w["line"].startswith("Nothing falling: thin cloud from ") and "covering about 100% of the sky" in w["line"]
    assert w["cloud_layers"] == [] and len(w["thin_layers"]) == 1 and w["thin_layers"][0]["base_m"] > 6000
    assert w["steps"][0].startswith("Thin cloud from ") and "No cloud drawn over the spot" not in w["steps"]


def test_a_trace_of_cover_is_no_cloud():
    assert _col(CLEAR, {}, cover={400: 0.05})["why"]["line"] == "Nothing falling: HRRR has no cloud over the spot this hour."


def test_cover_at_the_edge_of_a_drawn_cloud_is_not_a_second_layer():
    w = _col(CLEAR, {}, cloud_top_hpa=850, cover={850: 1.0, 825: 0.6, 400: 0.8})["why"]
    assert w["line"].startswith("Nothing falling: there's cloud from") and len(w["thin_layers"]) == 1
    assert w["thin_layers"][0]["cover"] == 0.8


def test_low_cover_is_called_thin_or_patchy():
    assert "thin or patchy cloud" in _col(CLEAR, {}, cover={850: 0.4})["why"]["line"]


def test_dry_air_above_freezing_is_not_called_below_freezing():
    """A wet-bulb below freezing under air a few degrees above it: the list must not contradict its own ground."""
    steps = _col([2.0] + [-1.0 - 2 * i for i in range(17)], {})["why"]["steps"]
    assert steps[-1] == "Ground 36°F" and not any(s.startswith("Below freezing from the ground") for s in steps)
    assert any("above freezing" in s for s in steps)
