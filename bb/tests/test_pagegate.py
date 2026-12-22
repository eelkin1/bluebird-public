"""Next-phase plan 4.1 layer 2: the publish gate refuses a page that fails on real cards."""
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bb import pagegate

APP = Path(__file__).resolve().parents[2] / "app"
FIX = APP / "tests" / "fixtures" / "cards_v2.json"
NOW = datetime(2026, 12, 15, 23, 5, tzinfo=timezone.utc)


def _playwright() -> bool:
    node = shutil.which("node")
    return bool(node) and subprocess.run([node, "-e", "require('playwright')"], capture_output=True, cwd=APP).returncode == 0


def test_reads_a_list_or_a_database_listing(tmp_path):
    cards = json.loads(FIX.read_text())
    lines = tmp_path / "listing.txt"
    lines.write_text("\n".join(json.dumps({"notice": "data", "id": c["card_id"], "data": c, "version": 1}) for c in cards))
    assert len(pagegate.load_cards(lines)) == len(cards) == len(pagegate.load_cards(FIX))


def test_too_few_cards_refuse_and_ok_needs_a_pass_today_for_this_exact_page(tmp_path, monkeypatch):
    page = tmp_path / "page.html"
    page.write_text("<html></html>")
    few = tmp_path / "few.json"
    few.write_text(json.dumps(json.loads(FIX.read_text())[:3]))
    r = pagegate.check(few, page, NOW, tmp_path)
    assert not r["ok"] and "only 3 cards" in r["failures"][0]["fails"][0]
    monkeypatch.setattr(pagegate, "RUNNER", lambda p, c, n, out: Path(out).write_text(json.dumps(
        [{"screen": "#dashboard", "width": 390, "sky": "day", "fails": []}])))
    assert pagegate.passed_today(page, NOW, tmp_path) is None
    assert pagegate.check(FIX, page, NOW, tmp_path)["ok"]
    assert pagegate.passed_today(page, NOW, tmp_path)["cards"] > 10
    page.write_text("<html>changed</html>")
    assert pagegate.passed_today(page, NOW, tmp_path) is None            # a different page needs its own pass
    monkeypatch.setattr(pagegate, "RUNNER", lambda *a: (_ for _ in ()).throw(RuntimeError("no browser")))
    r = pagegate.check(FIX, page, NOW, tmp_path)
    assert not r["ok"] and "couldn't run" in r["failures"][0]["fails"][0]   # a gate that can't run refuses


@pytest.mark.skipif(not _playwright(), reason="node or playwright not available")
def test_the_built_page_passes_and_a_broken_one_is_refused(tmp_path):
    r = pagegate.check(FIX, APP / "page.html", NOW, tmp_path)
    assert r["ok"], r["failures"][:3]
    assert r["screens"] >= 18
    html = (APP / "page.html").read_text().split("<script>")
    html[-1] = "\nthrow new Error('boom');\n" + html[-1][html[-1].index("</script>"):]   # the page's own script is the last block
    bad = tmp_path / "broken.html"
    bad.write_text("<script>".join(html))
    r = pagegate.check(FIX, bad, NOW, tmp_path)
    assert not r["ok"] and r["failures"] and any("self-report" in f for x in r["failures"] for f in x["fails"])
