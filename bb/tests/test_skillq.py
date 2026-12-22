"""bb.skillq: the morning skill questions (step 3 C3, 3.3(b); JC-S3-21). Offline."""

import json
from datetime import datetime, timezone

from bb import memo as bbmemo
from bb import skillq

NOW = datetime(2026, 12, 21, 11, 15, tzinfo=timezone.utc)
PLACES = [{"name": "Boston Logan", "lat": 42.36, "lon": -71.01, "code": "kbos"},
          {"name": "Raleigh-Durham", "lat": 35.88, "lon": -78.79, "code": "krdu"}]
PERIODS = [
    {"name": "Today", "start": "2026-12-21T06:00:00-05:00", "end": "2026-12-21T18:00:00-05:00", "pop": 0.1},  # in progress
    {"name": "Tonight", "start": "2026-12-21T18:00:00-05:00", "end": "2026-12-22T06:00:00-05:00", "pop": 0.3},
    {"name": "Monday", "start": "2026-12-22T06:00:00-05:00", "end": "2026-12-22T18:00:00-05:00", "pop": 0.5},
    {"name": "Thursday", "start": "2026-12-24T06:00:00-05:00", "end": "2026-12-24T18:00:00-05:00", "pop": 0.9},  # too far
]


def nws(lat, lon):
    return PERIODS if lat > 40 else [dict(p, pop=0.0) for p in PERIODS]


def ens(lat, lon, wins):
    # Boston: tonight models 70% (40 points over), Monday 55% (5 points); Durham: tonight 20% (20 over), Monday 0
    wet = {("0", True): 0.7, ("1", True): 0.55, ("0", False): 0.2, ("1", False): 0.0}
    return {k: {f: {"wet": wet[(k, lat > 40)], "n": 31} for f in ("gefs", "ecmwf", "geps")} for k, _, _ in wins}, []


def test_pick_keeps_disagreements_largest_first():
    qs, gaps = skillq.pick(NOW, PLACES, nws, ens)
    assert [(q["id"], q["place"]["code"], q["period"], q["diff_points"]) for q in qs] == \
        [("K1", "kbos", "Tonight", 40.0), ("K2", "krdu", "Tonight", 20.0)]
    assert qs[0]["votes"] == {"American": 0.7, "European": 0.7, "Canadian": 0.7}
    assert qs[0]["start_utc"] == "2026-12-21T23:00:00Z" and gaps == []


def test_one_family_is_not_a_models_number():
    def one(lat, lon, wins):
        return {k: {"gefs": {"wet": 0.9}} for k, _, _ in wins}, ["ecmwf: down"]
    qs, gaps = skillq.pick(NOW, PLACES[:1], nws, one)
    assert qs == [] and gaps == ["Boston Logan: ecmwf: down"]


def test_brief_section_only_for_analysts(tmp_path):
    qs, gaps = skillq.pick(NOW, PLACES, nws, ens)
    skillq.write(tmp_path, qs, gaps, NOW)
    doc = skillq.read(tmp_path)
    text = skillq.brief_section(doc, "local-analyst")
    assert "**K1**: measurable rain or snow" in text and "Models 70%" in text and "Weather Service 30%" in text
    assert skillq.brief_section(doc, "red-team") == "" and skillq.brief_section(None, "local-analyst") == ""


def test_memo_skill_answers():
    base = json.loads(open("bb/tests/fixtures/memo/local-analyst-r2.json").read())
    good = dict(base, skill=[{"q": "K1", "p": 0.45}])
    assert bbmemo.check(good) == []
    assert skillq.answers(good) == {"K1": 0.45}
    assert bbmemo.check(dict(base, skill=[{"q": "K1", "p": 1.4}])) != []
    assert skillq.answers({"skill": [{"q": "K1", "p": "x"}, {"q": "K2", "p": 0.2}]}) == {"K2": 0.2}
