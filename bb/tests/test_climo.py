"""bb.climo: KRDU history fetch/store and night cutting, on recorded IEM replies, offline."""

import gzip
from datetime import date, datetime, timezone

import pytest

from bb import cli, climo, config, net, units

from .test_obs_cli import FIX

IEM = FIX / "iem"


def fx(name: str) -> str:
    return (IEM / name).read_text()


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("BLUEBIRD_RUN_ID", "t20261130T190000Z")
    monkeypatch.setenv("BLUEBIRD_CASE", "test-case")
    net.reset_default(net.Session(None, use_cache=False, opener=lambda r, t: (_ for _ in ()).throw(AssertionError("network"))))
    yield tmp_path
    net.reset_default(None)


def merged_2023() -> str:
    return climo.merge_reports(fx("climo_rdu_20230311_routine.csv"), fx("climo_rdu_20230311_special.csv"))


def test_history_url_one_report_type_and_winter_span():
    u = climo.history_url(2025, "special")
    assert u.startswith("https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?station=RDU")
    assert "report_type=4" in u and "report_type=3" not in u
    assert "sts=2024-12-01T00%3A00Z" in u and "ets=2025-04-01T00%3A00Z" in u
    assert "data=wxcodes" in u and "data=alti" in u


def test_merge_orders_and_tags_reports():
    lines = merged_2023().splitlines()
    assert lines[0].endswith(",report_type")
    assert lines[-1].startswith("RDU,2023-03-12 11:53") and lines[-1].endswith(",special")
    assert lines[-2].startswith("RDU,2023-03-12 11:51") and lines[-2].endswith(",routine")


def test_merge_header_only_specials_1996():
    text = climo.merge_reports(fx("climo_rdu_19960107_routine.csv"), fx("climo_rdu_19960107_special.csv"))
    rows = climo.parse_history(text)
    assert rows and all(r["routine"] for r in rows)
    assert rows[0]["valid_utc"].endswith(":00:00Z")  # SAO era: routine on the hour


def test_merge_rejects_different_columns():
    with pytest.raises(ValueError):
        climo.merge_reports("station,valid,tmpf\nRDU,2023-01-01 00:51,30\n", "station,valid\nRDU,2023-01-01 00:52\n")


def test_parse_history_si_and_extras():
    rows = climo.parse_history(merged_2023())
    first = rows[0]
    assert first["routine"] and first["t2m_k"] == pytest.approx(units.f_to_k(51))
    assert first["altimeter_pa"] == pytest.approx(units.to_si(29.92, "inHg", "pressure"))
    assert first["sky_base_m"] == pytest.approx(12000 * 0.3048)
    assert first["snow_depth_m"] is None and first["wxcodes"] == ""
    last = rows[-1]
    assert not last["routine"] and last["wxcodes"] == "-RAPL BR" and last["trace"]


def test_store_is_reproducible_and_summed(sandbox):
    text = merged_2023()
    p1 = climo.write_winter(2023, text).read_bytes()
    p2 = climo.write_winter(2023, text).read_bytes()
    assert p1 == p2 and gzip.decompress(p1).decode() == text
    sums = climo.write_sums().read_text()
    assert "RDU_2023.csv.gz" in sums
    assert climo.read_winter_text(2023) == text


def test_night_bounds_across_spring_forward():
    a, b = climo.night_bounds(date(2023, 3, 11))
    assert a == datetime(2023, 3, 11, 23, 0, tzinfo=timezone.utc)   # 18:00 EST
    assert b == datetime(2023, 3, 12, 11, 0, tzinfo=timezone.utc)   # 07:00 EDT: 12 h night
    a, b = climo.night_bounds(date(2022, 11, 5))
    assert (b - a).total_seconds() == 14 * 3600                     # fall back: 14 h night


def test_nights_cut_and_coverage():
    rows = climo.parse_history(merged_2023())
    ns = climo.nights(rows)
    assert list(ns) == [date(2023, 3, 11)]
    n = ns[date(2023, 3, 11)]
    times = [r["valid_utc"] for r in n["rows"]]
    assert times[0] == "2023-03-11T23:51:00Z" and times[-1] == "2023-03-12T10:51:00Z"
    assert n["coverage"] == {"hours": 12, "max_gap_h": 1.0, "ok": True}


def test_coverage_flags_gaps():
    rows = climo.parse_history(merged_2023())
    n = climo.nights(rows)[date(2023, 3, 11)]
    holed = [r for r in n["rows"] if not ("T02:" <= r["valid_utc"][10:14] <= "T05:")]
    c = climo.coverage(holed, n["start_utc"], n["end_utc"])
    assert not c["ok"] and c["max_gap_h"] == 5.0
    missing_t = [dict(r, t2m_k=None) for r in n["rows"]]
    assert climo.coverage(missing_t, n["start_utc"], n["end_utc"])["hours"] == 0


def test_fetch_waits_out_busy_and_rejects_junk():
    calls, slept = [], []
    replies = iter([b"Too many requests from your IP address, slow down.",
                    fx("climo_rdu_20230311_routine.csv").encode(),
                    fx("climo_rdu_20230311_special.csv").encode()])

    def getter(url, rng):
        calls.append(url)
        return next(replies)

    text = climo.fetch_winter(2023, getter=getter, sleep=slept.append)
    assert len(calls) == 3 and 30 in slept and text == merged_2023()
    with pytest.raises(ValueError):
        climo.fetch_winter(2023, getter=lambda u, r: b"<html>error</html>", sleep=lambda s: None)
    with pytest.raises(RuntimeError):
        climo.fetch_winter(2023, getter=lambda u, r: b"Too many requests", sleep=lambda s: None)


def test_bb_climo_nights_offline(sandbox, capsys):
    climo.write_winter(2023, merged_2023())
    assert cli.main(["climo", "nights", "--from", "2023", "--to", "2023"]) == 0
    out = capsys.readouterr().out
    assert "KRDU history, winters 2023-2023" in out and "2023" in out


def test_bb_climo_rejects_out_of_range():
    with pytest.raises(SystemExit):
        cli.main(["climo", "nights", "--from", "1990", "--to", "1991"])


def test_bb_climo_fetch_skips_stored(sandbox, monkeypatch, capsys):
    climo.write_winter(2023, merged_2023())
    monkeypatch.setattr(climo, "fetch_winter", lambda w: (_ for _ in ()).throw(AssertionError("fetched")))
    assert cli.main(["climo", "fetch", "--from", "2023", "--to", "2023"]) == 0
    assert (sandbox / "data/climo/krdu/SHA256SUMS").exists()


def test_whole_celsius_readings_flagged():
    assert climo._whole_c(26.6) and climo._whole_c(44.6)
    assert not climo._whole_c(32.0) and not climo._whole_c(37.0) and not climo._whole_c(None)
    rows = climo.parse_history(merged_2023())
    assert not any(r["t_whole_c"] for r in rows)
