"""The NBM v5 drift check (2.4-19) reads its fetched December files offline and applies the pre-registered rule."""

import json

from bb import nbmdrift


def test_report_from_the_fetched_nights(tmp_path, monkeypatch):
    import shutil
    from bb import config
    (tmp_path / "data/nbmdrift").mkdir(parents=True)
    (tmp_path / "reports").mkdir()
    for f in (nbmdrift.RAW, nbmdrift.OBS):
        shutil.copy(config.ROOT / f, tmp_path / f)
    r = nbmdrift.report(tmp_path)
    assert r["nights"] == 19 and r["window"] == ["2026-12-01", "2026-12-19"]
    assert set(r["drift"]) == {"bias", "brier"}
    assert r["verdict"].startswith("no clear drift") == (not any(r["drift"].values()))
    assert json.loads((tmp_path / nbmdrift.REPORT).read_text())["bias_k"]["backtest_nights"] > 200


def test_brier():
    assert nbmdrift.brier([0.0, 1.0], [0, 1]) == 0.0 and nbmdrift.brier([0.5], [1]) == 0.25
