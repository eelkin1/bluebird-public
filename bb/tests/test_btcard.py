"""Level 2.3 segment 12: the backtest card is built from the committed score files."""

from bb import btcard


def test_card_reads_the_committed_scores():
    text = btcard.build()
    assert "Backtest bar:" in text and "Stage 2 bar" not in text and "Last two seasons, replayed" in text
    assert "The gate is the calibrated model" in text
    assert "counts 0.9" in text
    assert "measured only by the" in text            # R7: the card says what the offset test isn't
    rows = [l for l in text.splitlines() if l.startswith("| the same as the airport")]
    assert rows and text.index("| the same as the airport") < text.index("| -2.3 °F")
    assert "| -3.1 °F" in text and "| -4.6 °F" in text
    assert "calibration fails if the app reads 3.1 °F" in text
    assert "Warning:" not in text
