"""Level 1.2: the bluebird-run environment spec and its check. Offline; fake fetcher only."""

import datetime as dt
import json
import subprocess
import urllib.error
import urllib.parse
from pathlib import Path

import pytest

from bb import envcheck
from bb.envcheck import Fetched, Refused

ROOT = Path(__file__).resolve().parents[2]
ENV = ROOT / "ops" / "env" / "bluebird-run"

# Product Document section 24, "Egress": weather hosts, NOAA buckets by exact host, packages.
SECTION_24_HOSTS = {
    "*.open-meteo.com", "*.weather.gov", "*.noaa.gov", "aviationweather.gov",
    "mesonet.agron.iastate.edu", "mtarchive.geol.iastate.edu", "data.rcc-acis.org",
    "data.ecmwf.int", "econet.climate.ncsu.edu", "api.climate.ncsu.edu",
    "nasstatus.faa.gov", "*.bts.gov", "api.synopticdata.com",
    "noaa-gfs-bdp-pds.s3.amazonaws.com", "noaa-gefs-pds.s3.amazonaws.com",
    "noaa-hrrr-bdp-pds.s3.amazonaws.com", "noaa-nbm-grib2-pds.s3.amazonaws.com",
    "noaa-rrfs-pds.s3.amazonaws.com", "noaa-rtma-pds.s3.amazonaws.com",
    "noaa-urma-pds.s3.amazonaws.com", "pypi.org", "files.pythonhosted.org",
}
LEVEL_17_HOSTS = {"api.anthropic.com"}
LEVEL_16_HOSTS = {"noaa-rrfs-ops-pds.s3.amazonaws.com", "ecmwf-forecasts.s3.eu-central-1.amazonaws.com"}
# Step 1 F6 (next-phase addendum, Track E): Kalshi public market data and the WxChallenge schedule, read only.
STEP1_F6_HOSTS = {"api.elections.kalshi.com", "www.wxchallenge.com"}
STEP4_V2_HOSTS = {"203-0-113-10.sslip.io"}  # the minute-alert server, this exact name only (JC-S4-24)
LONGSKY_HOSTS = {"elevation-tiles-prod.s3.amazonaws.com"}  # Long Sky: world ground heights, public, read only (bb/land.py)


# ---------- the spec files ----------

def test_allowlist_is_exactly_section_24():
    hosts = envcheck.load_allowlist()
    assert len(hosts) == len(set(hosts)), "duplicate lines"
    assert set(hosts) == SECTION_24_HOSTS | LEVEL_16_HOSTS | LEVEL_17_HOSTS | STEP1_F6_HOSTS | STEP4_V2_HOSTS | LONGSKY_HOSTS


@pytest.mark.parametrize("banned", ["*", "*.amazonaws.com", "s3.amazonaws.com",
                                    "storage.googleapis.com", "*.googleapis.com", "github.com",
                                    "raw.githubusercontent.com"])
def test_allowlist_has_no_broad_or_user_content_hosts(banned):
    assert banned not in envcheck.load_allowlist()


def test_allowlist_lines_are_plain_hosts():
    for h in envcheck.load_allowlist():
        assert h == h.strip().lower()
        assert "/" not in h and ":" not in h and " " not in h
        assert h.count("*") <= 1 and (h.count("*") == 0 or h.startswith("*."))


def test_variables_file():
    pairs = dict(ln.split("=", 1) for ln in (ENV / "variables.env").read_text().splitlines() if ln)
    assert pairs == {
        "BLUEBIRD_ROLE": "run",
        "BASH_DEFAULT_TIMEOUT_MS": "900000",
        "BASH_MAX_TIMEOUT_MS": "1500000",
    }


def test_spec_files_hold_no_secret():
    for f in ENV.iterdir():
        text = f.read_text().lower()
        assert "token=" not in text and "bearer " not in text, f.name


def test_setup_script_parses_and_always_exits_zero():
    script = ENV / "setup.sh"
    subprocess.run(["bash", "-n", str(script)], check=True)
    lines = script.read_text().rstrip().splitlines()
    assert lines[0] == "#!/bin/bash"
    assert lines[-1] == "exit 0"
    assert "set -e" not in script.read_text()


def test_setup_script_writes_marker_and_installs_only_from_lockfile(tmp_path):
    text = (ENV / "setup.sh").read_text()
    assert "uv sync --frozen" in text
    for banned in ("pip install", "uv add", "uv pip", "curl ", "wget ", "npm "):
        assert banned not in text


def test_setup_script_runs_offline_without_repo(tmp_path):
    """In a directory with no lockfile it must still finish, quickly, and exit 0."""
    marker = tmp_path / "marker.json"
    text = (ENV / "setup.sh").read_text().replace("/var/tmp/bluebird-setup.json", str(marker))
    text = text.replace("/home/user/bluebird", str(tmp_path / "none")).replace('"$HOME/bluebird"', '"/nonexistent"')
    script = tmp_path / "setup.sh"
    script.write_text(text)
    proc = subprocess.run(["bash", str(script)], cwd=tmp_path, timeout=60)
    assert proc.returncode == 0
    doc = json.loads(marker.read_text())
    assert doc["uv_sync"] == "skipped" and doc["lockfile"] == "none"
    assert doc["seconds"] < 240


# ---------- host matching and redaction ----------

