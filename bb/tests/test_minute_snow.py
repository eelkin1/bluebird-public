"""The snow ground check: which look would have buzzed, and whether the airport got wet. No network."""
import datetime as dt

from bb import config
from bb import minutesnow as S

T0 = dt.datetime(2026, 1, 10, 12, tzinfo=dt.timezone.utc)
E = int(T0.timestamp())


def window(kind="snow", r1=0.6, wet_at=40, dew=3.0, minutes=True, already=False, i=0):
    look = {"t": E + 1800, "p60": 0.8, "mid": 30, "lo": 10, "hi": 60, "r1": r1, "kind": kind}
    mins = {E + 60 * m: (wet_at is not None and m >= 30 + wet_at) or (already and m == 28) for m in range(0, 360)} if minutes else {}
    return {"id": f"w{i}", "start": T0.isoformat(), "airports": ["BOS"], "looks": {"BOS": [look]}, "wet": {"BOS": [[E + 1860, True]]},
            "ground": {"BOS": {"minutes": mins, "metar": [[E, False, dew]]}}}


def ask(w, rate=0.25, spread=None):
    return S.judge(w, "BOS", rate, spread, config.load("minute"))


def test_only_a_snow_look_past_the_line_buzzes():
    assert ask(window())["came_min"] == 40
    assert ask(window(kind="rain")) is None and ask(window(), rate=1.0) is None
    assert ask(window(), spread=2.0) is None and ask(window(), spread=4.0)["came_min"] == 40


def test_the_ground_decides_not_the_radar():
    dry = ask(window(wet_at=None))
    assert dry["came_min"] is None and dry["radar_min"] == 1
    assert ask(window(already=True))["already"] is True
    assert ask(window(minutes=False)) == {"t": E + 1800, "missing": True}


def test_a_line_needs_enough_buzzes_storms_and_hits():
    c = config.load("minute")
    good = [S.table([window(i=i) for i in range(10)], r, None, c) for r in (0.25, 0.5)]
    assert good[0]["buzzes"] == 10 and good[0]["within_hour"] == 1.0 and S.choose(good)["rate"] == 0.25        # a tie goes to the simpler line
    assert S.choose([S.table([window(i=i) for i in range(4)], 0.25, None, c)]) is None
    late = S.table([window(i=i, wet_at=40 if i < 6 else 90) for i in range(10)], 0.25, None, c)
    assert late["within_hour"] == 0.6 and late["never"] == 0 and S.choose([late]) is None
