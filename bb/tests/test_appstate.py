"""bb.appstate: shift strip, Pause pushes 24 h, I'm tenting this season (level 2.5 seg 3)."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bb import appstate, cards, config

HERE = Path(__file__).resolve().parent
PAGE = HERE.parents[1] / "app" / "page.html"
PAGE_TAPS = json.loads((HERE / "fixtures" / "page_control_taps.json").read_text())
NOW = datetime(2026, 12, 21, 4, 45, tzinfo=timezone.utc)


def valid(taps):
    v, rejected = cards.sort_taps(taps)
    assert not rejected
    return v


def test_page_taps_give_state():
    st = appstate.state(valid(PAGE_TAPS), now=NOW)
    assert st["shifts"] == {"2026-12-20": "night", "2026-12-22": "day"}
    assert appstate.is_night_shift(st, "2026-12-20") and not appstate.is_night_shift(st, "2026-12-22")
    assert st["pushes_paused"] and st["paused_until_utc"] == "2026-12-22T04:40:04Z"
    assert st["tenting"] is False and st["tenting_source"] == "tap"


def test_pause_expires_and_resume():
    taps = valid(PAGE_TAPS)
    later = datetime(2026, 12, 22, 5, 0, tzinfo=timezone.utc)
    assert appstate.state(taps, now=later)["pushes_paused"] is False
    resume = {"tap_id": "pause-z", "kind": "pause_pushes", "value": False, "tapped_utc": "2026-12-21T04:44:00Z"}
    assert appstate.state(taps + [resume], now=NOW)["paused_until_utc"] is None


def test_defaults_without_taps():
    st = appstate.state([], now=NOW)
    assert st == {"as_of_utc": "2026-12-21T04:45:00Z", "shifts": {}, "shift_sources": {}, "paused_until_utc": None,
                  "pushes_paused": False, "tenting": True, "tenting_source": "default",
                  "grace_nights": [], "grace": {}}


@pytest.mark.parametrize("over,msg", [
    ({"shift": "evening"}, "shift must be"),
    ({"day": "20 Dec"}, "day must be"),
    ({"value": False}, "value must be true"),
    ({"nights": ["2026-12-20"]}, "shift tap must be"),
])
def test_bad_shift_taps(over, msg):
    t = {"tap_id": "s1", "kind": "shift", "value": True, "tapped_utc": "2026-12-21T04:40:00Z",
         "day": "2026-12-20", "shift": "night"} | over
    with pytest.raises(cards.Invalid, match=msg):
        cards.validate_tap(t)


def test_page_constants_match_config():
    c = config.load("kville")["controls"]
    m = re.search(r"const CONTROLS = \{ pauseHours: (\d+), stripDays: (\d+), stripStartHour: (\d+), tentingDefault: (true|false) \};",
                  PAGE.read_text())
    assert m, "CONTROLS not found in app/page.html"
    assert (int(m[1]), int(m[2]), int(m[3]), m[4] == "true") == (
        c["pause_hours"], c["strip_days"], c["strip_start_hour"], c["tenting_default"])


def test_cli(tmp_path, capsys):
    d = tmp_path / "taps"
    d.mkdir()
    for i, t in enumerate(PAGE_TAPS):
        (d / f"{i}.json").write_text(json.dumps(t))
    assert appstate.main(["--listing-dir", str(d), "--out", str(tmp_path / "s.json")]) == 0
    assert json.loads((tmp_path / "s.json").read_text())["shifts"]["2026-12-20"] == "night"
