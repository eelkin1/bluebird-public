"""What the Briefing Designer draws from (bb.pagekit, bb.roads) and the check on what it made (bb.pagecheck). Offline."""

import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from bb import config, pagecheck, pagekit, roads

T = lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone.utc)  # noqa: E731
C = config.load("briefpage")


# ---- roads ----------------------------------------------------------------------------------------------------------------------

def test_a_route_follows_real_roads_through_its_stops():
    r = roads.route([{"lat": 41.50, "lon": -81.69}, {"lat": 39.96, "lon": -83.0}, {"lat": 39.76, "lon": -84.19}])
    miles = [p[2] for p in r["line"]]
    assert 170 < r["miles"] < 230 and miles == sorted(miles)
    near = min(roads.km(p[:2], (-83.0, 39.96)) for p in r["line"])
    assert near < 12, "it goes by the stop in the middle"


def test_no_road_no_route():
    assert roads.route([{"lat": 41.50, "lon": -81.69}, {"lat": 32.3, "lon": -64.8}]) is None      # Bermuda


# ---- the Blend's steps ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("hour", [1, 7, 13, 18])
def test_every_hour_is_counted_once_and_six_hour_totals_end_when_the_blend_ends_them(hour):
    cyc = T("2030-01-24T00:00:00") + timedelta(hours=hour)
    got = pagekit.steps(cyc, cyc, cyc + timedelta(hours=90), C["blend"])
    covered = [h for f, n in got for h in range(f - n + 1, f + 1)]
    assert covered == list(range(1, len(covered) + 1)) and covered[-1] >= 90
    assert {n for _, n in got} == {1, 6} and all((cyc.hour + f) % 6 == 0 for f, n in got if n == 6)


def test_the_blend_is_read_as_issued(monkeypatch):
    """Two runs back answers; a step's total comes from the message for those very hours, never from between."""
    asked = []

    def get(url, rng=None):
        asked.append(url)
        if "t14z" in url:
            raise OSError("not out yet")
        f = int(url.split(".f")[1][:3])
        lines = [f"1:0:d=2030012413:APCP:surface:{f - 1}-{f} hour acc fcst:", f"2:100:d=2030012413:GUST:10 m above ground:{f} hour fcst:",
                 f"3:200:d=2030012413:APCP:surface:{f - 1}-{f} hour acc fcst:prob >0.254:"]
        return "\n".join(lines).encode() if url.endswith(".idx") else b"x"
    now = T("2030-01-24T15:20:00")
    cyc, todo = pagekit.newest(now, now, now + timedelta(hours=6), C["blend"], get)
    assert cyc == T("2030-01-24T13:00:00") and todo[0] == (3, 1) and all(h == 1 for _, h in todo)
    e = pagekit._entry(pagekit.grib_idx(get(pagekit.blend_url(cyc, 3, C["blend"]) + ".idx")), "APCP", 3, 1)
    assert not e.extra.strip(": ")            # the amount, not the chance beside it


def test_the_kit_keeps_what_it_could_get(tmp_path, monkeypatch):
    monkeypatch.setattr(pagekit, "_question", lambda case: {"question": "Rain?", "events": [
        {"id": "E1", "place": {"kind": "point", "name": "Testtown", "lat": 40.0, "lon": -83.0}, "window": {"start_utc": "2030-01-24T18:00:00Z", "end_utc": "2030-01-25T06:00:00Z"}}]})

    def get(*a, **k):
        raise OSError("the network is down")
    got = pagekit.gather("c1", "d1", now=T("2030-01-20T15:00:00"), get=get, root=tmp_path)
    kit = pagekit.folder("c1", "d1", tmp_path) / "kit"
    assert {"map", "hours"} <= set(got["missing"]) and (kit / "kit.json").is_file() and (kit / "kit.js").is_file()
    assert json.loads((kit / "places.json").read_text())["places"][0]["name"] == "Testtown"


# ---- the check ------------------------------------------------------------------------------------------------------------------

@pytest.fixture
def page(tmp_path):
    f = pagekit.folder("c1", "d1", tmp_path)
    (f / "kit").mkdir(parents=True)
    (f / "kit" / "facts.json").write_text(json.dumps({"events": [{"team_pct": 35, "models_pct": 30, "american_runs_amount_in": {"middle": 1.24}}]}))
    (f / "kit" / "briefing.md").write_text("Gusts of 45 mph, and 2 to 4 inches of rain by noon.")
    (f / "kit" / "places.json").write_text(json.dumps({"tz": "America/New_York", "places": [], "route": {"miles": 300, "steady_mph": 55}}))
    (f / "kit" / "hours.json").write_text(json.dumps({"rain_in": [[0.1]]}))
    return f


def write(f, body, js=""):
    (f / "index.html").write_text(f"<!doctype html><html><head><title>t</title></head><body>{body}<script src=\"page.js\"></script></body></html>")
    (f / "page.js").write_text(js)


def look(words, **over):
    def seen(folder, draft, sizes):
        return {n: {"words": words + ["w " * 150], "errors": [], "wide": 0, "off": [], "grows": False, "cut": [], "small": [], "tap": []} | over for n in sizes}
    return seen


def test_typed_numbers_need_a_source(page):
    write(page, "<p>35% chance, so 65% it stays dry. Gusts of 45 mph, 2 to 4 inches, 300 miles, about 1.2 inches in the American runs.</p>",
          "el.textContent = `Rain so far: ${r.toFixed(1)} in at 55 mph`;")
    assert pagecheck.numbers(page) == []
    write(page, "<p>A 40% chance of <b>3</b> inches</p>", "el.textContent = 'gusts near 60 mph there';")
    got = " | ".join(pagecheck.numbers(page))
    assert "40%" in got and "3 in" in got and "60 mph" in got


def test_a_percentage_a_script_works_out_is_refused(page):
    write(page, "<p>Rain</p>")
    assert pagecheck.numbers(page, ["35% chance"]) == [] and "52%" in pagecheck.numbers(page, ["now a 52% chance"])[0]


def test_the_page_travels_whole_and_only_with_its_own_files(page):
    write(page, "<p>Rain</p>", "fetch('kit/hours.json')")
    html = pagecheck.bundle(page)
    assert '"kit/hours.json":{"rain_in":[[0.1]]}' in html and "bbHeight" in html and 'src="' not in html and "american_runs" not in html
    (page.parent / "secret.js").write_text("1")
    (page / "index.html").write_text("<html><head></head><body><script src=\"../secret.js\"></script></body></html>")
    with pytest.raises(pagecheck.PageError):
        pagecheck.bundle(page)


def test_only_a_page_that_passes_goes_out_and_a_worse_try_never_replaces_it(page, tmp_path):
    write(page, "<p>First, 35% chance</p>")
    assert not pagecheck.check("c1", "d1", tmp_path, look([], wide=40))["ok"] and not (page / "page.html").exists()
    assert pagecheck.check("c1", "d1", tmp_path, look(["35% chance"]))["ok"] and "First" in (page / "page.html").read_text()
    write(page, "<p>Second, 99% chance</p>")
    assert not pagecheck.check("c1", "d1", tmp_path, look([]))["ok"] and "First" in (page / "page.html").read_text()
    assert [r["ok"] for r in json.loads((page / "checks.json").read_text())] == [False, True, False]
