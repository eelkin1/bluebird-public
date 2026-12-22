"""The page's grace tap, "Nothing announced yet", and their ledger lines (level 2.5 seg 2)."""

import json
import re
from pathlib import Path

import pytest

from bb import cards, ledger

HERE = Path(__file__).resolve().parent
PAGE = HERE.parents[1] / "app" / "page.html"
PAGE_TAPS = json.loads((HERE / "fixtures" / "page_grace_taps.json").read_text())


def grace(**over):
    t = {"tap_id": "g1", "kind": "grace", "value": True, "tapped_utc": "2026-12-21T04:40:00Z",
         "called_utc": "2026-12-21T04:15:00Z", "nights": ["2026-12-20"]}
    t.update(over)
    return t


def test_page_taps_validate():
    valid, rejected = cards.sort_taps(PAGE_TAPS)
    assert not rejected and {t["kind"] for t in valid} == {"grace", "not_yet"}


@pytest.mark.parametrize("over,msg", [
    ({"called_utc": "2026-12-21T05:00:00Z"}, "after the tap"),
    ({"until_utc": "2026-12-21T04:00:00Z"}, "until_utc must be after"),
    ({"reason": "rain"}, "reason"),
    ({"nights": []}, "nights"),
])
def test_bad_grace_taps(over, msg):
    with pytest.raises(cards.Invalid, match=msg):
        cards.validate_tap(grace(**over))


def test_not_yet_carries_no_grace_fields():
    with pytest.raises(cards.Invalid):
        cards.validate_tap({"tap_id": "n1", "kind": "not_yet", "value": True,
                            "tapped_utc": "2026-12-21T04:40:00Z", "called_utc": "2026-12-21T04:40:00Z"})


def test_page_taps_to_ledger_lines():
    valid, _ = cards.sort_taps(PAGE_TAPS)
    lines = ledger.call_lines(valid, set())
    checks = [ln for ln in lines if ln["kind"] == "outcome_check"]
    assert len(checks) == 1 and checks[0]["night"] == "2026-12-20"
    yes = [ln for ln in lines if ln["kind"] == "outcome_call" and ln["called"]]
    assert {ln["night"] for ln in yes} >= {"2026-12-20"}
    assert all(ln["weather"] is True and ln["time_source"] == "called_utc" for ln in yes)
    # idempotent: the same taps again give nothing new
    seen = {ln["tap_id"] for ln in lines}
    assert ledger.call_lines(valid, seen) == []


def test_latest_tap_wins_per_night():
    valid, _ = cards.sort_taps(PAGE_TAPS)
    latest = ledger.latest_calls(ledger.call_lines(valid, set()))
    tonight = [ln for ln in latest if ln["night"] == "2026-12-20"]
    # the corrective "No grace" was tapped last (same second, later tap_id order is not relied
    # on: both orders are tested below)
    assert len({ln["checkpoint"] for ln in tonight}) == len(tonight)


def test_latest_calls_correction_order():
    yes = grace(tap_id="a", tapped_utc="2026-12-21T04:40:00Z")
    no = grace(tap_id="b", value=False, tapped_utc="2026-12-21T04:45:00Z", called_utc=None)
    no.pop("called_utc")
    for order in ([yes, no], [no, yes]):
        latest = ledger.latest_calls(ledger.call_lines(order, set()))
        assert latest and not any(ln["called"] for ln in latest)


def test_page_grace_writes_contract_fields():
    text = PAGE.read_text()
    assert 'kind: "grace", value: true, tapped_utc: tapped_utc, called_utc: iso(called), nights: nights' in text
    assert 'kind: "not_yet", value: true, tapped_utc: tapped_utc' in text
    reasons = re.findall(r'<option value="([a-z_]*)"', text[text.index('id="grace-reason"'):text.index("</select>", text.index('id="grace-reason"'))])
    assert all(r in cards.GRACE_REASONS for r in reasons if r)
