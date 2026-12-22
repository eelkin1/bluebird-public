"""bb.proxy: RTMA minus KRDU pairing, windows, night means and tables, offline."""

from datetime import date, datetime, timedelta, timezone

import pytest

from bb import config, proxy, units

CFG = config.load("climo")
A = datetime(2025, 1, 20, 23, 0, tzinfo=timezone.utc)   # 18:00 EST


def rtma(hours=13, gap_k=1.0, point_k=270.0):
    return [{"valid_utc": (A + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "t_zip27708_k": point_k + gap_k, "t_kville_gps_k": point_k + gap_k + 0.1,
             "t_krdu_k": point_k - 0.2} for i in range(hours)]


def krdu(hours=13, minute=51, t=270.0, skip=()):
    return [{"valid_utc": (A + timedelta(hours=i - 1, minutes=minute)).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "t2m_k": t} for i in range(hours) if i not in skip]


def test_pair_uses_nearest_report_within_tolerance():
    p = proxy.pair(rtma(), krdu())
    assert len(p) == 13 and p[0]["gap_k"] == pytest.approx(1.0)
    assert p[0]["gap_kville_gps_k"] == pytest.approx(1.1) and p[0]["gap_krdu_k"] == pytest.approx(-0.2)
    assert p[0]["night"] == "2025-01-20" and p[-1]["night"] == "2025-01-20"   # 06:00 next morning
    assert proxy.pair(rtma(), krdu(minute=30)) == []                          # 30 min away: no pair
    assert len(proxy.pair(rtma(), krdu(skip={3, 4}))) == 11


def test_windows_wrap_midnight():
    t = lambda h: datetime(2025, 1, 21, h, tzinfo=timezone.utc)  # noqa: E731  (UTC; EST = -5)
    win = CFG["proxy"]["windows"]["learning"]
    assert proxy.in_window(t(2), win, CFG)       # 21:00 EST
    assert proxy.in_window(t(7), win, CFG)       # 02:00 EST
    assert not proxy.in_window(t(8), win, CFG)   # 03:00 EST
    assert not proxy.in_window(t(1), win, CFG)   # 20:00 EST


def test_tables_by_type_and_profile():
    p = proxy.pair(rtma(gap_k=1.0), krdu())
    p2 = [dict(x, night="2025-01-21", gap_k=x["gap_k"] - 1.0) for x in proxy.pair(rtma(gap_k=1.0), krdu())]
    t = proxy.tables(p + p2, {"2025-01-20": "clear_calm", "2025-01-21": "cloudy_damp"})
    assert t["by_type"]["learning"]["clear_calm"]["mean_k"] == pytest.approx(1.0)
    assert t["by_type"]["learning"]["cloudy_damp"]["mean_k"] == pytest.approx(0.0)
    assert t["all"]["night"]["nights"] == 2 and t["all"]["night"]["mean_k"] == pytest.approx(0.5)
    assert t["by_type"]["learning"]["mixed"] == {"nights": 0}
    assert t["profile"]["18:00"]["hours"] == 2 and list(t["profile"])[0] == "18:00"
    md = proxy.render_md(dict(t, hours_paired=26, winters=[2025, 2025]))
    assert "| clear_calm | 1 | +1.8 |" in md and "RTMA vs RTMA" in md
    assert t["rtma_only"]["learning"]["by_type"]["clear_calm"]["mean_k"] == pytest.approx(1.2)


def test_short_nights_dropped():
    p = proxy.pair(rtma(hours=3), krdu(hours=3))
    assert proxy.night_means(p, CFG["proxy"]["windows"]["night"], "gap_k", CFG) == {}
