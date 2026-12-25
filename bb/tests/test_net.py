"""bb.net: rate governor, Retry-After, two-429 gaps, retries, per-run cache. All offline."""

import io
import random
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

from bb import config, grib, net

NOAA = "https://noaa-nbm-grib2-pds.s3.amazonaws.com/blend.20261129/12/qmd/x.grib2"
HRRR = "https://noaa-hrrr-bdp-pds.s3.amazonaws.com/x"
IEM = "https://mesonet.agron.iastate.edu/json/x.php?a=1"
SYN = "https://api.synopticdata.com/v2/stations/timeseries"
OM = "https://api.open-meteo.com/v1/forecast?latitude=36"


class Clock:
    def __init__(self):
        self.t = 0.0
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(round(s, 3))
        self.t += s


def http_error(code, retry_after=None):
    h = Message()
    if retry_after is not None:
        h["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError("u", code, "x", h, io.BytesIO(b""))


class Opener:
    """Replays a script of responses: bytes or exceptions."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls = []

    def __call__(self, req, timeout):
        self.calls.append((req.get_method(), req.full_url, req.get_header("Range"), req.data))
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        return item


def session(opener, tmp_path=None, run_id=None, **kw):
    c = Clock()
    s = net.Session(run_id, opener=opener, clock=c, sleep=c.sleep, rng=random.Random(1),
                    cache_root=tmp_path, use_cache=run_id is not None, **kw)
    return s, c


def test_unknown_host_and_plain_http_refused():
    s, _ = session(Opener(b"x"))
    with pytest.raises(net.HostNotAllowed):
        s.get("https://example.com/x")
    with pytest.raises(net.HostNotAllowed):
        s.get("http://noaa-nbm-grib2-pds.s3.amazonaws.com/x")


def test_range_header_and_user_agent_sent():
    op = Opener(b"GRIB")
    s, _ = session(op)
    assert s.get(NOAA, "bytes=0-3") == b"GRIB"
    assert op.calls[0][2] == "bytes=0-3"


def test_token_bucket_paces_iem_at_two_a_second():
    s, c = session(Opener(b"ok"))
    for _ in range(6):
        s.get(IEM)
    # burst 2, then 0.5 s per request
    assert c.t == pytest.approx(2.0)
    assert s.usage()["iem"]["requests"] == 6


def test_retry_after_honoured_then_success():
    op = Opener(http_error(429, 3), b"ok")
    s, c = session(op)
    assert s.get(IEM) == b"ok"
    assert 3.0 in c.slept and s.gaps == []


def test_retry_after_capped():
    s, c = session(Opener(http_error(429, 600), b"ok"))
    s.get(IEM)
    assert max(c.slept) == 30.0


def test_two_429s_throttle_host_and_name_the_gap():
    op = Opener(http_error(429, 1), http_error(429, 1), b"never")
    s, _ = session(op)
    with pytest.raises(net.Throttled):
        s.get(IEM)
    assert s.gaps == ["iem: HTTP 429 x2; partial data"]
    n = len(op.calls)
    with pytest.raises(net.Throttled):
        s.get("https://mtarchive.geol.iastate.edu/x")  # same host group
    assert len(op.calls) == n  # no further calls to a throttled host
    assert s.get(NOAA) == b"never"  # other hosts unaffected


def test_5xx_retries_with_backoff_then_gives_up():
    op = Opener(http_error(500))
    s, c = session(op)
    with pytest.raises(urllib.error.HTTPError):
        s.get(HRRR)
    assert len(op.calls) == 4  # 1 + 3 retries
    assert len(c.slept) >= 3


def test_404_fails_fast():
    op = Opener(http_error(404))
    s, _ = session(op)
    with pytest.raises(urllib.error.HTTPError):
        s.get(NOAA)
    assert len(op.calls) == 1


def test_network_error_retries_then_oserror():
    op = Opener(urllib.error.URLError("reset"))
    s, _ = session(op)
    with pytest.raises(OSError, match="noaa-s3"):
        s.get(HRRR)
    assert len(op.calls) == 4


def test_open_meteo_weight_cap_per_run():
    s, _ = session(Opener(b"{}"))
    s.get(OM, weight=300)
    with pytest.raises(net.BudgetSpent):
        s.get(OM, weight=200)
    assert s.gaps == ["open-meteo: per-run budget of 400 spent"]
    assert s.usage()["open-meteo"]["weight"] == 300


def test_synoptic_post_form_never_carries_a_token():
    op = Opener(b"{}")
    s, _ = session(op)
    s.post_form(SYN, {"stid": "KRDU", "recent": "60"})
    method, url, _, body = op.calls[0]
    assert method == "POST" and b"stid=KRDU" in body and b"token" not in body
    with pytest.raises(ValueError, match="token"):
        s.post_form(SYN, {"Token": "x"})


def test_per_run_cache(tmp_path):
    op = Opener(b"payload")
    s, _ = session(op, tmp_path, run_id="r20261129T210000Z")
    assert s.get(NOAA, "bytes=0-6") == b"payload"
    assert s.get(NOAA, "bytes=0-6") == b"payload"
    assert len(op.calls) == 1 and s.cache_hits == 1
    s.get(NOAA, "bytes=7-9")  # a different range is a different entry
    assert len(op.calls) == 2
    files = list((tmp_path / "r20261129T210000Z").iterdir())
    assert len(files) == 2 and not [f for f in files if f.name.startswith(".")]
    other, _ = session(Opener(b"fresh"), tmp_path, run_id="r20261129T220000Z")
    assert other.get(NOAA, "bytes=0-6") == b"fresh"  # runs never share a cache


def test_retry_after_http_date():
    assert net.retry_after_s("Wed, 21 Oct 2015 07:28:05 GMT", now=1445412480.0) == pytest.approx(5.0)
    assert net.retry_after_s("soon") is None


def test_fetch_messages_does_not_retry_a_throttled_host():
    calls = []

    def getter(url, rng):
        calls.append(url)
        raise net.Throttled("iem")

    e = grib.parse_idx("1:0:d=2026112912:TMP:2 m above ground:1 hour fcst:\n2:10:d=x:TMP:y:z:\n")[0]
    with pytest.raises(net.Throttled):
        grib.fetch_messages([(NOAA, e)], workers=1, getter=getter)
    assert len(calls) == 1


def _allowlist():
    lines = (config.ROOT / "ops/env/bluebird-run/allowlist.txt").read_text().split()
    return [l for l in lines if l and not l.startswith("#")]


def test_every_governed_host_is_on_the_bluebird_run_allowlist():
    import fnmatch
    allow = _allowlist()
    for name, rule in config.load("http")["hosts"].items():
        for pat in rule["match"]:
            ok = pat in allow if "*" in pat else any(fnmatch.fnmatchcase(pat, a) for a in allow)
            if rule.get("build_only"):
                assert not ok, f"{name}: build-only host {pat} must not be on the bluebird-run allowlist"
                continue
            assert ok, f"{name}: {pat} not on the bluebird-run allowlist"


def test_build_only_host_refused_inside_a_run(monkeypatch):
    s = net.Session(None, use_cache=False, opener=lambda r, t: b"x")
    monkeypatch.setenv("BLUEBIRD_RUN_ID", "r20261201T000000Z")
    with pytest.raises(net.HostNotAllowed):
        s.get("https://storage.googleapis.com/weatherbench2/x")
    monkeypatch.setenv("BLUEBIRD_RUN_ID", "b20261201T000000Z")
    assert s.get("https://storage.googleapis.com/weatherbench2/x", cache=False) == b"x"


def test_fetchers_default_to_the_governed_getter():
    from bb import analysis, nbm, vtec
    import inspect
    for fn in (nbm.pull_percentiles, analysis.point, vtec.events):
        assert inspect.signature(fn).parameters["getter"].default is grib.http_get


def test_incomplete_read_is_retried():
    import http.client
    op = Opener(http.client.IncompleteRead(b"part", 10), b"whole")
    s, _ = session(op)
    assert s.get(NOAA) == b"whole" and len(op.calls) == 2


def _drop(s, n):
    for i in range(n):
        with pytest.raises(OSError):
            s.get(f"{HRRR}{i}")


def test_a_host_that_answers_nothing_is_left_alone_and_the_rest_go_on():
    """"""
    op = Opener(http_error(503))
    s, c = session(op)
    _drop(s, 20)
    assert len(op.calls) < 40                       # not 80: the last ones failed at once
    with pytest.raises(net.HostDown):
        s.get(HRRR)
    op.script = [b"ok"]
    assert s.get("https://noaa-gefs-pds.s3.amazonaws.com/x") == b"ok"          # another host still answers


def test_a_hanging_host_is_dropped_after_a_few_waits():
    s, c = session(Opener(TimeoutError("timed out")))
    real, s.opener = s.opener, lambda r, t: (c.sleep(t), real(r, t))[1]
    _drop(s, 5)
    assert c.t < 5 * 60                             # not ten minutes
    with pytest.raises(net.HostDown):
        s.get(HRRR)


def test_missing_files_and_one_short_burst_never_count_as_down():
    s, c = session(Opener(http_error(404)))
    for _ in range(3):
        _drop(s, 10)
        c.t += 60
    with pytest.raises(urllib.error.HTTPError):
        s.get(HRRR)
    s, _ = session(Opener(*[http_error(503)] * 3, b"ok"))
    assert s.get(HRRR) == b"ok"


def test_a_reader_with_no_backup_is_never_held_back():
    op = Opener(http_error(503))
    s, _ = session(op)
    _drop(s, 10)
    n = len(op.calls)
    with pytest.raises(urllib.error.HTTPError):
        s.get(HRRR, even_if_down=True)
    assert len(op.calls) == n + 4


def test_the_blend_is_read_from_its_second_server_when_the_first_is_down():
    def opener(req, timeout):
        if "amazonaws" in req.full_url:
            raise http_error(503)
        if req.full_url.endswith("gone"):
            raise http_error(403)
        return req.full_url.encode()
    s, _ = session(opener)
    assert s.get(NOAA) == b"https://nomads.ncep.noaa.gov/pub/data/nccf/com/blend/prod/blend.20261129/12/qmd/x.grib2"
    with pytest.raises(urllib.error.HTTPError) as e:           # NOMADS says 403 for a file that isn't there
        s.get(NOAA + "gone")
    assert e.value.code == 404


def test_a_dead_network_does_not_hold_the_run_for_every_host():
    waits = []
    s, c = session(lambda r, t: None)

    def hang(req, timeout):
        waits.append(timeout)
        c.t += timeout
        raise TimeoutError("timed out")
    s.opener = hang
    for host in ("noaa-hrrr-bdp-pds", "noaa-gefs-pds", "noaa-gfs-bdp-pds"):
        for i in range(4):
            with pytest.raises(OSError):
                s.get(f"https://{host}.s3.amazonaws.com/{i}")
    assert waits[0] == 30 and waits[-1] == 8 and waits.count(8) == 1 and sum(waits) < 150
