"""Golden nights (addendum 6, R10): the five frozen past nights, scored from committed data.

This freezes the outcome table so any change to the data, the paths or the call model shows
up here. It does not assert the bands: three nights miss them, recorded in
`reports/callmodel_2.4.md` (done-when PARTIAL, R3). Never edit these numbers to pass.
"""

import pytest

from bb import golden

FROZEN = {  # night: (Number A out of sample, Number B, dominant path, band misses)
    "2025-01-19": (0.851, 0.128, "cold", 0),
    "2026-01-23": (0.578, 0.293, "nws", 1),
    "2026-01-24": (1.0, 0.0, "cold", 0),
    "2026-02-04": (0.733, 0.132, "nws", 1),
    "2025-01-13": (0.609, 0.224, "cold", 1),
    "2026-02-18": (0.003, 0.0, "cold", 0),
}


@pytest.fixture(scope="module")
def res():
    return golden.run()


def test_golden_outcomes_are_frozen(res):
    for night, (a, b, dom, misses) in FROZEN.items():
        oos = res["nights"][night]["out_of_sample"]
        assert oos["number_a"] == pytest.approx(a, abs=0.002), night
        assert oos["number_b"] == pytest.approx(b, abs=0.002), night
        assert oos["dominant"] == dom, night
        assert len(res["nights"][night]["misses"]) == misses, night


def test_each_golden_fold_leaves_its_spell_out(res):
    for night, v in res["nights"].items():
        assert v["left_out_nights"] >= (0 if v["decided_1622"] else 1), night


def test_band_checker():
    assert golden.check({"a_min": 0.6}, {"number_a": 0.5, "number_b": 0, "dominant": "cold"}) == ["A 0.5 < 0.6"]
    assert golden.check({"a_max": 0.3, "dominant": "ice"}, {"number_a": 0.2, "number_b": 0, "dominant": "ice"}) == []
