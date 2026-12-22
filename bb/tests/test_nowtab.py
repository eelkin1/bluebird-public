"""Now tab: morning catch-up, WN3 footer line (level 2.5 seg 5)."""

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from bb import cards, config, ledger

PAGE = Path(__file__).resolve().parents[2] / "app" / "page.html"


def test_catchup_constants_match_config():
    kv = config.load("kville")
    m = re.search(r'const CATCHUP = \{ from: "([\d:]+)", until: "([\d:]+)", firstNight: "([\d-]+)", lastNight: "([\d-]+)" \};',
                  PAGE.read_text())
    assert m, "CATCHUP not found"
    first = kv["periods"]["black"]["start"][:10]
    last = (datetime.fromisoformat(kv["periods"]["white"]["end"]) - timedelta(days=1)).date().isoformat()
    assert (m[1], m[2], m[3], m[4]) == (kv["catchup"]["from_local"], kv["catchup"]["until_local"], first, last)


def test_catchup_grace_tap_from_page_files_as_called():
    t = {"tap_id": "grace-20270111130001-mrst", "kind": "grace", "value": True,
         "tapped_utc": "2027-01-11T13:00:01Z", "called_utc": "2027-01-11T06:30:00Z", "nights": ["2027-01-10"]}
    lines = ledger.call_lines([cards.validate_tap(t)], set())
    by_cp = {ln["checkpoint"]: ln["called"] for ln in lines}
    assert lines[0]["night"] == "2027-01-10" and any(by_cp.values())


def test_unknown_tap_is_a_check_not_an_outcome():
    t = cards.validate_tap({"tap_id": "unknown-1", "kind": "unknown", "value": True,
                            "tapped_utc": "2027-01-11T13:00:00Z", "nights": ["2027-01-10"]})
    lines = ledger.call_lines([t], set())
    assert lines == [{"kind": "outcome_check", "event": "kville_unknown", "night": "2027-01-10",
                      "tap_id": "unknown-1", "tapped_utc": "2027-01-11T13:00:00Z"}]
    with pytest.raises(cards.Invalid):
        cards.validate_tap(dict(t, called_utc="2027-01-11T06:00:00Z"))


def test_wn3_card():
    now = datetime(2027, 1, 11, 12, 30, tzinfo=timezone.utc)
    c = cards.wn3_card("2027-01-11T06:00:00Z", "wn3-fetch", now=now, version="abc")
    assert c["card_id"] == "ops/wn3/status" and c["stale_after_utc"] == "2027-01-11T14:30:00Z"
    assert c["payload"] == {"cycle_utc": "2027-01-11T06:00:00Z", "status": "ok"}
    with pytest.raises(cards.Invalid):
        cards.wn3_card("06Z", "wn3-fetch", now=now)


def test_page_has_catchup_and_wn3():
    text = PAGE.read_text()
    assert "renderCatchup(box)" in text   # the WN3 footer line left the page in step 1 F2 1.2
    assert 'kind: "unknown", value: true, tapped_utc: tapped_utc, nights: [night]' in text
    assert "setInterval(" in text


def test_dry_run_checkin_card_left_the_page_but_old_taps_still_file():
    """Step 1 F2 1.2: the dry-run check-in card was a build leftover and is gone; taps already saved still file."""
    text = PAGE.read_text()
    assert "renderDryCheckin" not in text and "DRYRUN" not in text
    t = cards.validate_tap({"tap_id": "catchup-20261223130001-ab12", "kind": "catchup_check", "value": True,
                            "tapped_utc": "2026-12-23T13:00:01Z", "nights": ["2026-12-22"]})
    assert ledger.call_lines([t], set()) == [{"kind": "outcome_check", "event": "kville_catchup_dryrun",
                                              "night": "2026-12-22", "tap_id": t["tap_id"],
                                              "tapped_utc": "2026-12-23T13:00:01Z"}]
    with pytest.raises(cards.Invalid):
        cards.validate_tap(dict(t, called_utc="2026-12-23T06:00:00Z"))
    valid, rejected = cards.sort_taps([t])
    assert valid == [t] and rejected == []
