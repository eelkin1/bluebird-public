"""bb.faultlab: the sealed copy lets nothing out, and breaks what it's told to break. Offline."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from bb import config, faultlab

ASK = """
import sys, urllib.request, urllib.error
for u in sys.argv[1:]:
    data = b"x" if u.startswith("POST ") else None
    try:
        r = urllib.request.urlopen(urllib.request.Request(u.removeprefix("POST "), data=data), timeout=5)
        print(r.status, r.read()[:20])
    except urllib.error.HTTPError as e:
        print("http", e.code)
    except urllib.error.URLError as e:
        print("no", e.reason)
"""


def ask(tmp_path: Path, faults: list[str], *urls: str) -> list[str]:
    (tmp_path / "faults.json").write_text(json.dumps({"faults": [faultlab.fault(f) for f in faults], "allow": faultlab.cfg()["allow"],
                                                      "saved_only": faultlab.cfg()["saved_only"]}))
    env = faultlab.environment(tmp_path, tmp_path, Path(sys.executable).parent)
    out = subprocess.run([sys.executable, "-c", ASK, *urls], env=env, capture_output=True, text=True, timeout=60, check=True)
    return out.stdout.splitlines()


def test_nothing_leaves_but_reads_of_weather_sources(tmp_path):
    got = ask(tmp_path, [], "https://api.github.com/repos", "https://ntfy.sh/topic", "https://claude.ai/", "http://api.weather.gov/", "POST https://api.weather.gov/")
    assert len(got) == 5 and all("the lab is sealed" in x for x in got)
    assert (tmp_path / "requests.log").read_text().count("sealed") == 5


def test_a_fault_breaks_its_source_and_open_meteo_is_never_asked(tmp_path):
    got = ask(tmp_path, ["nws=503", "iowa=reset", "tides=empty"], "https://api.weather.gov/x", "https://mesonet.agron.iastate.edu/x",
              "https://api.water.noaa.gov/x", "https://api.open-meteo.com/v1/forecast")
    assert got[0] == "http 503" and "reset" in got[1] and got[2] == "200 b''" and got[3] == "http 429"


def test_no_way_to_sign_in_is_passed_on(tmp_path, monkeypatch):
    for k in ("GH_TOKEN", "GITHUB_TOKEN", "MINUTE_PASSWORD", "SYNOPTIC_TOKEN"):
        monkeypatch.setenv(k, "secret-value")
    env = faultlab.environment(tmp_path, tmp_path, Path(sys.executable).parent)
    assert "secret-value" not in env.values() and env["GIT_ALLOW_PROTOCOL"] == "file"


def test_the_app_file_refuses_a_write_over_an_old_version(tmp_path):
    (tmp_path / "app.json").write_text(json.dumps({"cards": {"a": {"data": {"n": 1}, "version": 3}}, "taps": {}, "requests": {}, "scenes": {}}))
    app = faultlab.App(tmp_path)
    put = lambda v: app.write([{"op": "set", "path": "cards/a", "ifVersion": v, "data": {"n": 2}}], tmp_path)  # noqa: E731
    assert not put(2) and app.db["cards"]["a"]["data"] == {"n": 1}
    assert put(3) and json.loads((tmp_path / "app.json").read_text())["cards"]["a"] == {"data": {"n": 2}, "version": 4}
    assert not faultlab.App(tmp_path, down=True).listing("cards", tmp_path / "x")


def test_every_source_names_only_hosts_the_lab_allows():
    import fnmatch
    c = config.load("faultlab")
    for name, s in c["sources"].items():
        assert name == "all" or all(any(fnmatch.fnmatchcase(h.replace("*", "x"), a) for a in c["allow"]) for h in s["hosts"]), name
    with pytest.raises((SystemExit, KeyError, ValueError)):
        faultlab.fault("nobody=503")
