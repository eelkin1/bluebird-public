"""bb.readings and the reading tap (R9 reading box)."""

import json
import re
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from bb import cards, config, ledger, readings

PAGE = Path(__file__).resolve().parents[2] / "app" / "page.html"


def tap(**over):
    t = {"tap_id": "reading-20261221t023000z-ab12", "kind": "reading", "value": True,
         "tapped_utc": "2026-12-21T02:31:00Z", "read_utc": "2026-12-21T02:30:00Z",
         "app_f": 34, "location": "27708"}
    t.update(over)
    return t


def utc(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


# ----- validation --------------------------------------------------------------------------
def test_valid_reading_tap():
    assert cards.validate_tap(tap())["app_f"] == 34


@pytest.mark.parametrize("over,msg", [
    ({"app_f": 34.5}, "whole number"),
    ({"app_f": True}, "whole number"),
    ({"app_f": "34"}, "whole number"),
    ({"location": "boston"}, "location"),
    ({"value": False}, "value must be true"),
    ({"read_utc": "2026-12-21T02:40:00Z"}, "after the tap"),
    ({"read_utc": "2026-12-21 02:30"}, "read_utc"),
    ({"nights": ["2026-12-20"]}, "reading tap must be"),
])
def test_bad_reading_taps(over, msg):
    with pytest.raises(cards.Invalid, match=msg):
        cards.validate_tap(tap(**over))


def test_missing_field_rejected():
    t = tap()
    del t["location"]
    with pytest.raises(cards.Invalid):
        cards.validate_tap(t)


def test_grace_tap_cannot_carry_reading_fields():
    with pytest.raises(cards.Invalid):
        cards.validate_tap({"tap_id": "g1", "kind": "grace", "value": True,
                            "tapped_utc": "2026-12-21T02:31:00Z", "app_f": 30})


def test_locations_match_config():
    assert list(cards.READING_LOCATIONS) == config.load("kville")["readings"]["locations"]


# ----- tagging (Eastern time, window 21:00-02:00, prompts 21:30 and 23:30) -------------------
@pytest.mark.parametrize("t,night,in_window,tg,prompt", [
    ("2026-12-21T02:30:00Z", "2026-12-20", True, "prompted", "21:30"),      # 21:30 EST
    ("2026-12-21T04:25:00Z", "2026-12-20", True, "prompted", "23:30"),      # 23:25
    ("2026-12-21T03:10:00Z", "2026-12-20", True, "spontaneous", None),      # 22:10
    ("2026-12-21T06:30:00Z", "2026-12-20", True, "spontaneous", None),      # 01:30 next morning
    ("2026-12-21T07:30:00Z", "2026-12-20", False, "spontaneous", None),     # 02:30, after window
    ("2026-12-21T01:00:00Z", "2026-12-20", False, "spontaneous", None),     # 20:00, before window
    ("2026-12-21T02:00:00Z", "2026-12-20", True, "prompted", "21:30"),      # 21:00 edge
    ("2027-03-15T01:30:00Z", "2027-03-14", True, "prompted", "21:30"),      # 21:30 EDT after DST
])
def test_tag(t, night, in_window, tg, prompt):
    got = readings.tag(utc(t))
    assert (got["night"], got["in_window"], got["tag"], got["prompt"]) == (night, in_window, tg, prompt)


# ----- records and ingest ------------------------------------------------------------------
def test_record_si_and_context_pending():
    r = readings.record(tap(), "r1")
    assert r["temp_k"] == pytest.approx((34 - 32) * 5 / 9 + 273.15, abs=1e-3)
    assert r["app_f"] == 34 and r["context_status"] == "pending"
    assert set(r["context"]) == set(readings.CONTEXT_FIELDS) and not any(r["context"].values())


def test_implausible_value_rejected():
    with pytest.raises(readings.Invalid, match="typo"):
        readings.record(tap(app_f=340), "r1")


def test_ingest_idempotent_and_run_unique(tmp_path):
    listing = [tap(), tap(tap_id="reading-2", read_utc="2026-12-21T04:30:00Z", tapped_utc="2026-12-21T04:30:30Z", app_f=31),
               tap(tap_id="bad", app_f=999), {"tap_id": "t1", "kind": "test", "value": True, "tapped_utc": "2026-12-21T02:00:00Z"}]
    res = readings.ingest(listing, "run-a", tmp_path)
    assert res["new"] == 2 and len(res["rejected"]) == 1
    assert res["files"] == [str(tmp_path / "2026/12/20/run-a.jsonl")]
    again = readings.ingest(listing, "run-b", tmp_path)
    assert again["new"] == 0 and not (tmp_path / "2026/12/20/run-b.jsonl").exists()
    rs = readings.for_night(date(2026, 12, 20), tmp_path)
    assert [r["tag"] for r in rs] == ["prompted", "prompted"]


def test_for_night_feeds_ledger_phys(tmp_path):
    listing = [tap(app_f=33), tap(tap_id="reading-2", read_utc="2026-12-21T04:30:00Z",
                                 tapped_utc="2026-12-21T04:30:30Z", app_f=31)]
    readings.ingest(listing, "run-a", tmp_path)
    lines = ledger.phys_lines(date(2026, 12, 20), readings.for_night(date(2026, 12, 20), tmp_path), "readings")
    assert lines and all(ln["evidence"] == "readings" for ln in lines)


def test_cli_ingest(tmp_path, capsys):
    folder = tmp_path / "taps"
    folder.mkdir()
    (folder / "a.json").write_text(json.dumps(tap()))
    assert readings.main(["ingest", "--run", "r1", "--listing-dir", str(folder), "--root", str(tmp_path / "out")]) == 0
    assert json.loads(capsys.readouterr().out)["new"] == 1


# ----- the page's reading box --------------------------------------------------------------
def test_page_reading_box_writes_the_contract():
    text = PAGE.read_text()
    assert 'id="reading-box"' in text
    m = re.search(r'kind: "reading", value: true, tapped_utc: \w+, read_utc: \w+, app_f: \w+, location: \w+', text)
    assert m, "reading write not found"
    opts = re.findall(r'<option value="([^"]+)"', text[text.index('id="reading-location"'):])
    assert opts[:len(cards.READING_LOCATIONS)] == list(cards.READING_LOCATIONS)


def test_page_kville_tab_reads_code_words():
    text = PAGE.read_text()
    for field in ("p.word", "p.event_line", "p.why", "p.learning", "display_pct", "kville/track/record"):
        assert field in text
    assert 'id: "kville-panel"' in text and 'id="season-box"' in text   # RD: the panel is built in script
