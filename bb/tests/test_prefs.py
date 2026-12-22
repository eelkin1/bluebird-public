"""The preference survey (Plan E14) and bb.prefs."""

import json
import re
from pathlib import Path

import pytest
import yaml

from bb import cards, config, prefs

HERE = Path(__file__).resolve().parent
PAGE = HERE.parents[1] / "app" / "page.html"
# written by the real page in a headless browser (one answer per question)
PAGE_TAPS = json.loads((HERE / "fixtures" / "page_survey_taps.json").read_text())


def test_page_survey_equals_config():
    m = re.search(r"const SURVEY = (\{.*?\});\n", PAGE.read_text())
    assert m and json.loads(m[1]) == config.load("survey")


def test_page_survey_tap_to_preferences(tmp_path):
    valid, rejected = cards.sort_taps(PAGE_TAPS)
    assert not rejected
    tap, p = prefs.latest(valid)
    assert p["act_at"]["drive"] == 0.1 and p["act_at"]["flight"] == 0.25
    assert p["kville"] == {"swap_margin_points": 30, "home_if_called_by": "00:00"}
    out = tmp_path / "preferences.yaml"
    d = tmp_path / "taps"
    d.mkdir()
    (d / "s.json").write_text(json.dumps(PAGE_TAPS[0]))
    assert prefs.main(["--listing-dir", str(d), "--out", str(out)]) == 0
    assert yaml.safe_load(out.read_text()) == p


def test_incomplete_or_off_menu_answers_rejected():
    a = PAGE_TAPS[0]["answers"]
    with pytest.raises(prefs.Invalid):
        prefs.check({**a, "act_at": {k: v for k, v in a["act_at"].items() if k != "trip"}})
    with pytest.raises(prefs.Invalid):
        prefs.check({**a, "swap_margin": 15})
    with pytest.raises(prefs.Invalid):
        prefs.check({**a, "act_at": {**a["act_at"], "drive": 0.33}})


def test_latest_valid_survey_wins():
    old = dict(PAGE_TAPS[0], tap_id="s-old", tapped_utc="2026-12-01T10:00:00Z")
    bad = dict(PAGE_TAPS[0], tap_id="s-bad", tapped_utc="2026-12-02T10:00:00Z", answers={"act_at": {}})
    tap, _ = prefs.latest([cards.validate_tap(t) for t in (old, bad, PAGE_TAPS[0])])
    assert tap["tap_id"] == PAGE_TAPS[0]["tap_id"]


def test_no_survey():
    assert prefs.latest([]) is None
