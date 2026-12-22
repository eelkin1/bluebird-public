"""bb/btholdout.py: the holdout scorer's frame switch, summaries, week-block range and rules
(synthetic rows only: the real holdout is scored once, never in tests)."""
import json
import os

import pytest

from bb import btholdout as H


def _rows(n=40, cur_off=0.0, chal_off=0.2):
    out = []
    for i in range(n):
        y = float(i % 4 == 0)
        night = f"2024-{12 if i < 20 else 3:02d}-{(i % 20) + 1:02d}"
        out.append({"night": night, "winter": 2024 + i % 2, "week": i // 5, "y": y,
                    "cur": abs(y - cur_off), "chal": abs(y - chal_off)})
    return out


def test_frame_sets_and_restores(monkeypatch):
    monkeypatch.delenv("BB_BT_FRAME", raising=False)
    with H.frame("holdout"):
        assert os.environ["BB_BT_FRAME"] == "holdout"
        with H.frame(None):
            assert "BB_BT_FRAME" not in os.environ
        assert os.environ["BB_BT_FRAME"] == "holdout"
    assert "BB_BT_FRAME" not in os.environ


def test_part():
    assert H.part("2023-12-03") == "dec_jan" and H.part("2024-01-07") == "dec_jan"
    assert H.part("2024-02-19") == "feb_mar" and H.part("2024-03-15") == "feb_mar"


def test_summary_counts_and_gain():
    s = H.summary(_rows(), "cur", "chal")
    assert s["nights"] == 40 and s["week_blocks"] == 16 and s["events"] == 10
    assert s["brier"]["cur"] == 0.0 and s["brier"]["chal"] == pytest.approx(0.04)
    assert s["gain_current_over_challenger"] == pytest.approx(0.04)
    lo, hi = s["gain_90pct_week_block_range"]
    assert lo == pytest.approx(0.04) and hi == pytest.approx(0.04)   # every row errs by 0.2
    assert set(s["per_part"]) == {"dec_jan", "feb_mar"} and set(s["per_winter"]) == {"2024", "2025"}


def test_block_range_deterministic_and_none_for_one_block():
    r = _rows()
    for x in r:
        x["chal"] = 0.5 if x["week"] % 2 else x["y"]
    assert H.block_range(r, "cur", "chal") == H.block_range(r, "cur", "chal")
    lo, hi = H.block_range(r, "cur", "chal")
    assert lo < hi
    assert H.block_range([dict(x, week=0, winter=2024) for x in r], "cur", "chal") is None


def _fake(monkeypatch, n1_s, n1_b, c, b, vote, members):
    mk = lambda **k: [dict(x, **{m: abs(x["y"] - v) for m, v in k.items()}) for x in _rows()]
    monkeypatch.setattr(H, "night1_rows", lambda ref: mk(S=n1_s, B6=n1_b, A=0.3, wn3_alone=0.4))
    monkeypatch.setattr(H, "nights27_rows", lambda ref: [dict(x, lead=2 + i % 6) for i, x in enumerate(mk(C=c, B=b))])
    monkeypatch.setattr(H, "vote_rows", lambda ref: {"2am": mk(vote=vote, members=members),
                                                     "6am": mk(vote=vote, members=members)})


def test_rules_keep_current_on_tie_and_when_better(monkeypatch):
    _fake(monkeypatch, 0.1, 0.1, 0.1, 0.2, 0.1, 0.3)
    r = H.evaluate(None)
    assert r["night1"]["decision"]["switch"] is False          # tie keeps S
    assert r["nights2_7"]["decision"]["switch"] is False
    assert r["generic_vote"]["decision"]["switch"] is False
    assert set(r["nights2_7"]["per_lead"]) == {"2", "3", "4", "5", "6", "7"}
    assert r["night1"]["brier"]["A"] == pytest.approx(0.09)


def test_rules_switch_when_current_worse(monkeypatch):
    _fake(monkeypatch, 0.3, 0.1, 0.3, 0.1, 0.3, 0.1)
    r = H.evaluate(None)
    assert r["night1"]["decision"]["switch"] and r["nights2_7"]["decision"]["switch"]
    assert r["generic_vote"]["decision"]["switch"]
    assert r["generic_vote"]["sum_brier_vote"] > r["generic_vote"]["sum_brier_members"]


def test_no_rows_not_runnable(monkeypatch):
    monkeypatch.setattr(H, "night1_rows", lambda ref: [])
    monkeypatch.setattr(H, "nights27_rows", lambda ref: [])
    monkeypatch.setattr(H, "vote_rows", lambda ref: {"2am": [], "6am": []})
    r = H.evaluate(None)
    for k in ("night1", "nights2_7", "generic_vote"):
        assert r[k]["decision"] == r[k]["decision"] | {"runnable": False, "switch": False}


def test_write_refuses_second_time(monkeypatch, tmp_path):
    monkeypatch.setattr(H.config, "ROOT", tmp_path)
    (tmp_path / "reports").mkdir()
    (tmp_path / H.REPORT).write_text("{}")
    assert H.main(["--write"]) == 1
    assert json.loads((tmp_path / H.REPORT).read_text()) == {}


def test_incomplete_refuses(monkeypatch, capsys):
    monkeypatch.setattr(H, "complete", lambda ref: {"night1": {"rows": [], "covered_winters": [], "complete": False},
                                                    "grid_not_pulled": 0, "complete": False})
    monkeypatch.setattr(H, "evaluate", lambda ref: pytest.fail("scored an incomplete holdout"))
    assert H.main([]) == 1
    assert "not complete" in capsys.readouterr().out


def test_load_grid_follows_holdout_frame(monkeypatch):
    from bb import btwn3lead, wn3archive
    seen = []
    monkeypatch.setattr(wn3archive, "done_nights", lambda d, ref, schema, rel: seen.append((str(d), rel)) or {})
    with H.frame("holdout"):
        btwn3lead.load_grid(None)
    with H.frame(None):
        btwn3lead.load_grid(None)
    assert seen[0][1].endswith("holdout_grid") and not seen[1][1].endswith("holdout_grid")
