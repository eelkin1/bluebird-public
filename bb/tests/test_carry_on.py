""""""

import json
from dataclasses import replace

import pytest

from bb import carryon, cards, desknext, rehearse
from bb import case as bbcase

FREEZE = next(s for s in rehearse.SCENARIOS if s.id == "freeze-friday")
STEPS = ["step_start", "step_baseline", "step_r1_open", "step_r1_spawned", "step_r1_done", "step_challenge_done", "step_r2_done",
         "step_decided", "step_write", "step_written", "step_editor", "step_reviewed", "step_cards_written", "publish",
         "push_ready", "step_pushed", "step_finish"]
COMMANDS = ["preflight", "baseline", "staff", "assemble", "lint", "render", "case", "desk", "briefing"]


def _ended(got: dict, monkeypatch=None):
    def chk(root, sc, run):
        rdir = bbcase.run_dir(sc.case, run)
        st = json.loads((rdir / "desk_state.json").read_text())
        md = (rdir / "briefing.md")
        got.update(st=st, md=md.read_text() if md.is_file() else "", pushes=[p.name for p in (root / "alerts").glob("*.json")])
        return None
    return chk


def play(**kw) -> dict:
    got: dict = {}
    res = rehearse.run_one(replace(FREEZE, checks=[_ended(got)], carries=True, **kw))
    return got | {"res": res}


def boom(*a, **k):
    raise RuntimeError("broken on purpose")


@pytest.mark.parametrize("step", STEPS)
def test_a_step_that_crashes_never_costs_him_the_briefing(step, monkeypatch):
    monkeypatch.setattr(desknext, step, boom)
    got = play()
    assert got["st"]["status"] == "ok" and got["st"]["step"] == "done", (step, got["st"]["notes"])
    assert len(got["md"]) > 60 and "<<" not in got["md"] and "{{" not in got["md"], (step, got["md"])
    assert not [p for p in got["pushes"] if p.startswith("brief-fail")]
    if step != "push_ready":
        assert [p for p in got["pushes"] if p.startswith("brief-")], step


@pytest.mark.parametrize("how", ["crash", "refuse"])
@pytest.mark.parametrize("mod", COMMANDS)
def test_a_command_that_breaks_never_costs_him_the_briefing(mod, how, monkeypatch):
    import importlib
    m = importlib.import_module(f"bb.{mod}")
    monkeypatch.setattr(m, "main", boom if how == "crash" else (lambda argv=None: 1))
    got = play()
    assert got["st"]["status"] == "ok" and got["st"]["step"] == "done", (mod, how, got["st"]["notes"])
    assert len(got["md"]) > 60 and "<<" not in got["md"] and "{{" not in got["md"], (mod, how, got["md"])
    assert not [p for p in got["pushes"] if p.startswith("brief-fail")]


def test_even_the_stand_ins_breaking_ends_the_run_cleanly(monkeypatch):
    for f in ("baseline", "assembled", "fill", "draft", "briefing", "repair"):
        monkeypatch.setattr(carryon, f, boom)
    monkeypatch.setattr(desknext, "step_decided", boom)
    assert play()["st"]["step"] == "done"


def _case(tmp_path, monkeypatch, odds):
    from bb import config
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("BLUEBIRD_CASES_DIR", str(tmp_path / "cases"))
    c, r = "drive-20300124", "d20300124T120000Z"
    rdir = tmp_path / "cases" / c / "runs" / r
    (rdir / "memos" / "r1").mkdir(parents=True)
    ev = {"id": "E1", "wording": "I-70 closed", "place": {"kind": "point", "name": "Columbus, OH", "lat": 40.0, "lon": -83.0}}
    (tmp_path / "cases" / c / "question.json").write_text(json.dumps({"case": c, "question": "Will I-70 close?", "events": [ev]}))
    (rdir / "assembled.json").write_text(json.dumps({"events": [{"event": "E1", "p_base": None, "p_team": None}]}))
    for i, p in enumerate(odds):
        (rdir / "memos" / "r1" / f"seat{i}.json").write_text(json.dumps({"skill": [{"q": "E1", "p": p}]}))
    return c, r, rdir


def test_an_event_no_model_counts_gets_the_forecasters_own_odds(tmp_path, monkeypatch):
    c, r, rdir = _case(tmp_path, monkeypatch, [0.1, 0.2, 0.6])
    assert carryon.fill(c, r) == ["E1"]
    row = json.loads((rdir / "assembled.json").read_text())["events"][0]
    assert row["p_team"] == 0.2 and row["basis"] == "forecasters" and row["voices"] == 3 and row["p_base"] is None


def test_one_forecasters_odds_are_not_a_number(tmp_path, monkeypatch):
    c, r, _ = _case(tmp_path, monkeypatch, [0.1])
    assert carryon.fill(c, r) == []


def test_the_simple_card_is_a_card_the_page_takes(tmp_path, monkeypatch):
    from bb import briefing
    c, r, _ = _case(tmp_path, monkeypatch, [])
    assert cards.validate_card(briefing.simple_card(c, r))["payload"]["briefing_md"]
