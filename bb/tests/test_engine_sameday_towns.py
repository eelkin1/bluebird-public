"""The town test's own arithmetic (ops/prereg/engine-sameday-towns.md), and that its written verdict follows from its numbers."""
import ast
import json
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SCORE = json.loads((ROOT / "reports" / "engine-sameday-towns" / "score.json").read_text(encoding="utf-8"))


def pick(file, *names):
    """These definitions alone: the files themselves need the downloaded days to load."""
    tree = ast.parse((ROOT / "data" / "sameday" / file).read_text(encoding="utf-8"))
    keep = [n for n in tree.body if getattr(n, "name", None) in names or isinstance(n, ast.Assign) and any(getattr(t, "id", None) in names for t in n.targets)]
    space = {"np": np, "SEED": 1, "MOST": 3}
    exec(compile(ast.Module(keep, []), file, "exec"), space)
    return space


def test_the_verdict_follows_from_the_numbers():
    verdict = pick("town_score.py", "RIVALS", "honest", "verdict")["verdict"]
    for q in ("high", "rest", "next3"):
        assert verdict(SCORE[q], q) == SCORE[q]["verdict"] and SCORE[q]["verdict"]["pass"]


def test_a_narrow_lead_or_a_dishonest_chance_fails():
    verdict = pick("town_score.py", "RIVALS", "honest", "verdict")["verdict"]
    o = json.loads(json.dumps(SCORE["rest"]))
    o["all"]["% better than"]["simple"] = [2.9, 1.0, 4.0]
    assert not verdict(o, "rest")["pass"]
    o = json.loads(json.dumps(SCORE["rest"]))
    o["all"]["said and happened"][3] = [200, .35, .41]
    assert not verdict(o, "rest")["pass"]


def test_the_nearest_three_airports_that_have_a_number():
    joined = pick("town_table.py", "joined")["joined"]
    v, ix = np.array([10., np.nan, 20., 30., 99.]), np.array([[0, 1, 2, 3, 4]])
    km = np.array([[5., 6., 5., 5., 7.]])
    assert np.isclose(joined(v, ix, km, 1.)[0], 20)                          # the missing one is passed over, the fourth never read
    assert np.isnan(joined(v, ix, np.full((1, 5), np.inf), 1.)[0])           # none within reach
    near = joined(v, ix[:, [0, 2]], np.array([[5., 45.]]), 1.)[0]
    assert np.isclose(near, (10 / 10 + 20 / 50) / (1 / 10 + 1 / 50))


def test_same_forecast_no_gain():
    c = pick("town_score.py", "Cells")["Cells"](np.arange(60), np.arange(60) % 5)
    a = np.linspace(1, 2, 60)
    assert c.less(a, a) == [0, 0, 0] and c.less(a / 2, a) == [50, 50, 50]
