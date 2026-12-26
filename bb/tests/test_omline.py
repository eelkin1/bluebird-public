"""Open-Meteo's second line (JC-AT-9): used only on a refusal, only for Open-Meteo, and small."""

import http.client
import json
import threading
import urllib.error
import urllib.request
import zlib
from types import SimpleNamespace

import pytest

from bb import net, omline
from bb.minute import meteo
from bb.minute import service as V

URL = "https://ensemble-api.open-meteo.com/v1/ensemble?latitude=40.0&longitude=-83.0&models=gem_global"
C = {"weight_day": 3000, "members": {"x": 1}, "calls_day": 2, "mb_day": 1, "most_mb": 1, "timeout_s": 5, "at_once": 1, "wait_s": 1, "waiting": 3, "most_held_mb": 480}


def refuse():
    raise net.Throttled("open-meteo-ens: HTTP 429 twice this run")


def test_the_second_line_is_asked_only_after_a_refusal():
    asked = []

    def second(url, timeout):
        asked.append(url)
        return b"{}"

    def other(e):
        def first():
            raise e
        return first
    assert omline.through(lambda: b"direct", URL, second=second) == b"direct" and not asked
    assert omline.through(refuse, URL, second=second) == b"{}" and asked == [URL]
    for e in (net.BudgetSpent("our own cap"), net.HostDown("silent"), OSError("network")):
        with pytest.raises(type(e)):
            omline.through(other(e), URL, second=second)
    with pytest.raises(net.Throttled):
        omline.through(refuse, "https://mesonet.agron.iastate.edu/x", second=second)
    assert asked == [URL]


def test_when_both_refuse_the_first_refusal_stands(monkeypatch):
    def dead(url, timeout):
        raise OSError("down")
    with pytest.raises(net.Throttled, match="429"):
        omline.through(refuse, URL, second=dead)
    monkeypatch.delenv("MINUTE_PASSWORD", raising=False)
    with pytest.raises(net.Throttled, match="429"):
        omline.through(refuse, URL)


@pytest.mark.parametrize("url,ok", [
    (URL, True),
    ("https://api.open-meteo.com/v1/forecast?latitude=1", True),
    ("https://ensemble-api.open-meteo.com/data/cmc_gem_geps/static/meta.json", True),
    ("http://api.open-meteo.com/v1/forecast", False),
    ("https://api.open-meteo.com.evil.org/v1/forecast", False),
    ("https://x@api.open-meteo.com/v1/forecast", False),
    ("https://api.open-meteo.com:444/v1/forecast", False),
    ("https://api.open-meteo.com/data/../v1/x", False),
    ("https://api.open-meteo.com/data/%2e%2e/x", False),
    ("https://api.open-meteo.com/v1/forecast\r\nX: y", False),
    ("https://169.254.169.254/computeMetadata/v1/", False),
    ("file:///etc/passwd", False)])
def test_the_server_fetches_nothing_but_open_meteo(url, ok):
    assert meteo.allowed(url) is ok


def test_a_redirect_is_never_followed():
    assert meteo._Stay().redirect_request(None, None, 302, "", {}, "https://example.org/") is None


def served(m, url=URL):
    """In a thread of its own, as on the server: serving lowers the thread's priority for good."""
    got = []

    def run():
        try:
            m.serve({"url": url}, lambda doc: got.append(doc["body"]) or 600_000)
        except Exception as e:  # noqa: BLE001
            got.append(e)
    t = threading.Thread(target=run)
    t.start()
    t.join()
    if isinstance(got[0], Exception):
        raise got[0]
    return got[0]


def test_the_committed_settings_turn_it_on_and_fit_together():
    c = V.load(V.Path(V.__file__).resolve().parents[2])[0]
    assert c["meteo"]["enabled"] is True and c["sky"]["enabled"] is True and all(isinstance(k, str) for k in (*c["meteo"], *c["sky"]))
    meteo.Meteo(c["meteo"])
    assert c["meteo"]["timeout_s"] + c["meteo"]["wait_s"] < omline.WAIT_S


def test_a_crowd_is_turned_away_at_once():
    go, m = threading.Event(), meteo.Meteo(C | {"waiting": 0, "calls_day": 9}, get=lambda u, most, t: go.wait(5) and b"{}", held=lambda: 1)
    first = threading.Thread(target=served, args=(m,))
    first.start()
    while not m.used()["calls"]:
        pass
    with pytest.raises(OSError, match="busy"):
        served(m)
    go.set()
    first.join()
    assert served(m) == "{}"


def test_the_days_share_runs_out_and_comes_back():
    day = ["2026-12-23"]
    m = meteo.Meteo(C, get=lambda u, most, t: b"{}", held=lambda: 100, today=lambda: day[0])
    assert served(m) == served(m) == "{}" and m.used() == {"day": "2026-12-23", "calls": 2, "sent_mb": 1.2, "weight": 2}
    with pytest.raises(OSError, match="used up"):
        served(m)
    day[0] = "2026-12-24"
    assert served(m) == "{}"
    with pytest.raises(ValueError):
        served(m, "https://example.org/")


def test_short_of_memory_it_says_no_and_the_slot_comes_back():
    mb = [500]
    m = meteo.Meteo(C, get=lambda u, most, t: b"{}", held=lambda: mb[0])
    with pytest.raises(OSError, match="alerts come first"):
        served(m)
    mb[0] = 100
    assert served(m) == "{}" and m.used()["calls"] == 1


