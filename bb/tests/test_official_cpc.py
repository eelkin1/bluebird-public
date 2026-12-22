"""bb official --cpc: CPC outlooks at a point from the ArcGIS map service (JC-87), offline."""
import json

import pytest

from bb import official


def feat(cat, prob, start=1797206400000, end=1797552000000, valid=None):
    a = {"fcst_date": 1796688000000, "start_date": start, "end_date": end, "prob": prob, "cat": cat}
    if valid:
        a = {"fcst_date": 1796688000000, "valid_seas": valid, "prob": prob, "cat": cat}
    return {"attributes": a}


def test_cpc_layer_category_probability_dates():
    v = official.cpc_layer({"features": [feat("Above", 50.0)]})
    assert v["category"] == "Above" and v["p"] == pytest.approx(0.5)
    assert v["start"] == "2026-12-14" and v["end"] == "2026-12-18"
    assert official.cpc_layer({"features": []}) == {"category": "EC", "p": None}
    with pytest.raises(ValueError):
        official.cpc_layer({"error": {"code": 400}})


class FakeSession:
    def __init__(self, replies):
        self.replies, self.urls = replies, []

    def get(self, u, *a, **k):
        self.urls.append(u)
        for key, body in self.replies.items():
            if key in u:
                if isinstance(body, Exception):
                    raise body
                return json.dumps(body).encode()
        raise OSError("unexpected url")


def test_cpc_point_and_lines():
    from bb import config
    cfg = config.load("official")["cpc"]
    s = FakeSession({"cpc_6_10_day_outlk/MapServer/0": {"features": [feat("Below", 40.0)]},
                     "cpc_6_10_day_outlk/MapServer/1": {"features": []},
                     "cpc_8_14_day_outlk": OSError("down"),
                     "cpc_mthly_temp_outlk": {"features": [feat("Above", 40.0, valid="Dec 2026")]},
                     "cpc_mthly_precip_outlk": {"features": [feat("Above", 60.0, valid="Dec 2026")]}})
    data, gaps = official.cpc_point(35.88, -78.79, s, cfg)
    assert data["d6_10"]["temperature"]["category"] == "Below" and data["d6_10"]["precipitation"]["category"] == "EC"
    assert data["d8_14"]["temperature"] is None and len(gaps) == 2
    assert all("geometry=-78.7900,35.8800" in u for u in s.urls)
    lines = official.lines_for({"lat": 35.88, "lon": -78.79, "cpc": data}, config.load("official"))
    assert any(ln.startswith("CPC 6-10 day: temperature below normal (40%)") for ln in lines)
    assert any("monthly: temperature above normal (40%) Dec 2026" in ln for ln in lines)
