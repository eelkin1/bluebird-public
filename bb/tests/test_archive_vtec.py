"""Level 1.6 seg 3: past-night guidance coverage and the Durham VTEC archive. Offline."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from bb import archive, config, vtec

FIX = Path(__file__).parent / "fixtures"
UTC = timezone.utc


def test_vtec_parse_recorded_durham_zone():
    raw = (FIX / "vtec" / "ncz025_20260120_20260205.json").read_bytes()
    ev = vtec.events("NCZ025", date(2026, 1, 20), date(2026, 2, 5), getter=lambda u, r: raw)
    assert ev and all(e["ugc"] == "NCZ025" and e["wfo"] == "RAH" for e in ev)
    ws = [e for e in ev if (e["phenomena"], e["significance"]) == ("WS", "W")]
    assert len(ws) == 2 and ws[0]["issue_utc"] == datetime(2026, 1, 25, 0, 0, tzinfo=UTC)
    assert all(e in vtec.kville_relevant(ev) for e in ws)


def test_vtec_url_carries_zone_and_dates():
    seen = []
    vtec.events("NCC063", date(2025, 1, 1), date(2025, 2, 1),
                getter=lambda u, r: seen.append(u) or b'{"events": []}')
    assert "ugc=NCC063" in seen[0] and "sdate=2025-01-01" in seen[0] and "edate=2025-02-11" in seen[0]     # asked further: IEM cuts at the start


def test_a_warning_issued_by_the_end_but_starting_later_is_kept():
    raw = (FIX / "vtec" / "ncz025_20260120_20260205.json").read_bytes()
    ev = vtec.events("NCZ025", date(2026, 1, 20), date(2026, 1, 24), getter=lambda u, r: raw)
    assert [(e["phenomena"], e["significance"]) for e in ev] == [("WS", "A"), ("WS", "W")]
    assert ev[1]["issue_utc"] == datetime(2026, 1, 25, tzinfo=UTC)


def test_issuance_and_night_window_in_utc_across_dst():
    assert archive.issuance_utc(date(2026, 1, 15), "16:22", "America/New_York") == \
        datetime(2026, 1, 15, 21, 22, tzinfo=UTC)
    a, b = archive.night_window_utc(date(2027, 3, 13), "America/New_York", 18, 8)
    assert a == datetime(2027, 3, 13, 23, tzinfo=UTC) and b == datetime(2027, 3, 14, 12, tzinfo=UTC)


def test_pick_cycle_respects_latency_and_range():
    iss = datetime(2026, 1, 15, 21, 22, tzinfo=UTC)
    end = datetime(2026, 1, 16, 13, tzinfo=UTC)
    assert archive.pick_cycle(iss, 6, 7.5, end) == datetime(2026, 1, 15, 12, tzinfo=UTC)
    late = datetime(2026, 1, 16, 2, 34, tzinfo=UTC)  # 21:34 ET
    assert archive.pick_cycle(late, 6, {"default": 7.6, "18": 8.7}, end) == datetime(2026, 1, 15, 12, tzinfo=UTC)
    assert archive.pick_cycle(late, 6, 7.6, end) == datetime(2026, 1, 15, 18, tzinfo=UTC)
    # HRRR at 20Z only runs 18 h (to 14Z): enough. At 21Z+1h latency the newest is 20Z.
    assert archive.pick_cycle(iss, 1, 1.0, end, archive.hrrr_max_fhour) == datetime(2026, 1, 15, 20, tzinfo=UTC)
    # Need until 18Z next day: hourly 18 h runs fall short, so the synoptic 18Z (48 h) run wins.
    far = datetime(2026, 1, 16, 18, tzinfo=UTC)
    assert archive.pick_cycle(iss, 1, 1.0, far, archive.hrrr_max_fhour) == datetime(2026, 1, 15, 18, tzinfo=UTC)


def test_plan_and_check_with_fake_bucket():
    rows = archive.plan([date(2026, 1, 15)])
    assert {(r["issuance"], r["product"]) for r in rows} == {
        (i, p) for i in ("16:22", "21:34") for p in ("nbm_qmd", "nbm_core", "hrrr")}
    qmd_1622 = next(r for r in rows if r["issuance"] == "16:22" and r["product"] == "nbm_qmd")
    assert qmd_1622["cycle"] == "20260115T12Z" and qmd_1622["fhours"] == [11, 25]
    missing = qmd_1622["urls"][-1] + ".idx"

    def getter(url, rng):
        if url == missing:
            raise OSError("404")
        return b"1:0:"

    res = archive.check(rows, workers=2, getter=getter)
    bad = [(r["issuance"], r["product"]) for r in res if not r["available"]]
    # The 18Z percentiles land about 8.7 h late (S6), after 21:34 ET (02:34Z), so the 21:34
    # issuance also uses the 12Z cycle and shares its files.
    assert bad == [("16:22", "nbm_qmd"), ("21:34", "nbm_qmd")]


def test_qmd_contents_old_vs_v5():
    old = "1:0:d=2026011512:TMP:2 m above ground:12-30 hour min fcst:5% level\n2:10:d=x:APCP:surface:a:\n"
    new = "1:0:d=2026112812:TMP:2 m above ground:12 hour fcst:5% level\n2:10:d=x:APCP:surface:a:\n"

    def getter_for(text_by_f):
        def g(url, rng):
            f = int(url.split(".f")[1][:3])
            return text_by_f.get(f, "1:0:d=x:APCP:surface:a:\n").encode()
        return g

    o = archive.qmd_contents("20260115T12Z", getter_for({30: old}))
    assert o["hourly_levels"] == 0 and o["min_windows"] == {"12-30 hour min fcst": 1}
    n = archive.qmd_contents("20261128T12Z", getter_for({12: new, 30: old}))
    assert n["hourly_levels"] == 1


def test_nights_from_label_table():
    path = str(config.ROOT / config.load("models")["spikes"]["archive"]["nights_csv"])
    n = archive.nights_from_csv(path, {"2024-25": ("2025-01-01", "2025-01-31"),
                                       "2025-26": ("2026-01-01", "2026-02-28")})
    assert len(n) == 58 and n[0] == date(2025, 1, 12)
