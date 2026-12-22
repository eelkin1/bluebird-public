""""""

import json
import re

from bb import config, schemalite, triage

BUNDLE = """# What Owner saw on 2026-12-22
## Pushes
- 2026-12-22T21:25:00Z [sent] FORECAST: Dry run. Grace before the night shift: likely (60%).
## Briefings
Don't plan for it: an inch of snow at the Raleigh-Durham airport is almost no chance (3%).
Decide by 7 am Thursday.
"""


def finding(**kw):
    f = {"product": "briefing", "rule": "B-1", "severity": "flaw", "needs_owner": True,
         "problem": "Answers an inch at the airport, not snow in Durham.",
         "evidence": "an inch of snow at the Raleigh-Durham airport",
         "fix": "Give the chance of any snow in Durham beside the inch number.", "where": "cases/x/briefing.md", "slot": None}
    f.update(kw)
    return f


def review(*fs, **kw):
    r = {"day": "2026-12-22", "run": "t20261222T174700Z", "intent_version": "1", "reviewer": "smart-reviewer v1",
         "clean": not fs, "findings": list(fs), "could_not_check": []}
    r.update(kw)
    return r


def test_example_in_the_instructions_is_valid():
    text = (config.ROOT / "evals/watcher/reviewer.md").read_text()
    ex = json.loads(re.search(r"```json\n(.*?)```", text, re.S).group(1))
    assert schemalite.check(ex, schemalite.load("review.v1.json")) == []
    ok, bad = triage.check_review(ex, BUNDLE)
    assert bad == [] and len(ok) == 1


def test_schema_enums_match_code():
    d = schemalite.load("review.v1.json")["$defs"]["finding"]["properties"]
    assert tuple(d["product"]["enum"]) == triage.REVIEW_PRODUCTS
    assert tuple(d["severity"]["enum"]) == triage.REVIEW_SEVERITIES


def test_each_rejection_reason():
    cases = {
        "not in the intent pack": finding(rule="B-99"),
        "word for word": finding(evidence="an inch of snow at RDU"),
        "contains a figure": finding(fix="Say 12% for any snow."),
        "needs where": finding(evidence="missing: the 4:22 pm outlook push", where=""),
        "product": finding(product="email"),
        "needs_owner": finding(needs_owner="maybe"),
        "severity": finding(severity="major"),
    }
    ok, bad = triage.check_review(review(*cases.values()), BUNDLE)
    assert ok == [] and len(bad) == len(cases)
    for (want, _), b in zip(cases.items(), bad):
        assert any(want in r for r in b["reasons"]), (want, b["reasons"])


def test_fix_may_name_times_and_rule_ids_but_no_figures():
    for fix in ("Add the time zone to 7 am Thursday.", "Follow G-3: put the number beside the word."):
        assert triage.check_review(review(finding(fix=fix)), BUNDLE)[1] == []
    for fix in ("Lower it by 5 points.", "Say 31 °F.", "Use 2 inches.", "Say about 4 in 10.", "Show 0.5 deg"):
        assert triage.check_review(review(finding(fix=fix)), BUNDLE)[1], fix


def test_quotes_match_across_line_breaks_and_curly_quotes_and_missing_needs_where():
    ok, bad = triage.check_review(review(
        finding(evidence="almost  no chance (3%).\nDecide by 7 am Thursday.", rule="G-4", fix="Name the time zone."),
        finding(evidence="Don’t plan for it", rule="B-4", fix="Tie the advice to a plan of his."),
        finding(evidence="missing: the 4:22 pm outlook push", where="ops/runs/dispatch/a20261222T212200Z.json",
                rule="G-1", product="run", severity="failure", fix="Find why the run sent nothing.")), BUNDLE)
    assert bad == [] and len(ok) == 3


def test_kville_safety_always_goes_to_owner():
    ok, _ = triage.check_review(review(finding(product="flip_push", rule="K-1", needs_owner=False,
                                               evidence="FORECAST: Dry run. Grace before", fix="Check the label.")), BUNDLE)
    assert ok[0]["needs_owner"] is True


def test_a_broken_file_rejects_everything():
    r = review(finding())
    del r["day"]
    ok, bad = triage.check_review(r, BUNDLE)
    assert ok == [] and "review file" in bad[0]["reasons"][0]
    assert triage.check_review({"findings": []}, BUNDLE)[1]


def test_clean_day_passes():
    assert triage.check_review(review(), BUNDLE) == ([], [])


def test_cli_check_review_and_sort(tmp_path, monkeypatch, capsys):
    from bb.tests.test_triage_expected import Refs
    b, rv = tmp_path / "b.md", tmp_path / "r.json"
    b.write_text(BUNDLE)
    rv.write_text(json.dumps(review(finding(bin="his"), finding(rule="Z-1"))))
    assert triage.main(["check-review", "--review", str(rv), "--bundle", str(b)]) == 1
    assert "1 findings stand, 1 rejected" in capsys.readouterr().out
    monkeypatch.setattr(triage, "GitRefs", lambda: Refs({}))
    st = tmp_path / "state"
    args = ["sort", "--state", str(st), "--run", "t20261222T174700Z", "--now", "2026-12-22T17:47:00Z", "--no-fetch",
            "--reviewer", str(rv)]
    assert triage.main(args) == 2                                        # the bundle is required
    assert triage.main(args + ["--bundle", str(b)]) == 0
    rep = json.loads((st / "reports" / "t20261222T174700Z.json").read_text())
    assert len(rep["review_rejected"]) == 1
    assert any(f["run"] == "review:briefing" and f["label"] == "ask_owner" for f in rep["fix_batch"])
