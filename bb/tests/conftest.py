"""Shared test guards: tests run offline (CLAUDE.md)."""

import pytest


@pytest.fixture(autouse=True)
def _no_live_snow_extras(monkeypatch):
    """"""
    from bb import fullpull
    monkeypatch.setattr(fullpull, "family_entries", lambda ev, now: ({}, []))
    monkeypatch.setattr(fullpull, "nbm_snow_rows", lambda ev, now: [])
    from bb import snowfamilies
    real = snowfamilies.event_entries
    monkeypatch.setattr(snowfamilies, "event_entries",
                        lambda ev, now=None, get=None, **k: real(ev, now, get, **k) if get else ({}, ["offline test"]))
    side = snowfamilies.beside_entries
    monkeypatch.setattr(snowfamilies, "beside_entries",
                        lambda ev, now=None, get=None, **k: side(ev, now, get) if get else ({}, []))


@pytest.fixture(autouse=True)
def _no_live_blend_line(monkeypatch):
    """"""
    from bb import skillq
    monkeypatch.setattr(skillq, "_blend", lambda now, stations: {})


@pytest.fixture(autouse=True)
def _no_live_place_lookups(monkeypatch, tmp_path):
    """bb/anyplace.py's on-demand NWS lookups reach the network; offline they fail like an outage
    (time zone falls back to Eastern, no neighbour offices). Its cache goes to the test's tmp folder."""
    from bb import anyplace

    def offline(url, session=None):
        raise OSError("offline test")
    monkeypatch.setattr(anyplace, "_nws", offline)
    monkeypatch.setattr(anyplace, "CACHE", tmp_path / "places")
    monkeypatch.setattr(anyplace, "_MEM", {})


@pytest.fixture(autouse=True)
def _the_real_alert_server_never_hears_a_test(monkeypatch):
    """"""
    import urllib.request
    from bb import minutelink
    real, live = urllib.request.urlopen, [minutelink.cfg().get("host") or "none", "compute.googleapis.com"]

    def guarded(req, *a, **k):
        if any(h in getattr(req, "full_url", str(req)) for h in live):
            raise OSError("offline test")
        return real(req, *a, **k)
    monkeypatch.setattr(urllib.request, "urlopen", guarded)


@pytest.fixture(autouse=True)
def _his_watched_places_stay_out_of_tests(monkeypatch, tmp_path):
    """"""
    from bb import config, watchspots
    real, repo = watchspots._log, config.ROOT
    monkeypatch.setattr(watchspots, "_log", lambda root: tmp_path / "no-places.jsonl" if (root or config.ROOT) == repo else real(root))


@pytest.fixture(autouse=True)
def _no_live_plan_pages(monkeypatch):
    """A plan's own page reads the Weather Service (bb.planpage); tests that want one pass a fake."""
    from bb import requests, sweep
    monkeypatch.setattr(sweep, "PLAN_PAGE", None)
    monkeypatch.setattr(requests, "PLAN_PAGE", None)


@pytest.fixture(autouse=True)
def _local_forecasts_offline(monkeypatch):
    """bb.localcast reads the Weather Service whenever a sweep or a reply runs; tests that want a forecast set FETCH."""
    from bb import localcast

    def offline(p, now, **kw):
        raise OSError("offline test")
    monkeypatch.setattr(localcast, "FETCH", offline)


@pytest.fixture(autouse=True)
def _usage_records_stay_in_tmp(monkeypatch, tmp_path):
    """bb.requests.usage_cost calls bb.usage.snapshot, which wrote over the repo's newest real usage record
    (ops/runs/usage/) whenever a test took a request. Tests that need these folders set them again."""
    monkeypatch.setenv("BLUEBIRD_SESSION_DIR", str(tmp_path / "usage-sessions"))
    monkeypatch.setenv("BLUEBIRD_USAGE_DIR", str(tmp_path / "usage-records"))


@pytest.fixture(autouse=True)
def _lock_check_offline(monkeypatch):
    """bb.lockstate reads the working copy, which is mid-edit while building. Here it reports the lock holding; tests of
    a blocked lock set lockstate.CHECK themselves, and test_lockrecord.py runs the real check."""
    from bb import lockstate
    monkeypatch.setattr(lockstate, "CHECK", lambda root: (0, {"status": "match", "mode": "enforce", "changed": []}))


@pytest.fixture(autouse=True)
def _official_alerts_offline(monkeypatch):
    """A push asks the Weather Service what is out for its places (bb.pushofficial): nothing is, unless a test says so."""
    from bb import pushofficial
    monkeypatch.setattr(pushofficial, "READ", lambda lat, lon: [])


@pytest.fixture(autouse=True)
def _no_live_days(monkeypatch):
    """A window with no number of its own gets one from its days (bb.askextra.by_day), which would read live models here."""
    from bb import askextra
    real = askextra.by_day

    def offline(ev, tz, now, windows_fn=None, build_fn=None):
        return real(ev, tz, now, windows_fn, build_fn) if windows_fn or build_fn else ([], None, [])
    monkeypatch.setattr(askextra, "by_day", offline)


@pytest.fixture(autouse=True)
def _no_live_same_day_numbers(monkeypatch):
    """"""
    from types import SimpleNamespace

    from bb import watchdog
    monkeypatch.setattr(watchdog, "SAMEDAY", lambda words, f: SimpleNamespace(pid=2 ** 22 + 7))
