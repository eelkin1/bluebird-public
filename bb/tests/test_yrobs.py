"""Level 4.4a segment 5: year-round observation pull (bb.yrobs; JC-141). Synthetic numbers only."""

from __future__ import annotations

import gzip
import json

import pytest

from bb import yrobs

HEAD = "station,day,max_temp_f,min_temp_f,max_dewpoint_f"


class Fake:
    def __init__(self, bad=False):
        self.urls, self.bad = [], bad

    def get(self, url, *a, **k):
        self.urls.append(url)
        if "daily.py" in url:
            return (("oops" if self.bad else HEAD) + "\nXXX,2024-01-01,50.0,40.0,1\n").encode()
        return json.dumps({"results": [{"valid": "2024-01-02", "high": 51, "low": 41, "product": "p"},
                                       {"valid": "2024-01-01", "high": 50, "low": 40}]}).encode()


def test_pull_writes_asos_and_cli(tmp_path):
    f = Fake()
    rep = yrobs.pull(f, tmp_path)
    assert rep["asos"] == {"KRDU": 1, "KBOS": 1, "KHYA": 1, "KEWR": 1}
    assert rep["cli"] == {"KBOS": 4, "KRDU": 4, "KEWR": 4}          # 2 rows x 2 years (fake)
    assert gzip.decompress((tmp_path / "asos_daily_KBOS.csv.gz").read_bytes()).decode().startswith(HEAD)
    rows = json.loads((tmp_path / "cli_KBOS.json").read_text())
    assert rows[0]["valid"] == "2024-01-01" and rows[-1]["high"] == 51
    assert any("network=MA_ASOS" in u and "stations=BOS" in u and "year1=1995" in u for u in f.urls)


def test_bad_header_refused(tmp_path):
    with pytest.raises(ValueError):
        yrobs.pull(Fake(bad=True), tmp_path, only="asos")
