"""Level 4.4a segment 5: members and NBM for the year-round test, one fetch per message read at
both stations (bb.yrpull members; JC-141). Synthetic bytes only."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import pytest

from bb import config, ens, yrpull


@dataclass
class PV:
    value: float
    valid: str


def _msg(tag: str) -> bytes:
    return b"GRIB" + tag.encode().ljust(28, b"_")


class Server:
    """GEFS .idx files and ECMWF .index files with 32-byte 'messages' that name what they are."""

    def __init__(self, missing_init=None):
        self.missing, self.files, self.ranges = missing_init, {}, []

    def __call__(self, url, rng=None, *a, **k):
        if self.missing and self.missing in url:
            raise FileNotFoundError(url)
        if url.endswith(".idx"):                          # GEFS: TMP instant + TMIN 6 h
            f = int(url.split(".f")[-1][:3])
            d = url.split("gefs.")[1][:8] + url.split("/")[-4]
            return (f"1:0:d={d}:TMP:2 m above ground:{f} hour fcst:\n"
                    f"2:32:d={d}:TMIN:2 m above ground:{f - 6}-{f} hour min fcst:\n"
                    f"3:64:d={d}:UGRD:10 m above ground:{f} hour fcst:\n").encode()
        if url.endswith(".index"):
            f = int(url.split("-")[-3].rstrip("h"))
            rows = []
            for n in (1, 2):
                for i, p in enumerate(("2t", "mn2t3")):
                    off = 64 * n + 32 * i
                    rows.append({"levtype": "sfc", "step": str(f) if p == "2t" else f"{f - 3}-{f}", "type": "pf",
                                 "number": str(n), "date": "x", "param": p, "_offset": off, "_length": 32})
            return "\n".join(json.dumps(r) for r in rows).encode()
        self.ranges.append((url, rng))
        a = int(rng.split("=")[1].split("-")[0])
        f = url.split("-")[-3].rstrip("h") if "enfo" in url else url.split(".f")[-1][:3]
        return _msg(f"{f}:{a}")


def decode(msg: bytes, lat, lon):
    f, _ = msg[4:].decode().strip("_").split(":")
    init = decode.init
    return PV(280.0 + (lat - 35.0) * -1.0, (init + timedelta(hours=int(f))).strftime("%Y%m%d%H%M"))


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setitem(ens._src("gefs"), "members", ["gec00", "gep01"])
    yield


def test_gefs_one_fetch_two_stations_and_fallback(small):
    day = date(2025, 1, 15)                       # issue 15:00 EST = 20Z: newest GEFS past 4.2 h is 12Z
    srv = Server()
    decode.init = datetime(2025, 1, 15, 12, tzinfo=timezone.utc)
    r = yrpull.members_one("gefs", day, srv, decode)
    assert r["status"] == "ok" and r["init"] == "2025-01-15T12:00:00Z" and not r["fallback"]
    kbos, krdu = r["by_station"]["KBOS"], r["by_station"]["KRDU"]
    assert set(kbos["inst"]) == {"gec00", "gep01"}
    t = next(iter(kbos["inst"]["gec00"]))
    assert kbos["inst"]["gec00"][t] < krdu["inst"]["gec00"][t]          # Boston colder in the fake
    # every message fetched once although two stations read it
    assert len(srv.ranges) == len(set(srv.ranges))
    assert len(kbos["inst"]["gec00"]) == 16
    srv2 = Server(missing_init="gefs.20250115/12")
    decode.init = datetime(2025, 1, 15, 6, tzinfo=timezone.utc)
    r2 = yrpull.members_one("gefs", day, srv2, decode)
    assert r2["status"] == "ok" and r2["init"] == "2025-01-15T06:00:00Z" and r2["fallback"]


def test_ecmwf_members(small):
    decode.init = datetime(2025, 7, 14, 12, tzinfo=timezone.utc)      # 15:00 EDT = 19Z: 12Z not past 7.8 h
    r = yrpull.members_one("ecmwf", date(2025, 7, 15), Server(), decode)
    assert r["init"] == "2025-07-15T00:00:00Z" or r["init"] == "2025-07-14T12:00:00Z"
    assert set(r["by_station"]["KRDU"]["inst"]) == {"pf01", "pf02"}
    assert r["by_station"]["KRDU"]["period_min_end"]


def test_run_members_resume(tmp_path, monkeypatch, small):
    monkeypatch.setattr(yrpull.yrframe, "days", lambda thin=False, cfg=None: [date(2025, 1, 15)])
    decode.init = datetime(2025, 1, 15, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(yrpull, "nbm_one", lambda d, g, c: {"status": "ok", "cycle_utc": "x", "by_station": {}})
    rep = yrpull.run_members("y1", getter=Server(), out=tmp_path / "m", nbm_out=tmp_path / "n",
                             sources=["gefs"], decode=decode)
    assert (rep["ok"], rep["remaining"]) == (2, 0) and rep["result"] == "year-round members pull complete"
    rep2 = yrpull.run_members("y2", getter=Server(), out=tmp_path / "m", nbm_out=tmp_path / "n",
                              sources=["gefs"], decode=decode)
    assert rep2["ok"] == 0 and rep2["remaining"] == 0


def test_blocked_source_is_skipped_and_others_continue(tmp_path, monkeypatch, small):
    days = [date(2025, 1, d) for d in (3, 6, 9, 12, 15)]
    monkeypatch.setattr(yrpull.yrframe, "days", lambda thin=False, cfg=None: days)
    calls = []

    def nbm(d, g, c):
        calls.append(d)
        return {"status": "error", "error": "403"}

    monkeypatch.setattr(yrpull, "nbm_one", nbm)
    monkeypatch.setattr(yrpull, "members_one", lambda s, d, *a: {"status": "ok", "init": "x", "by_station": {}})
    rep = yrpull.run_members("y3", out=tmp_path / "m", nbm_out=tmp_path / "n", sources=["gefs"])
    assert rep["skipped_sources"] == ["nbm"] and rep["ok"] == 5 and len(calls) < 5


def test_ecmwf_archive_reads_google_only_and_404_is_missing(small):
    """Early 2024 has no 0.25 deg ENS on Google's mirror: 404 there is 'missing', never a try on AWS."""
    import urllib.error
    seen = []

    def g(url, rng=None, *a, **k):
        seen.append(url)
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    r = yrpull.members_one("ecmwf", date(2024, 1, 3), g, decode)
    assert r["status"] == "missing"
    assert seen and all("storage.googleapis.com" in u for u in seen)

    def blocked(url, rng=None, *a, **k):
        raise OSError("Tunnel connection failed: 403 Forbidden")

    assert yrpull.members_one("ecmwf", date(2024, 1, 3), blocked, decode)["status"] == "error"
