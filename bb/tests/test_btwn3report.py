"""WN3 section 6 report: WN3 alone, calibration, per-winter Briers on the verdict's own nights."""
import math

from bb import btwn3, btwn3lead, btwn3report
from bb.tests.test_btwn3 import FakeRaw, _station
from bb.tests.test_btwn3lead import World


def test_night1_report_matches_the_verdict_cell():
    raw = FakeRaw()
    wr = btwn3.WN3Raw(raw, _station(raw, informative=True))
    rep = btwn3report.night1(wr)
    cell = btwn3.evaluate(wr)["cells"]["16:22|s"]
    assert rep["n"] == cell["nights"] == 120
    assert rep["issuers"]["B"]["brier"] == cell["brier_b"] and rep["issuers"]["C"]["brier"] == cell["brier_c"]
    w = rep["issuers"]["WN3 alone"]
    assert 0 <= w["brier"] < 0.25 and math.isfinite(w["slope"]) and abs(w["in_the_large"]) < 1
    assert set(rep["by"]) == {"2024", "2025", "2026"} and sum(v["n"] for v in rep["by"].values()) == 120


def test_nights_2_7_report_matches_the_verdict_and_has_leads():
    w = World()
    g = w.grid(True)
    rep = btwn3report.nights_2_7(w.table, g)
    cell = btwn3lead.evaluate(w.table, g)["cells"]["s"]
    assert rep["n"] == cell["pairs"] and rep["issuers"]["C"]["brier"] == cell["brier_c"]
    assert set(rep["by_lead"]) == {"2", "3", "4", "5", "6", "7"}
    assert all(math.isfinite(v["slope"]) for v in rep["issuers"].values())
