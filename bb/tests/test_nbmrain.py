"""Level 4.4a segment 6"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from bb import nbmrain, raincli

FIX = Path(__file__).parent / "fixtures" / "nbmrain"
CYC = datetime(2026, 12, 12, 18, tzinfo=timezone.utc)


@dataclass
class PV:
    value: float


class Server:
    """idx from the fixtures; a 'message' names its byte range, and `values` maps the idx line's
    (window, extra) to the value decoded from it."""

    def __init__(self, values):
        self.values, self.lines = values, {}
        for f in (18, 24):
            text = (FIX / f"f0{f}_apcp.idx").read_text()
            for ln in text.splitlines():
                p = ln.split(":")
                self.lines[(f, int(p[1]))] = (p[5], p[6])
        self.urls = []

    def __call__(self, url, rng=None, *a, **k):
        f = int(url.split(".f")[-1][:3])
        if url.endswith(".idx"):
            if f not in (18, 24):
                raise FileNotFoundError(url)
            return (FIX / f"f0{f}_apcp.idx").read_bytes()
        self.urls.append(url)
        a, b = (int(x) for x in rng.split("=")[1].split("-"))
        return (b"GRIB" + repr((f, a)).encode()).ljust(b - a + 1, b" ")


def decoder(srv):
    def decode(msg, lat, lon):
        f, off = ast.literal_eval(msg[4:].decode())
        fc, extra = srv.lines[(f, off)]
        return PV(srv.values.get((fc, extra), 0.0))
    return decode


VALUES = {("12-18 hour acc fcst", "prob >0.254"): 30.0, ("18-24 hour acc fcst", "prob >0.254"): 60.0,
          ("12-24 hour acc fcst", "prob >0.254"): 70.0,
          ("12-18 hour acc fcst", "50% level"): 1.0, ("18-24 hour acc fcst", "50% level"): 4.0,
          ("18-24 hour acc fcst", "90% level"): 9.0}


def test_windows_parse_pop_and_percentiles():
    wins = nbmrain.rain_windows(CYC, {24: (FIX / "f024_apcp.idx").read_text()})
    spans = {(w["hours"], w["end_utc"]) for w in wins}
    assert (6, "2026-12-13T18:00:00Z") in spans and (12, "2026-12-13T18:00:00Z") in spans
    six = next(w for w in wins if w["hours"] == 6)
    assert six["pop"] is not None and set(six["pcts"]) == {10, 50, 90}


def test_exact_12h_window():
    srv = Server(VALUES)
    start, end = datetime(2026, 12, 13, 6, tzinfo=timezone.utc), datetime(2026, 12, 13, 18, tzinfo=timezone.utc)
    r = nbmrain.pull({"lat": 42.36, "lon": -71.0}, start, end, datetime(2026, 12, 13, 2, tzinfo=timezone.utc),
                     getter=srv, decode=decoder(srv))
    assert r["cycle_utc"] == "2026-12-12T18:00:00Z" and r["covers"] == ["2026-12-13T06:00:00Z", "2026-12-13T18:00:00Z"]
    s = r["summary"]
    assert s["exact"] and s["any_rain_lo"] == s["any_rain_hi"] == 0.7
    assert abs(s["sum_median_m"] - 0.005) < 1e-9                     # 1 mm + 4 mm, in metres
    assert r["buckets"][1]["qpf_m"]["90"] == 0.009


def test_exact_window_never_below_its_wettest_bucket_and_range_without_one():
    rows = [{"start_utc": "a", "pop": 0.43, "qpf_m": {"10": 0, "50": 0, "90": 0}},
            {"start_utc": "b", "pop": 0.01, "qpf_m": {"10": 0, "50": 0, "90": 0}}]
    assert nbmrain.summarise(rows, 0.40)["any_rain_lo"] == 0.43
    s = nbmrain.summarise(rows, None)
    assert (s["any_rain_lo"], s["any_rain_hi"], s["exact"]) == (0.43, 0.44, False)


def test_lines_and_local_time():
    srv = Server(VALUES)
    start = raincli.when("2026-12-13T01:00", "America/New_York")
    assert start == datetime(2026, 12, 13, 6, tzinfo=timezone.utc)
    d = {"place": "kbos", "tz": "America/New_York", **nbmrain.pull(
        {"lat": 42.36, "lon": -71.0}, start, datetime(2026, 12, 13, 18, tzinfo=timezone.utc),
        datetime(2026, 12, 13, 2, tzinfo=timezone.utc), getter=srv, decode=decoder(srv))}
    text = "\n".join(raincli.lines(d))
    assert "70%" in text and "Sun 13 Dec 01:00" in text and "percentiles don't add" in text


def test_no_cycle_is_a_gap_not_a_crash():
    def dead(url, rng=None, *a, **k):
        raise OSError("down")
    r = nbmrain.pull({"lat": 0, "lon": 0}, datetime(2026, 12, 13, 6, tzinfo=timezone.utc),
                     datetime(2026, 12, 13, 18, tzinfo=timezone.utc), datetime(2026, 12, 13, 2, tzinfo=timezone.utc),
                     getter=dead)
    assert r["summary"] is None and r["gaps"]
