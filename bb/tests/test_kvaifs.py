"""The K-ville AIFS test (bb/kvaifs.py; ops/prereg/kville-aifs.md). Offline."""
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

from bb import kvaifs

UTC = timezone.utc


def _up(t, folder, when, hours):
    c = kvaifs.cfg()
    return {c["file"].format(t=t, folder=folder, f=h) + x: when for h in hours for x in (".grib2", ".index")}


def test_only_a_run_posted_before_the_issue_time_counts():
    issued = datetime(2025, 2, 12, 21, 22, tzinfo=UTC)
    want = [datetime(2025, 2, 13, 0, tzinfo=UTC), datetime(2025, 2, 13, 6, tzinfo=UTC)]
    new, old = kvaifs.cfg()["folders"][1], kvaifs.cfg()["folders"][2]
    t12, t06 = datetime(2025, 2, 12, 12, tzinfo=UTC), datetime(2025, 2, 12, 6, tzinfo=UTC)
    up = (_up(t12, new, datetime(2025, 2, 17, tzinfo=UTC), (12, 18)) | _up(t12, old, datetime(2025, 2, 13, 9, tzinfo=UTC), (12, 18))
          | _up(t06, new, datetime(2025, 2, 17, tzinfo=UTC), (18, 24)) | _up(t06, old, datetime(2025, 2, 12, 13, tzinfo=UTC), (18, 24)))
    got = kvaifs.choose(issued, want, lambda p: {k: v for k, v in up.items() if k.startswith(p)})
    assert got == (t06, old, datetime(2025, 2, 12, 13, tzinfo=UTC))
    assert kvaifs.choose(issued, want, lambda p: {}) is None


def test_night_times_and_the_clock_change():
    assert [t.hour for t in kvaifs.valids(date(2026, 1, 20))] == [0, 6]
    assert kvaifs.standard_time(date(2025, 3, 8)) and not kvaifs.standard_time(date(2025, 3, 9))
    assert kvaifs.standard_time(date(2026, 3, 7)) and not kvaifs.standard_time(date(2026, 3, 8))
    assert kvaifs.lowest({"t": {"2026-01-21T00:00:00Z": 272.0}}, date(2026, 1, 20)) is None      # a missing time is no value


def test_the_input_falls_as_it_warms_and_softens_with_lead():
    lines = {"h32": 273.4, "h31": 272.9}
    a, b = kvaifs.aifs_x(271.0, 1, lines, 0.9), kvaifs.aifs_x(276.0, 1, lines, 0.9)
    assert a > 0 > b and kvaifs.aifs_x(271.0, 7, lines, 0.9) < a


def _rows(rng, n, lead=1, winter=2025, good=True):
    out = []
    for i in range(n):
        z = rng.normal(0, 2.5)
        y = float(rng.random() < 1 / (1 + np.exp(-z)))
        out.append({"night": str(date(winter, 1, 1) + timedelta(days=i % 60)), "lead": lead, "winter": winter, "week": i % 9, "y": y,
                    "live": z * 0.3 + rng.normal(0, 1), "x": (z if good else rng.normal(0, 2.5))})
    return out


@pytest.mark.parametrize("lead", [1, 4])
def test_a_useful_vote_gets_weight_and_a_useless_one_does_not(lead):
    rng = np.random.default_rng(1)
    good, bad = _rows(rng, 400, lead), _rows(rng, 400, lead, good=False)
    assert kvaifs.fit(good)[1] > 0.4
    assert kvaifs.fit(good)[1] > kvaifs.fit(bad)[1] + 0.3
    assert np.allclose(kvaifs.predict(np.zeros(2 if lead == 1 else 3), good), 1 / (1 + np.exp(-np.array([r["live"] for r in good]))))


def _scored(new):
    rng, out = np.random.default_rng(2), []
    for w in (2025, 2026):
        for i in range(100):
            y = float(rng.random() < 0.4)
            q = lambda e: abs(y - e)
            out.append({"night": str(date(w, 1, 8) + timedelta(days=i % 40)), "lead": 1, "winter": w, "week": i // 10, "y": y,
                        "p_live": q(0.3), "p_new": q(new), "p_control": q(0.3)})
    return out


def test_the_verdict_needs_every_part():
    assert kvaifs.verdict(_scored(0.2), 0.05, 0.04)["verdict"] == "clear win"
    v = kvaifs.verdict(_scored(0.2), 0.04, 0.05)                                          # worse over the lines
    assert v["verdict"] == "unclear" and not v["tests"]["4 better over 28-36 F"]
    assert kvaifs.verdict(_scored(0.299), 0.05, 0.04)["verdict"] == "unclear"             # better, but by less than 3%
    assert kvaifs.verdict(_scored(0.4), 0.05, 0.06)["verdict"] == "clear loss"


def test_nothing_on_kvilles_path_reads_it():
    import re
    from bb import config
    on_path = {x.split()[1] for x in (config.ROOT / "ops/policy/kville_path.txt").read_text().splitlines() if x and x[0] != "#"}
    readers = {str(p.relative_to(config.ROOT)) for p in (config.ROOT / "bb").glob("*.py") if re.search(r"import .*\bkvaifs\b", p.read_text())}
    assert readers == {"bb/watchdog.py"} and not readers & on_path and "bb/kvaifs.py" not in on_path


def test_the_silent_run_saves_a_day_once_beside_the_logged_number(tmp_path):
    import json
    from types import SimpleNamespace
    now = datetime(2027, 1, 13, 14, 27, tzinfo=UTC)
    led = tmp_path / "ledger/2027/01/12"
    led.mkdir(parents=True)
    led.joinpath("a20270112T212200Z.jsonl").write_text("\n".join(json.dumps(
        {"issuer": i, "shipped": s, "status": "ok", "lead": n, "p_raw": p}) for i, s, n, p in
        [("kville_q_S", True, 1, 0.2), ("kville_q_B", False, 1, 0.9), ("kville_q_C", True, 2, 0.4)]) + "\n")
    asked = []

    def get(u, rng=None):
        asked.append(u)
        return b"GRIB" if rng else json.dumps({"param": "2t", "levtype": "sfc", "_offset": 0, "_length": 4}).encode()
    made = kvaifs.daily(tmp_path, now, "w1", get, lambda m, a, b: SimpleNamespace(value=270.0))
    assert [p.name for p in made] == ["2027-01-10-w1.json", "2027-01-11-w1.json", "2027-01-12-w1.json"]
    r = json.loads(made[-1].read_text())
    assert [(n["lead"], n["p_live"]) for n in r["nights"]] == [(1, 0.2), (2, 0.4)] and len(r["t"]) == 14
    assert all(n["p_live"] < n["p_half"] < n["p_aifs"] for n in r["nights"])
    assert "20270112/12z/aifs-single/0p25/oper/20270112120000-12h-oper-fc.index" in asked[-28]
    assert kvaifs.daily(tmp_path, now, "w2", get) == []


def test_a_fit_that_would_run_away_still_lands():
    rng = np.random.default_rng(5)
    X = np.column_stack([np.ones(300), rng.normal(0, 6, 300), rng.normal(0, 20, 300)])
    off = np.where(rng.random(300) < 0.5, -11.0, 11.0)
    y = (rng.random(300) < 0.5).astype(float)
    b = kvaifs.solve(X, y, np.array([0.5, 0.5, 0.1]), off)
    p = 1 / (1 + np.exp(-(off + X @ b)))
    assert np.abs(b).max() < 5 and np.allclose(X.T @ (y - p) - b / np.array([0.5, 0.5, 0.1]) ** 2, 0, atol=1e-5)
