"""Model S (prereg A2): six-winter B plus a WN3 term on top."""
import numpy as np

from bb import btfit, btstack, btwn3
from bb.tests.test_btwn3 import FakeRaw, _station


def _raw(informative=True):
    raw = FakeRaw(winters=(2021, 2022, 2023, 2024, 2025, 2026))
    st = {k: v for k, v in _station(raw, informative).items() if k[:4] in ("2024", "2025", "2026")}
    return btwn3.WN3Raw(raw, st)


def test_offset_fit_matches_plain_fit_with_zero_offset():
    rng = np.random.default_rng(0)
    X = np.column_stack([np.ones(200), rng.normal(size=200)])
    y = (rng.random(200) < 0.3).astype(float)
    prior = np.array([1.5, 1.0])
    assert np.allclose(btfit.fit_map(X, y, prior), btfit.fit_map(X, y, prior, offset=np.zeros(200)))


def test_stacked_uses_six_winters_for_base_and_wn3_nights_for_the_term():
    wr = _raw()
    rows = [r for r in wr.table() if r["issuance"] == "16:22"]
    s = btstack.Stacked().fit(rows, "16:22", "s")
    assert s.n_base == 240 and s.n_wn3 == 120 and s.b != 0
    _, s_names = btstack.names("16:22")
    te = btfit.usable(rows, s_names, "s")[:5]
    p = s.predict(btfit.matrix(te, s_names, "s"))
    assert ((0 < p) & (p < 1)).all()


def test_informative_wn3_enters_by_a2_and_junk_does_not():
    good = btstack.evaluate(_raw(True))
    assert good["nights"] == 120 and good["winters"] == [2024, 2025, 2026] and good["post_hoc"]
    assert good["s_enters"] and good["brier_s"] < good["brier_b6"] and good["tib_s"] < good["tib_b6"], good
    bad = btstack.evaluate(_raw(False))
    assert not bad["s_enters"], bad


def test_s_is_never_in_the_plain_backtest_run():
    assert "S" in btfit.VARIANTS and btfit.inputs("S", "16:22")[-1] == "wn3"
