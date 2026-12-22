"""The intended-difference card (step 2 L1): numbers and pushes before and after, in plain words."""

from bb import kvdiff


def case(p, push="K-ville tonight: 31%"):
    return {"pushes": [push], "files": {"out/grace.json": {"nights": [{"night": "2027-01-11", "number_a": p}]}}}


def test_identical_says_so():
    rows = kvdiff.table({"a": case(0.31)}, {"a": case(0.31)})
    assert not rows[0]["changed"]
    assert "No difference" in kvdiff.card_text(rows)


def test_a_changed_number_and_push_are_shown_before_and_after():
    rows = kvdiff.table({"a": case(0.31), "b": case(0.5)}, {"a": case(0.27, "K-ville tonight: 27%"), "b": case(0.5)})
    t = kvdiff.card_text(rows, "The TWC correction.")
    assert "1 of 2 recorded K-ville evenings change" in t
    assert "night of 2027-01-11: 31% before, 27% after" in t
    assert "push before: K-ville tonight: 31%" in t and "push after: K-ville tonight: 27%" in t
    assert t.splitlines()[2] == "The TWC correction."


def test_wording_only_change_counts_other_fields():
    a = case(0.31)
    b = case(0.31)
    b["files"]["out/cards_batch.json"] = {"writes": [{"x": 1}]}
    rows = kvdiff.table({"a": a}, {"a": b})
    assert rows[0]["changed"] and rows[0]["nights"] == [] and rows[0]["other_fields"] >= 1
