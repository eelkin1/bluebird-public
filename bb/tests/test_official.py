"""bb official at a point (level 3.4 seg 3)"""

import json
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bb import cli, config, nwsapi, official
from bb.tests.test_snapshot import fx, router, session

SPC = Path(__file__).parent / "fixtures" / "spc"
NOW = datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)
SAV = (31.4281, -81.1038)
RDU = (35.8776, -78.7875)


def spc(name):
    return json.loads((SPC / f"{name}_20261207.json").read_text())


def spc_router(fail=()):
    base = router(fail)
    empty = (SPC / "day1otlk_torn_20261207.json").read_bytes()

    def opener(req, timeout):
        u = req.full_url
        if u.startswith(config.load("official")["spc"]["base"]):
            name = u.rsplit("/", 1)[-1].removesuffix(".lyr.geojson")
            if any(f in name for f in fail):
                raise urllib.error.HTTPError(u, 503, "down", {}, None)
            f = SPC / f"{name}_20261207.json"
            return f.read_bytes() if f.exists() else empty
        return base(req, timeout)
    return opener


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("BLUEBIRD_RUN_ID", "d20261207T140000Z")
    return tmp_path


# ----- SPC parsing ----------------------------------------------------------------------
def test_spc_category_and_probability_at_a_point():
    assert official.spc_layer(spc("day1otlk_cat"), "cat", *SAV)["category"] == "MRGL"
    w = official.spc_layer(spc("day1otlk_wind"), "wind", *SAV)
    assert w["p_within_25mi"] == 0.05 and w["significant"] is False
    assert w["issued_utc"] == "2026-12-07T16:20:00+00:00"


def test_spc_outside_every_area_and_empty_layer():
    c = official.spc_layer(spc("day1otlk_cat"), "cat", *RDU)
    assert c["category"] is None and c["words"] == "none"
    assert official.spc_layer(spc("day1otlk_torn"), "tornado", *SAV)["p_within_25mi"] == 0.0


def test_point_in_polygon_respects_holes_and_significant_hatching():
    square = [[[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]], [[4, 4], [6, 4], [6, 6], [4, 6], [4, 4]]]
    g = {"type": "Polygon", "coordinates": square}
    assert official.contains(g, 2, 2) and not official.contains(g, 5, 5) and not official.contains(g, 20, 2)
    doc = {"features": [{"geometry": g, "properties": {"LABEL": "0.15"}},
                        {"geometry": g, "properties": {"LABEL": "0.30"}},
                        {"geometry": g, "properties": {"LABEL": "SIGN"}}]}
    r = official.spc_layer(doc, "hail", 2, 2)
    assert r["p_within_25mi"] == 0.30 and r["significant"] is True


# ----- AFD sections ---------------------------------------------------------------------
def test_afd_sections_keep_each_heading_once():
    s = nwsapi.sections(fx("afd_rah.json")["productText"])
    assert list(s)[:3] == ["WHAT HAS CHANGED", "KEY MESSAGES", "DISCUSSION"]
    assert s["DISCUSSION"] and "&&" not in s["DISCUSSION"]
    assert "sections" not in nwsapi.parse_afd(fx("afd_rah.json"))      # snapshots unchanged


# ----- the command ----------------------------------------------------------------------
def test_all_products_at_krdu(root):
    prods = [p for p in official.PRODUCTS if p != "cpc"]          # cpc has its own test file
    code, text = official.run(*RDU, prods, "c1", NOW, session(spc_router()))
    assert code == 0, text
    rec = json.loads(next((root / "cases" / "c1" / "data").glob("*.json")).read_text())
    d = rec["data"]
    assert d["office"] == "RAH" and d["forecast"]["periods"] and d["alerts"] is not None
    assert "DISCUSSION" in d["afd"]["sections"] and d["wpc"]["periods"]
    assert d["spc"]["day1"]["cat"]["category"] is None and set(d["spc"]["day3"]) == {"cat", "any_severe"}
    assert "SPC day1: none" in text and "AFD" in text and "NWS point forecast" in text


def test_one_failed_source_is_a_gap_not_a_failure(root):
    code, text = official.run(*RDU, ["spc", "alerts"], "c1", NOW, session(spc_router(fail=("day2otlk_wind",))))
    assert code == 1 and "spc day2otlk_wind" in text and "alerts: " in text


def test_only_the_named_products(root):
    s = session(spc_router())
    data, gaps = official.gather(*RDU, ["spc"], NOW, s)
    assert set(data) == {"lat", "lon", "spc"} and gaps == []


def test_cli_routes_and_place_resolution(root, capsys, monkeypatch):
    assert official.resolve(None, 35.0, -79.0) == (35.0, -79.0)
    with pytest.raises(ValueError):
        official.resolve("atlantis", None, None)
    assert cli.main(["official", "--place", "atlantis"]) == 2
    assert "unknown place" in capsys.readouterr().err
    called = {}
    monkeypatch.setattr(official, "run", lambda lat, lon, products, case: (called.update(p=products, c=case), (0, "x\n"))[1])
    assert cli.main(["official", "--lat", "35.9", "--lon", "-78.8", "--spc", "--case", "c9"]) == 0
    assert called == {"p": ["spc"], "c": "c9"}


def test_seats_and_run_role_may_run_it(monkeypatch):
    import importlib.util
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("sp_off", root / "ops" / "hooks" / "seat_policy.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    policy = sp.load_policy()
    for seat in ("ensemble-analyst", "red-team", "local-analyst", "observations-analyst"):
        if seat in policy["seats"] and "official" in policy["seats"][seat]["bb"]:
            sp.check_bash(seat, policy["seats"][seat], policy,
                          {"command": "uv run --frozen bb official --lat 36.0019 --lon -78.9403 --spc --case c1"})
    monkeypatch.setenv("BLUEBIRD_ROLE", "run")
    assert sp.decide({"tool_name": "Bash", "tool_input": {"command": "uv run --frozen python -m bb official --place krdu"},
                      "cwd": str(root)}) is None


def test_the_point_rule_is_printed_beside_spc_odds():
    d = {"place": "krdu", "lat": 35.88, "lon": -78.79, "spc": {"day1": {"cat": {"words": "slight"}, "wind": {"p_within_25mi": 0.15, "significant": False}}}}
    assert "the chance at the place itself is lower" in "\n".join(official.lines_for(d, {}))
    d["spc"]["day1"]["wind"]["p_within_25mi"] = 0.0
    assert "itself is lower" not in "\n".join(official.lines_for(d, {}))
