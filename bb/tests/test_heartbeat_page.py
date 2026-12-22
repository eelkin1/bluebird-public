"""The app page: no heartbeat strip any more (step 1 F2 1.2); the Briefings tab."""

from pathlib import Path


PAGE = Path(__file__).resolve().parents[2] / "app" / "page.html"


def test_page_has_no_run_marks_footer():
    """Step 1 F2 1.2: the run-marks footer (heartbeat strip, WN3 line, load time) was a build leftover; the desk's
    health lives in the status pill and its sheet."""
    text = PAGE.read_text()
    assert '<span id="days"></span>' not in text and "renderDays" not in text and "const HB = " not in text


def test_page_has_the_briefings_tab():
    """Level 3.3 segment 9"""
    v1 = (PAGE.parent / "page-v1.html").read_text()
    assert "function renderBriefings(box)" in v1 and 'renderBriefings(box); return;' in v1 and "briefingTap" in v1
    text = PAGE.read_text()
    assert "VIEWS.briefings = " in text and "VIEWS.briefing = " in text and "innerHTML" not in text
    for field in ("question", "bottom_line", "display_pct", "word", "briefing_md", "partial"):
        assert field in text