@pytest.mark.parametrize("host,ok", [
    ("api.weather.gov", True), ("weather.gov", False), ("evil-weather.gov", False),
    ("API.WEATHER.GOV", True), ("noaa-gfs-bdp-pds.s3.amazonaws.com", True),
    ("noaa-goes16.s3.amazonaws.com", False), ("s3.amazonaws.com", False),
    ("pypi.org", True), ("evil.pypi.org", False), ("example.com", False),
])
def test_host_allowed(host, ok):
    assert envcheck.host_allowed(host, envcheck.load_allowlist()) is ok


def test_redact_hides_key_like_params():
    url = "https://x.test/a?stid=KRDU&token=abc&hash=h1&sig=s&apikey=k"
    out = envcheck.redact(url)
    for v in ("abc", "h1", "=s&", "=k"):
        assert v not in out
    assert "stid=KRDU" in out


def test_check_targets_agree_with_allowlist():
    assert envcheck.static_checks(envcheck.load_checks(), envcheck.load_allowlist()) == []


# ---------- the checks, with a fake network ----------

def fake_network(allowlist):
    seen = []

    def fetch(url, headers, timeout, form=None):
        seen.append((url, headers))
        host = urllib.parse.urlsplit(url).hostname
        if not envcheck.host_allowed(host, allowlist):
            raise Refused("Tunnel connection failed: 403 Forbidden")
        return Fetched(200, b"{}")

    return fetch, seen


def test_all_pass_in_a_correct_environment():
    allow = envcheck.load_allowlist()
    fetch, seen = fake_network(allow)
    results = envcheck.run_checks(envcheck.load_checks(), allow, fetch)
    assert all(r.passed for r in results), [r for r in results if not r.passed]
    assert all(h["User-Agent"].startswith("Bluebird/") for _, h in seen)
    assert all("Authorization" not in h for _, h in seen), "the session must never send the token itself"


def test_default_list_left_on_is_caught():
    allow = envcheck.load_allowlist() + ["raw.githubusercontent.com", "storage.googleapis.com", "*.amazonaws.com"]
    fetch, _ = fake_network(allow)
    results = envcheck.run_checks(envcheck.load_checks(), envcheck.load_allowlist(), fetch)
    failed = {r.name for r in results if not r.passed}
    assert {"github-raw-default-list", "google-storage", "unlisted-noaa-bucket"} <= failed


def test_network_error_is_not_counted_as_refusal():
    def fetch(url, headers, timeout, form=None):
        raise OSError("Temporary failure in name resolution")

    results = envcheck.run_checks(envcheck.load_checks(), envcheck.load_allowlist(), fetch)
    assert not any(r.passed for r in results)
    assert {r.outcome for r in results} == {"error"}


def test_proxy_refusal_is_recognised():
    e = urllib.error.URLError(OSError("Tunnel connection failed: 403 Forbidden (agent proxy: ...)"))
    assert envcheck.is_proxy_refusal(e)
    assert not envcheck.is_proxy_refusal(urllib.error.URLError("timed out"))


# ---------- the report ----------

def test_environment_facts_report_names_never_values(tmp_path):
    marker = tmp_path / "m.json"
    marker.write_text('{"seconds": 12}')
    facts = envcheck.environment_facts({"BLUEBIRD_ROLE": "run", "SYNOPTIC_TOKEN": "s3cr3t"}, marker)
    assert facts["secret_like_variable_names"] == ["SYNOPTIC_TOKEN"]
    assert "s3cr3t" not in json.dumps(facts)
    assert facts["setup_marker"] == {"seconds": 12}


def test_report_fails_without_run_role():
    allow = envcheck.load_allowlist()
    fetch, _ = fake_network(allow)
    now = dt.datetime(2027, 3, 14, 7, 0, tzinfo=dt.timezone.utc)
    results = envcheck.run_checks(envcheck.load_checks(), allow, fetch)
    nowhere = Path("/nonexistent/marker.json")
    bad = envcheck.build_report(results, envcheck.environment_facts({}, nowhere), "r1", now)
    good = envcheck.build_report(results, envcheck.environment_facts({"BLUEBIRD_ROLE": "run"}, nowhere), "r2", now)
    assert not bad["passed"] and good["passed"]
    assert good["time_utc"] == "2027-03-14T07:00:00Z"


def test_run_ids_are_unique():
    now = dt.datetime(2027, 3, 14, 7, 0, tzinfo=dt.timezone.utc)
    a, b = envcheck.new_run_id(now), envcheck.new_run_id(now)
    assert a != b and a.startswith("envcheck-20270314T070000Z-")


def test_main_writes_report_and_exit_code(tmp_path, monkeypatch, capsys):
    allow = envcheck.load_allowlist()
    fetch, _ = fake_network(allow)
    monkeypatch.setattr(envcheck, "http_fetch", fetch)
    monkeypatch.setattr(envcheck.run_checks, "__defaults__", (fetch,))
    monkeypatch.setenv("BLUEBIRD_ROLE", "run")
    monkeypatch.setattr(envcheck, "SETUP_MARKER", tmp_path / "none.json")
    assert envcheck.main(["--out-dir", str(tmp_path), "--run-id", "envcheck-test"]) == 0
    report = json.loads((tmp_path / "envcheck-test.json").read_text())
    assert report["passed"] and len(report["results"]) == 13  # 9 + RRFS ops + ECMWF ENS (1.6) + Kalshi, WxChallenge (F6) + land tiles (Long Sky)
    assert "ALL PASSED" in capsys.readouterr().out

    monkeypatch.delenv("BLUEBIRD_ROLE")
    assert envcheck.main(["--out-dir", str(tmp_path), "--run-id", "envcheck-test2"]) == 1
