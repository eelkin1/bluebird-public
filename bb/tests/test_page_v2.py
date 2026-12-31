"""The redesigned app page (level RD): built from app/src, parses, never uses innerHTML, and every tab draws
(app/tests/*.test.js in the pre-installed Chromium)."""

import re
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from bb import pagebuild

APP = Path(__file__).resolve().parents[2] / "app"
NODE = shutil.which("node")


def test_built_page_is_current():
    assert pagebuild.OUT.read_text() == pagebuild.build(), "run python -m bb.pagebuild"
    assert pagebuild.CLASSIC.read_text() == pagebuild.build(classic=True), "run python -m bb.pagebuild"


def test_page_never_uses_inner_html():
    assert "innerHTML" not in pagebuild.OUT.read_text()


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_page_scripts_parse(tmp_path):
    scripts = re.findall(r"<script>(.*?)</script>", pagebuild.OUT.read_text(), re.S)
    assert len(scripts) == 4     # the self-report guard, assist.js, the Column 3D view, the page
    for i, js in enumerate(scripts):
        f = tmp_path / f"page{i}.js"
        f.write_text(js)
        r = subprocess.run([NODE, "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


def _playwright() -> bool:
    if NODE is None:
        return False
    r = subprocess.run([NODE, "-e", "require('playwright')"], capture_output=True, cwd=APP)
    return r.returncode == 0


# A test file about something only one of the two pages has skips itself whole on the other
ONE_PAGE = {("macwindow.test.js", "page.html"), ("storm.test.js", "page-classic.html")}


@pytest.mark.skipif(not _playwright(), reason="node or playwright not available")
@pytest.mark.parametrize("name", sorted(p.name for p in (APP / "tests").glob("*.test.js") if p.name != "assist.test.js"))
@pytest.mark.parametrize("page", ["page.html", "page-classic.html"])      # the live page, and the way back
def test_page_in_browser(name, page):
    r = subprocess.run([NODE, "--test", str(APP / "tests" / name)], capture_output=True, text=True, timeout=600, cwd=APP,
                       env={**os.environ, "BB_PAGE": str(APP / page)})
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    assert "# fail 0" in r.stdout and ("# pass 0" not in r.stdout or (name, page) in ONE_PAGE)


def test_preview_build_turns_requests_off(tmp_path):
    out = tmp_path / "preview.html"
    assert pagebuild.main(["--preview", "16 Dec", "--out", str(out)]) == 0
    html = out.read_text()
    assert 'const BB_PREVIEW = "16 Dec";' in html
    assert "const BB_PREVIEW = false;" in pagebuild.build()
    with pytest.raises(SystemExit):
        pagebuild.main(["--preview", "16 Dec"])   # never overwrites app/page.html