@pytest.fixture
def line(monkeypatch):
    from bb import config, minuteserver
    real, c = config.load, {"host": "h", "open_meteo": True}
    monkeypatch.setattr(config, "load", lambda n: c if n == "minuteserver" else real(n))
    monkeypatch.setenv("MINUTE_PASSWORD", "a long made up password")
    monkeypatch.setattr(omline, "_rest", [0.0])
    monkeypatch.setattr(omline, "_slow", [0])
    sent = []

    def answer(fail=None):
        def call(host, path, body, timeout):
            sent.append(body)
            if fail:
                raise fail
            return {"body": "{}"}
        monkeypatch.setattr(minuteserver, "call", call)
    return SimpleNamespace(c=c, sent=sent, answer=answer)


def test_the_same_page_twice_is_two_orders(line):
    line.answer()
    assert omline.ask(URL) == omline.ask(URL) == b"{}" and line.sent[0] != line.sent[1]


def test_the_switch_stops_the_asking(line):
    line.answer()
    line.c["open_meteo"] = False
    with pytest.raises(net.Throttled):
        omline.through(refuse, URL)
    assert line.sent == []


@pytest.mark.parametrize("fail", [http.client.IncompleteRead(b"x"), EOFError(), zlib.error("cut"), TimeoutError(), ValueError("dripped")])
def test_a_broken_answer_leaves_the_first_refusal_and_rests_the_line(line, fail):
    line.answer(fail)
    for _ in range(2):
        with pytest.raises(net.Throttled, match="429"):
            omline.through(refuse, URL)
    assert len(line.sent) == 1


def test_a_signed_ask_goes_through_the_server_and_an_unsigned_one_does_not():
    m, key = meteo.Meteo(C, get=lambda u, most, t: json.dumps({"x": "é" * 3000}).encode(), held=lambda: 100), b"k"
    srv = V.web(SimpleNamespace(lock=threading.Lock()), key, 0, meteo=m)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def ask(k):
        body, stamp = json.dumps({"url": URL}).encode(), str(int(V.time.time()))
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/minute/meteo", data=body,
                                     headers={"X-Stamp": stamp, "X-Sign": V.sign(k, stamp, "/minute/meteo", body)})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5) as r:
            return json.loads(r.read())
    try:
        assert json.loads(ask(key)["body"])["x"][0] == "é" and m.used()["calls"] == 1
        for _ in range(200):                                  # the server counts the bytes just after it has sent them
            if m.used()["sent_mb"] > 0:
                break
            V.time.sleep(0.01)
        assert m.used()["sent_mb"] > 0
        with pytest.raises(urllib.error.HTTPError):
            ask(b"wrong")
        assert m.used()["calls"] == 1
    finally:
        srv.shutdown()


@pytest.mark.parametrize("took, asked", [(15.0, 3), (5.0, 6)])
def test_three_slow_failures_rest_it_but_quick_ones_never_do(line, monkeypatch, took, asked):
    import urllib.error
    at = [1000.0]
    monkeypatch.setattr(omline, "time", SimpleNamespace(monotonic=lambda: at[0]))
    line.answer()
    from bb import minuteserver

    def call(*a):
        line.sent.append(a)
        at[0] += took
        raise urllib.error.HTTPError(URL, 502, "busy", None, None)
    monkeypatch.setattr(minuteserver, "call", call)
    for _ in range(6):
        with pytest.raises(net.Throttled):
            omline.through(refuse, URL)
    assert len(line.sent) == asked


def test_the_days_share_is_counted_by_size_as_open_meteo_does():
    """"""
    c = V.load(V.Path(V.__file__).resolve().parents[2])[0]["meteo"]
    from bb import snowfamilies as sf
    assert {f["model"] for f in (sf.FAMILIES | sf.BESIDE | {"g": sf.GEFS_OM}).values()} <= set(c["members"])
    w, e = lambda u: meteo.weight(u, c["members"]), "https://ensemble-api.open-meteo.com/v1/ensemble?latitude=1&longitude=2"
    assert w("https://ensemble-api.open-meteo.com/data/ecmwf_ifs025_ensemble/static/meta.json") == 1
    assert w(e + "&models=ecmwf_ifs025&hourly=snowfall%2Cprecipitation%2Ctemperature_2m&forecast_days=7&past_days=0") == pytest.approx(15.3)
    assert w(e + "&models=gem_global_ensemble&hourly=snowfall&forecast_days=16&past_days=12") == pytest.approx(4.2)
    assert w(e.replace("latitude=1", "latitude=1,2,3") + "&models=new_one&hourly=snowfall&forecast_days=7") == pytest.approx(19.2)
    assert w("https://api.open-meteo.com/v1/forecast?latitude=1&longitude=2&hourly=a,b&daily=c&forecast_days=7") == 1
    big = e + "&models=ecmwf_ifs025&hourly=a,b,c&forecast_days=7"
    m = meteo.Meteo(c | {"weight_day": 40, "mb_day": 99}, get=lambda u, most, t: b"{}", held=lambda: 1)
    served(m, big), served(m, big)
    with pytest.raises(OSError, match="used up"):
        served(m, big)
    assert m.used()["weight"] == 31 and served(m, "https://api.open-meteo.com/data/x/static/meta.json") == "{}"
