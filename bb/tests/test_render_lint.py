"""Level 3.2 segment 6: bb render, bb lint, bb lint --quick. Holds the level's third done-when
item: an untraced number is rejected."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from bb import config, lint, output, refs, render, units
from bb.runmeta import RunMeta

CASE, RUN = "c1", "r20270114T120000Z"


@pytest.fixture
def case(tmp_path, monkeypatch):
    from bb import case as bbcase
    monkeypatch.setattr(bbcase, "cases_root", lambda root=None: tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path.parent)
    rdir = tmp_path / CASE / "runs" / RUN
    rdir.mkdir(parents=True)
    (rdir / "baseline.json").write_text(json.dumps({"events": [{"event": "E1", "p_base": 0.351}]}))
    (rdir / "assembled.json").write_text(json.dumps({"events": [{"event": "E1", "p_team": 0.452,
                                                                   "p_base": 0.351}]}))
    m = rdir / "memos" / "r2"
    m.mkdir(parents=True)
    (m / "red-team.json").write_text(json.dumps({"events": [{"id": "E1", "judgment": {"p": 0.30, "label": "[judgment]"}}]}))

    def save(command, data):
        rec = output.Record(command, "test", datetime(2027, 1, 14, tzinfo=timezone.utc), data,
                            RunMeta.__new__(RunMeta))
        rec.run = type("R", (), {"to_dict": lambda self: {}})()
        return output.save(rec, CASE, tmp_path)[0]

    ids = {"nbm": save("bb nbm", {"p50_k": units.f_to_k(29.0), "rows": [{"p10_k": units.f_to_k(25.0)}]}),
           "ens": save("bb ens", {"frac": 0.62})}
    return {"root": tmp_path, "rdir": rdir, **ids}


def lint_errs(text, case, quick=False):
    return lint.check(text, CASE, RUN, case["root"], quick=quick)


# ---- display rule ------------------------------------------------------------------------------

@pytest.mark.parametrize("p,shown,wordtext", [
    (0.351, 35, "unlikely"), (0.452, 45, "roughly even odds"), (0.88, 90, "very likely"),
    (0.92, 92, "very likely"), (0.004, 0, "almost no chance"), (0.006, 1, "almost no chance"), (0.994, 99, "almost certain"), (0.999, 100, "almost certain"),
    (0.074, 7, "very unlikely"), (0.12, 10, "very unlikely"), (0.551, 55, "roughly even odds"), (0.56, 55, "roughly even odds"),
    (0.58, 60, "likely"), (0.8, 80, "likely"), (0.96, 96, "almost certain"),
])
def test_display_rule_and_words(p, shown, wordtext):
    assert render.display_pct(p) == shown
    assert render.word(render.display_pct(p)) == wordtext


def test_every_percent_has_exactly_one_word():
    for pct in range(1, 100):
        hits = [w for lo, li, hi, hi_in, w in render.WORDS
                if (pct > lo or (li and pct == lo)) and (pct < hi or (hi_in and pct == hi))]
        assert len(hits) == 1, pct


# ---- render ------------------------------------------------------------------------------------

def test_render_fills_and_traces(case):
    text = (f"Team {{{{ref:asm-E1.p_team|pctword}}}} from a baseline of {{{{ref:base-E1.p_base|pct}}}}. "
            f"NBM median {{{{ref:nbm-{case['nbm']}.p50_k|degF}}}}, p10 {{{{ref:{case['nbm']}.rows.0.p10_k|degF}}}}. "
            f"Dissent: Red Team {{{{ref:jdg-E1.red_team|pct}}}}.")
    out, trace = render.render(text, CASE, RUN, case["root"])
    assert out == ("Team roughly even odds (45%) from a baseline of 35%. NBM median 29°F, p10 25°F. "
                   "Dissent: Red Team 30% (judgment).")
    assert [t["type"] for t in trace] == ["assembled", "computed", "computed", "computed", "judgment"]


@pytest.mark.parametrize("ref", ["asm-E2.p_team", "asm-E1.nope", "base-E1", "abc", "000000000000.x",
                                 "jdg-E1.local_analyst"])
def test_render_refuses_unresolved(case, ref):
    with pytest.raises(refs.RefError):
        render.render(f"x {{{{ref:{ref}|pct}}}}", CASE, RUN, case["root"])


def test_tampered_record_doesnt_resolve(case):
    p = case["root"] / CASE / "data" / f"{case['ens']}.json"
    rec = json.loads(p.read_text())
    rec["data"]["frac"] = 0.99
    p.write_text(json.dumps(rec))
    with pytest.raises(refs.RefError, match="does not match"):
        refs.resolve(f"{case['ens']}.frac", CASE, RUN, case["root"])


# ---- lint: the done-when -----------------------------------------------------------------------

def test_untraced_number_is_rejected(case):
    errs = lint_errs("Snow chances are 40% Saturday, with {{ref:asm-E1.p_team|pct}} for 6 inches.", case)
    toks = [e["text"] for e in errs if e["kind"] == "untraced"]
    assert toks == ["40", "6"]


def test_clean_draft_passes(case):
    text = ("**Bottom line:** {{ref:asm-E1.p_team|pctword}} that Durham reaches freezing between 7 pm "
            "Sat 15 Jan and 7 am Sunday. The 12Z GEFS and NBM v5 agree; E1 is scored at KRDU on I-40 near US 15-501 and Hwy 147. "
            "Dissent: Red Team {{ref:jdg-E1.red_team|pct}}.\n1. Next update after the 00Z runs.")
    assert lint_errs(text, case) == []


@pytest.mark.parametrize("text,kind", [
    ("Team {{ref:asm-E9.p_team|pct}}.", "unresolved"),
    ("Team {{ref:asm-E1.p_team|bogus}}.", "format"),
    ("Team {{ref:asm-E1.p_team}}.", "malformed"),
    ("Team {ref:asm-E1.p_team|pct}} broken.", "malformed"),
    ("Red Team thinks {{ref:jdg-E1.red_team|pct}}.", "judgment"),
    ("CAPE is high this afternoon.", "diagnostic"),
    ("Temperature 31.5 at noon.", "untraced"),
    ("Winds near 25mph.", "untraced"),
    ("Maybe 50 percent.", "untraced"),           # "May" must not pass as a month
    ("Marginal 30 at best.", "untraced"),
    ("In NC 3 inches fell.", "untraced"),
    ("So I 4 times checked.", "untraced"),
])
def test_lint_catches(case, text, kind):
    assert kind in {e["kind"] for e in lint_errs(text, case)}


def test_diagnostic_with_number_passes(case):
    assert lint_errs(f"CAPE near {{{{ref:{case['ens']}.frac|count}}}} is negligible.", case) == []


def test_probability_format_on_non_probability(case):
    errs = lint_errs(f"{{{{ref:nbm-{case['nbm']}.p50_k|pct}}}}", case)
    assert errs and errs[0]["kind"] == "unresolved"


# ---- quick -------------------------------------------------------------------------------------

def test_quick_removes_untraced_and_non_quick_refs(case):
    text = (f"Baseline {{{{ref:base-E1.p_base|pct}}}} for a freeze. The NBM median is "
            f"{{{{ref:nbm-{case['nbm']}.p50_k|degF}}}}. I'd guess 40% myself. "
            f"Ensembles show {{{{ref:{case['ens']}.frac|pct}}}}. Team number {{{{ref:asm-E1.p_team|pct}}}}. "
            "Team convened.")
    clean, removed = lint.quick(text, CASE, RUN, case["root"])
    assert clean.startswith("Baseline {{ref:base-E1.p_base|pct}} for a freeze. The NBM median")
    assert "40%" not in clean and "ens" not in clean and "asm-" not in clean
    assert clean.endswith("Team convened.")
    assert len(removed) == 3
    assert lint.check(clean, CASE, RUN, case["root"], quick=True) == []


def test_quick_never_blocks(case):
    clean, removed = lint.quick("All 3 models say 50%.", CASE, RUN, case["root"])
    assert clean == "" and removed


# ---- the commands ------------------------------------------------------------------------------

def test_cli_lint_and_render(case, capsys):
    rd = case["rdir"]
    (rd / "draft.md").write_text("Team {{ref:asm-E1.p_team|pct}}.")
    assert lint.main(["--case", CASE, "--run", RUN]) == 0
    assert render.main(["--case", CASE, "--run", RUN]) == 0
    assert (rd / "briefing.md").read_text() == "Team 45%."
    # desk reliability segment 4: re-render allowed until the card is written; lint gates it
    (rd / "draft.md").write_text("Team now {{ref:asm-E1.p_team|pct}}.")
    assert render.main(["--case", CASE, "--run", RUN]) == 0
    assert (rd / "briefing.md").read_text() == "Team now 45%." and (rd / "briefing.prev.md").read_text() == "Team 45%."
    (rd / "draft.md").write_text("Team 45%.")
    assert render.main(["--case", CASE, "--run", RUN]) == 1          # untraced number: lint refuses
    assert (rd / "briefing.md").read_text() == "Team now 45%."
    (rd.parents[1] / "phase.json").write_text(json.dumps({"phase": "published", "run_id": RUN}))
    (rd / "draft.md").write_text("Team {{ref:asm-E1.p_team|pct}}.")
    assert render.main(["--case", CASE, "--run", RUN]) == 1          # card written: frozen
    (rd.parents[1] / "phase.json").unlink()
    (rd / "draft.md").write_text("Team 45%.")
    assert lint.main(["--case", CASE, "--run", RUN]) == 1
    (rd / "quick_draft.md").write_text("Baseline {{ref:base-E1.p_base|pct}}. Maybe 50%.")
    assert lint.main(["--case", CASE, "--run", RUN, "--quick"]) == 0
    assert (rd / "quick.md").read_text().strip() == "Baseline {{ref:base-E1.p_base|pct}}."
    log = [json.loads(x) for x in (rd / "lint.jsonl").read_text().splitlines()]
    assert [x["ok"] for x in log] == [True, False, True]
    assert log[1]["errors"][0]["near"] == "Team 45%."      # the words around a failed try (4.2, JC-113)
    capsys.readouterr()



@pytest.mark.parametrize("text", [
    "three inches of snow likely",                 # reviewer's table
    "fifty percent chance",
    "½ inch of ice",
    "Totals near 6 may fall by morning",
    "Lows near twenty-eight tonight.",
    "Highs in the low twenties.",
    "Readings in the mid teens.",
    "About half an inch of ice.",
    "A quarter inch of glaze.",
    "A couple of inches on the grass.",
    "A dozen members go below freezing.",
    "Clouds arrive two hours later.",
    "Gusts of forty mph.",
    "One hundred percent of members agree.",
    "Odds near 40 per cent.",
    "Lows near ２８ tonight.",                      # fullwidth digits
    "Lows near ٢٨ tonight.",                       # Arabic-Indic digits
    "About ¾ of an inch.",
    "Lows near 28° tonight.",
    "Snow near 6 May fall.",
    "Lows of 6 may be reached.",
])
def test_lint_rejects_numbers_in_words_and_symbols(case, text):
    assert "untraced" in {e["kind"] for e in lint_errs(text, case)}, text


@pytest.mark.parametrize("text", [
    "The first tenting night is on 6 May.",
    "The game is on 6 may this year.",
    "Report filed 6 May 2027.",
    "Thursday, 6 May was the last frost.",
    "No one model wins; one scenario keeps the wedge.",
    "Clouds hold through the second half of the night.",
    "The two scenarios differ on the wedge.",
    "Snow may fall by morning.",
    "The front may stall over Durham.",
    "## 1. Bottom line\nClouds hold.",
    "## 9. Forecaster's discussion\nNo analyst seats yet (level 3.4).",
])
def test_lint_allows_dates_and_plain_words(case, text):
    assert lint_errs(text, case) == [], text


def test_heading_rule_is_only_for_headings(case):
    assert lint_errs("Totals near\n## 6 inches", case)                 # heading form only with "N. "
    assert lint_errs("Lows near 3.4 by dawn.", case)
    assert lint_errs("## 4 inches likely", case)


def test_number_word_tokens_reported(case):
    toks = [e["text"].lower() for e in lint_errs("three inches and fifty percent and ½ inch", case)
            if e["kind"] == "untraced"]
    assert any(t.startswith("three") for t in toks) and "½" in toks and any("percent" in t for t in toks)


def test_render_quick_reads_quick_md_and_prints_text(tmp_path, monkeypatch, capsys):
    """Level 3.3: the intake renders the linted quick take and posts the printed text."""
    import json as _json
    from bb import config as _config, output as _output, render as _render, runmeta as _rm, cards as _cards
    from datetime import datetime as _dt, timezone as _tz
    monkeypatch.setattr(_config, "ROOT", tmp_path)
    monkeypatch.setenv("BLUEBIRD_RUN_ID", "i20261207T140000Z")
    rec = _output.Record("bb pull --quick", "t", _dt(2026, 12, 7, 14, tzinfo=_tz.utc),
                         {"events": [{"p": 0.48}]}, _rm.current())
    ref, _ = _output.save(rec, "q-case")
    rdir = tmp_path / "cases" / "q-case" / "runs" / "i20261207T140000Z"
    rdir.mkdir(parents=True)
    (rdir / "quick.md").write_text(f"Freeze odds: {{{{ref:{ref}.events.0.p|pctword}}}}.\n")
    assert _render.main(["--case", "q-case", "--run", "i20261207T140000Z", "--quick"]) == 0
    out = _json.loads(capsys.readouterr().out)
    assert out["text"].startswith("Freeze odds: roughly even odds (50%)")
    assert (rdir / "quick_take.md").exists() and not (rdir / "briefing.md").exists()
    (rdir / "quick.md").write_text(f"Fixed: {{{{ref:{ref}.events.0.p|pct}}}}.\n")
    assert _render.main(["--case", "q-case", "--run", "i20261207T140000Z", "--quick"]) == 0
    assert (rdir / "quick_take.md").read_text().startswith("Fixed: 50%")


def test_red_team_gut_call_resolves_from_the_challenge_files(case):
    # Level 3.5 live run: the Red Team's memo is filed in challenge/, so its gut call couldn't print.
    (case["rdir"] / "memos" / "r2" / "red-team.json").unlink()
    ch = case["rdir"] / "challenge"
    ch.mkdir()
    (ch / "red-team.json").write_text(json.dumps({"events": [{"id": "E1", "judgment": {"p": 0.38, "label": "[judgment]"}}]}))
    val, kind, _ = refs.resolve("jdg-E1.red_team", CASE, RUN, case["root"])
    assert (val, kind) == (0.38, "judgment")


def test_lint_plain_words_full_briefing_only(tmp_path):
    from bb import lint
    text = ("The move (RADIATIONAL_DECOUPLING) came from the station head, a max-hourly chance. "
            "Read that as a floor. A note for code: fine. Calm nights in the open cool fast.")
    kinds = [e["text"] for e in lint.check(text, "no-such-case", None, tmp_path) if e["kind"] == "jargon"]
    assert kinds == ["RADIATIONAL_DECOUPLING", "station head", "max-hourly", "Read that as a floor", "note for code"]
    assert not [e for e in lint.check(text, "no-such-case", None, tmp_path, quick=True) if e["kind"] == "jargon"]
    assert not [e for e in lint.check("Radiational cooling under a clear sky; the NWS forecast.", "x", None, tmp_path)
                if e["kind"] == "jargon"]


def test_lint_catches_a_for_code_note(tmp_path):
    """"""
    from bb import lint
    text = ("- For code: the Red Team noted the record. The analyst suggested one as an idea for code, not a move. "
            "Code works out every number.")
    hits = [e["text"] for e in lint.check(text, "no-such-case", None, tmp_path) if e["kind"] == "jargon"]
    assert hits == ["For code:", "idea for code"]


def test_long_range_lines_render_and_lint(case):
    """Level 3.5 L4: the history count and a CPC outlook ref render and pass lint (JC-86, JC-87)."""
    (case["rdir"] / "baseline.json").write_text(json.dumps({"events": [
        {"event": "E1", "p_base": 1 / 30, "basis": "history", "p_history": 1 / 30,
         "history_hits": 1, "history_years": 30}]}))
    from bb import output as out_mod
    rec = out_mod.Record("bb official", "test", datetime(2027, 1, 14, tzinfo=timezone.utc),
                         {"cpc": {"d6_10": {"temperature": {"p": 0.5, "category": "above"}}}},
                         RunMeta.__new__(RunMeta))
    rec.run = type("R", (), {"to_dict": lambda self: {}})()
    oid = out_mod.save(rec, CASE, case["root"])[0]
    text = ("History alone: no model reaches these dates. In a typical year it happened in "
            "{{ref:base-E1.history_hits|count}} of the last {{ref:base-E1.history_years|count}} years on "
            "these dates. The 6-10 day outlook leans warmer than normal "
            f"({{{{ref:{oid}.cpc.d6_10.temperature.p|pct}}}}).")
    assert lint_errs(text, case) == []
    out, _ = render.render(text, CASE, RUN, case["root"])
    assert "happened in 1 of the last 30 years" in out and "(50%)" in out


@pytest.mark.parametrize("text", [
    "Snow this week has almost no chance: the team number is {{ref:asm-E1.p_team|pctword}}.",
    "Snow looks unlikely.",
    "A freeze is likely tonight.",
])
def test_hand_typed_probability_word_is_refused(case, text):
    assert "prob_word" in {e["kind"] for e in lint_errs(text, case)}


def test_probability_word_from_a_ref_passes_and_quick_drops_hand_typed(case):
    assert lint_errs("Snow this week: {{ref:asm-E1.p_team|pctword}}.", case) == []
    clean, removed = lint.quick("Snow looks unlikely. The baseline is {{ref:base-E1.p_base|pctword}}.",
                                CASE, RUN, case["root"])
    assert removed == ["Snow looks unlikely."]


@pytest.mark.parametrize("text,bad", [
    ("Model soundings show a warm layer.", True), ("Some graupel may fall.", True),
    ("The surface wet-bulb stays above freezing.", True), ("The model profile is warm aloft.", True),
    ("Precipitation type rests on the Local Analyst and `bb sounding`.", False),
])
def test_forecaster_terms_need_plain_words(case, text, bad):
    """JC-92, after the question 2 stand-in: soundings, graupel and wet-bulb go out in plain words."""
    assert ("jargon" in {e["kind"] for e in lint_errs(text, case)}) is bad



def _null_case(case):
    (case["rdir"] / "baseline.json").write_text(json.dumps({"events": [{"event": "E1", "p_base": None},
                                                                       {"event": "E2", "p_base": None}]}))
    (case["rdir"] / "assembled.json").write_text(json.dumps({"events": [{"event": "E1", "p_team": None}]}))


def test_words_only_detects_no_number(case):
    assert render.words_only(CASE, RUN) is False
    _null_case(case)
    assert render.words_only(CASE, RUN) is True


def test_words_only_render_puts_the_code_label_first(case, capsys):
    _null_case(case)
    (case["rdir"] / "draft.md").write_text("## 1. Bottom line\nRain is near-certain on the team's reading.\n")
    assert render.main(["--case", CASE, "--run", RUN]) == 0
    out = json.loads(capsys.readouterr().out)
    text = (case["rdir"] / "briefing.md").read_text()
    banner = render.words_only_banner()
    assert out["words_only"] is True and text.startswith(banner)
    assert "no bluebird number for this yet" in banner.lower() and not any(c.isdigit() for c in banner)
    assert text.count(banner) == 1


def test_words_only_draft_cannot_cite_the_missing_number(case):
    _null_case(case)
    errs = lint_errs("Odds are {{ref:asm-E1.p_team|pct}}.", case)
    assert any(e["kind"] == "unresolved" for e in errs)


def test_numbered_render_has_no_banner(case, capsys):
    (case["rdir"] / "draft.md").write_text("## 1. Bottom line\nOdds {{ref:asm-E1.p_team|pct}}.\n")
    assert render.main(["--case", CASE, "--run", RUN]) == 0
    assert json.loads(capsys.readouterr().out)["words_only"] is False
    assert render.words_only_banner() not in (case["rdir"] / "briefing.md").read_text()


@pytest.mark.parametrize("v, shown", [(0.0, "0%"), (1 / 31, "3%"), (12 / 31, "39%"), (1.0, "100%")])
def test_member_share_is_exact(v, shown):
    assert render.fmt(v, "share", "model") == shown
    assert render.fmt(0.0, "pct", "model") == "0%"


def test_pct_on_a_share_ref_renders_as_share(monkeypatch):
    monkeypatch.setattr(refs, "resolve", lambda ref, *a, **k: (0.0, "model", "bb x"))
    text, trace = render.render("{{ref:base-E1.centres.noaa.share|pct}} of members", "c", "r")
    assert text == "0% of members" and trace[0]["shown"] == "0%"
    text, _ = render.render("{{ref:base-E1.number_a|pct}}", "c", "r")
    assert text == "0%"


def test_write_instruction_names_both_first_try_traps():
    from bb import desknext
    t = desknext.WRITE_TRAPS
    assert "9 pm" in t and "likely" in t and "probably" in t
    assert lint.bare_digits("By 9 pm the wind eases.") == []        # the clock time the instruction allows
    cfg = lint._cfg()
    import re
    assert not re.search(cfg["probability_words"], "it should probably ease, and may stay calm", re.I)


def test_near_is_empty_for_code_lines():
    assert lint._near("abc", {"kind": "code_line", "at": 0}) == ""
    assert lint._near("a b  c", {"kind": "untraced", "at": 2}, width=2) == "a b"
