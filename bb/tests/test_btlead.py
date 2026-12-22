"""Level 2.3 segment 9: nights 2-7 pairs, instants and the per-date fetch plan (offline)."""

from datetime import date, datetime, timezone

from bb import btlead, grib

UTC = timezone.utc


def test_pairs_cover_every_night_and_lead_once():
    p = btlead.pairs()
    flat = [(n, d) for v in p.values() for n, d in v]
    assert len(flat) == len(set(flat)) == 252 * 6
    assert (date(2024, 1, 21), 2) in p[date(2024, 1, 20)]
    assert (date(2024, 1, 26), 7) in p[date(2024, 1, 20)]
    assert min(p) == date(2021, 1, 2) and max(p) == date(2026, 2, 17)


def test_instants_and_gefs_window_are_the_nights_00_to_06z():
    assert btlead.instants(date(2024, 1, 21)) == [datetime(2024, 1, 22, h, tzinfo=UTC) for h in (0, 3, 6)]
    assert btlead.gefs_window(date(2024, 1, 21)) == (datetime(2024, 1, 22, 0, tzinfo=UTC), datetime(2024, 1, 22, 6, tzinfo=UTC))


def _idx(lines):
    return "\n".join(lines) + "\n"


def _msg(url, rng):
    a, b = rng.split("=")[1].split("-")
    return b"GRIB" + b"x" * (int(b) - int(a) - 3) if b else b"GRIB"


def test_date_rows_reads_core_qmd_and_gefs_and_marks_gaps():
    def idx_getter(url, rng):
        if "/core/" in url:
            f = int(url.split(".f")[-1][:3])
            return _idx([f"1:0:d=2024012020:TMP:2 m above ground:{f} hour fcst:",
                         f"2:100:d=2024012020:TMP:2 m above ground:{f} hour fcst:ens std dev",
                         "3:200:d=2024012020:DPT:2 m above ground:1 hour fcst:"]).encode()
        if "/qmd/" in url:
            raise OSError("404")                 # no qmd: gap rows
        f = int(url.split(".f")[-1][:3])
        return _idx([f"1:0:d=2024012012:TMP:2 m above ground:{f} hour fcst:ENS=+1",
                     f"2:100:d=2024012012:TMIN:2 m above ground:{f - 6}-{f} hour min fcst:ENS=+1",
                     "3:200:d=2024012012:RH:2 m above ground:3 hour fcst:"]).encode()

    class PV:
        valid, value = "202401220600", 271.0

    rows = btlead.date_rows(date(2024, 1, 20), [(date(2024, 1, 21), 2)], idx_getter=idx_getter,
                            msg_getter=_msg, nbm_decode=lambda m, pts: ("202401220000", [(270.0, 1.0)]),
                            gefs_decode=lambda m, lat, lon: PV())
    kinds = {(r["product"], r["field"]) for r in rows}
    assert ("core", "tmp_mean") in kinds and ("core", "tmp_sd") in kinds
    assert ("qmd", "gap") in kinds
    assert sum(r["product"] == "tmin" for r in rows) == 31
    assert {r["cycle"] for r in rows if r["product"] == "core"} == {"20240120T20Z"}
    assert {r["cycle"] for r in rows if r["product"] == "tmin"} == {"20240120T12Z"}


def test_a_message_the_archive_cannot_serve_gaps_that_product():
    def idx_getter(url, rng):
        f = int(url.split(".f")[-1][:3])
        if "/core/" in url:
            return _idx([f"1:0:d=x:TMP:2 m above ground:{f} hour fcst:", f"2:100:d=x:TMP:2 m above ground:{f} hour fcst:ens std dev",
                         "3:200:d=x:DPT:2 m above ground:1 hour fcst:"]).encode()
        if "/qmd/" in url:
            raise OSError("404")
        return _idx([f"1:0:d=x:TMIN:2 m above ground:{f - 6}-{f} hour min fcst:ENS=+1",
                     "2:100:d=x:RH:2 m above ground:3 hour fcst:"]).encode()

    def msg(url, rng):
        if "gep07" in url:
            raise OSError("404")
        return _msg(url, rng)

    class PV:
        valid, value = "202401220600", 271.0

    rows = btlead.date_rows(date(2024, 1, 20), [(date(2024, 1, 21), 2)], idx_getter=idx_getter, msg_getter=msg,
                            nbm_decode=lambda m, pts: ("202401220000", [(270.0, 1.0)]), gefs_decode=lambda m, lat, lon: PV())
    assert [r["field"] for r in rows if r["product"] == "tmin"] == ["gap"]
    assert sum(r["product"] == "core" for r in rows) == 6
