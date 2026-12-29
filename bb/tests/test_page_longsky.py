"""Long Sky (app/longsky), the live page since the switch: the classic page is kept, draws and takes presses in Chromium."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from bb import kvreplay, pagebuild

APP = Path(__file__).resolve().parents[2] / "app"
NODE = shutil.which("node")


def test_long_sky_is_the_live_page_and_the_classic_one_is_kept():
    live, old = pagebuild.build(), pagebuild.build(classic=True)
    assert "LS_FACTS" in live and "Figtree" in live and "const BB_PREVIEW = false;" in live
    assert "LS_FACTS" not in old and "Figtree" not in old
    assert "cards.json" not in live, "the test copy's files are never the live page's cards"
    assert "cards.json" in pagebuild.build("22 Dec")
    assert "LS_FACTS" not in pagebuild.build("22 Dec", nxt=True)
    with pytest.raises(ValueError):
        pagebuild.build(nxt=True)


def test_longsky_carries_its_layout_and_drawings(tmp_path):
    out = tmp_path / "ls.html"
    assert pagebuild.main(["--preview", "22 Dec", "--out", str(out)]) == 0
    html = out.read_text()
    assert '"phone_px_per_hour": 42' in html and "innerHTML" not in html
    for bird in ("bluebird", "flying", "wren", "crow", "heron", "swift", "starling", "magpie", "hawk", "owl", "cardinal"):
        assert f'"{bird}": {{"box"' in html


def _playwright() -> bool:
    return NODE is not None and subprocess.run([NODE, "-e", "require('playwright')"], capture_output=True, cwd=APP).returncode == 0


@pytest.mark.skipif(not _playwright(), reason="node or playwright not available")
@pytest.mark.parametrize("name", ["longsky", "sky", "storm", "briefpage", "radar"])
def test_longsky_in_browser(tmp_path, name):
    out = tmp_path / "ls.html"
    pagebuild.main(["--preview", "22 Dec", "--out", str(out)])
    r = subprocess.run([NODE, "--test", str(APP / "longsky" / "tests" / f"{name}.test.js")], capture_output=True, text=True,
                       env={**os.environ, "LONGSKY_PAGE": str(out)}, timeout=300)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]


@pytest.mark.skipif(not _playwright(), reason="node or playwright not available")
def test_the_kville_page_keeps_every_word_number_and_button(monkeypatch):
    """Long Sky moves K-ville's words into a new frame. On the pinned K-ville evenings, whatever the approved tab says or
    offers must still be there: each text, label and tap, on phone and Mac."""
    monkeypatch.setenv("BB_PAGE", str(APP / "page.html"))
    pinned, now = kvreplay.load_tab_pin()["renders"], kvreplay.render_tab()

    def said(view):
        return {str(e[k]).strip() for e in view["elements"] for k in ("text", "aria-label", "data-tap", "data-night", "data-act") if e.get(k)}
    # the old frame, not K-ville: its clock, menu and logo link, section numbers; the date line now has a comma for its dot
    frame = re.compile(r"0\d|\d+:\d\d [ap]m|Durham · (not )?tenting( season)?|Menu\. Status: .*|What Bluebird knows|Bluebird")
    lost = {}
    for case, views in pinned.items():
        for name, view in views.items():
            words = " | ".join(sorted(said(now[case][name])))
            gone = sorted(t for t in said(view) if t not in words and t.replace(" · ", ", ") not in words and not frame.fullmatch(t))
            if gone:
                lost[f"{case} {name}"] = gone
    assert lost == {}
