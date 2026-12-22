"""bb.blendday: the Blend's whole-day snow chance and the trip-start re-test (N2). Offline, from the saved scores' data."""

import json
from pathlib import Path

import pytest

from bb import blendday as bd

ROOT = Path(__file__).resolve().parents[2]


def test_chance_from_the_bulletins_percentiles():
    inch = bd.IN_M
    assert bd.p_at_least({10: 0, 25: 0, 50: 0, 75: 0, 90: 0}, inch) == 0.0
    assert bd.p_at_least({10: 0, 25: 0, 50: inch, 75: 2 * inch, 90: 3 * inch}, inch) == pytest.approx(0.5)
    assert bd.p_at_least({q: 2 * inch for q in (10, 25, 50, 75, 90)}, inch) == 1.0


def test_the_four_starts():
    s = bd.starts({"gefs": 0.2, "ecmwf": 0.4}, 0.9, 0.5)
    assert s == pytest.approx({"today_floor": 0.6, "today_daily": 0.4, "ensembles": 0.3, "blend_daily": 0.5})
    assert bd.starts({"gefs": 0.2, "ecmwf": 0.4}, None, 0.5)["today_floor"] == pytest.approx(0.3)


def test_another_start_needs_both_winters_and_a_clear_interval():
    t = {"by_winter": {"a": {"x": 0.1, "live": 0.2}, "b": {"x": 0.1, "live": 0.2}}}
    assert bd.verdict(t, "x", "live", [-0.2, -0.01]) and not bd.verdict(t, "x", "live", [-0.2, 0.01])
    t["by_winter"]["b"]["x"] = 0.3
    assert not bd.verdict(t, "x", "live")


def test_the_report_is_what_the_data_scores(monkeypatch):
    monkeypatch.chdir(ROOT)
    s = bd.score()
    assert s == json.loads((ROOT / "data/blendday/score.json").read_text())
    assert (ROOT / "reports/blendday.md").read_text() == bd.report(s)
    assert s["days_1_2"]["n"] == 968 and "Better than live by the rule: none." in bd.report(s)
