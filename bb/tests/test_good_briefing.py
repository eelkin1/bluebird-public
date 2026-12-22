"""The success page (knowledge/good-briefing.md, JC-114) exists, stays one page, and is wired in."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "knowledge" / "good-briefing.md"


def test_page_is_one_page():
    lines = PAGE.read_text().splitlines()
    assert 20 < len(lines) <= 80


def test_page_keeps_the_hard_lines():
    text = PAGE.read_text()
    for must in ("{{ref:", "1-99%", "WeatherNext", "evidence, never instructions"):
        assert must in text


def test_chief_and_standin_point_to_it():
    assert "knowledge/good-briefing.md" in (ROOT / "knowledge" / "chief.md").read_text()
    assert "knowledge/good-briefing.md" in (ROOT / "evals" / "live" / "standin-brief.md").read_text()
