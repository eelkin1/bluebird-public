"""bb.nighttype: the six kinds of night (Product Document section 13), on built nights."""

from datetime import date, datetime, timedelta, timezone

import pytest

from bb import climo, nighttype, units

from .test_climo import merged_2023

START = datetime(2025, 1, 20, 23, 0, tzinfo=timezone.utc)  # 18:00 EST


def night(**over):
    """13 hourly reports, 18:00-06:00 local. `over` maps a field to a value or a function of
    the hour index (0 = 18:00)."""
    base = {"t2m_k": lambda i: units.f_to_k(40 - i), "td2m_k": units.f_to_k(20), "wind_ms": 1.0,
            "wind_dir_deg": 200.0, "sky_cover": 0.0, "sky_base_m": None, "wxcodes": "",
            "altimeter_pa": 102000.0}
    base.update(over)
    rows = []
    for i in range(13):
        r = {"valid_utc": (START + timedelta(hours=i, minutes=51)).strftime("%Y-%m-%dT%H:%M:%SZ")}
        for k, v in base.items():
            r[k] = v(i) if callable(v) else v
        rows.append(r)
    return rows


def kind(rows):
    return nighttype.classify(rows, START)[0]


def test_clear_calm():
    assert kind(night()) == "clear_calm"


def test_high_thin_cloud_still_clear():
    assert kind(night(sky_cover=0.4375, sky_base_m=7600.0)) == "clear_calm"


def test_clouds_arriving():
    rows = night(sky_cover=lambda i: 0.0 if i < 6 else 1.0, sky_base_m=lambda i: None if i < 6 else 1500.0)
    assert kind(rows) == "clouds_arriving"


def test_cloudy_damp_wedge():
    rows = night(sky_cover=1.0, sky_base_m=300.0, t2m_k=lambda i: units.f_to_k(36 - 0.1 * i),
                 td2m_k=units.f_to_k(35), wxcodes="-DZ BR")
    assert kind(rows) == "cloudy_damp"


def test_precip_into_dry_air():
    rows = night(sky_cover=1.0, sky_base_m=2000.0, td2m_k=units.f_to_k(18),
                 wxcodes=lambda i: "" if i < 4 else "-SN",
                 t2m_k=lambda i: units.f_to_k(38 if i < 4 else 31))
    k, f = nighttype.classify(rows, START)
    assert k == "precip_into_dry_air" and f["precip_onset_h"] == pytest.approx(4.85)


def test_precip_from_start_is_not_dry_air():
    rows = night(sky_cover=1.0, sky_base_m=400.0, wxcodes="SN", td2m_k=units.f_to_k(30),
                 t2m_k=lambda i: units.f_to_k(31.5 - 0.1 * i))
    assert kind(rows) == "cloudy_damp"


def test_cold_front():
    rows = night(wind_ms=lambda i: 2.0 if i < 5 else 6.0,
                 wind_dir_deg=lambda i: 220.0 if i < 5 else 320.0,
                 td2m_k=lambda i: units.f_to_k(40 if i < 5 else 25),
                 altimeter_pa=lambda i: 101200.0 if i < 5 else 101600.0,
                 sky_cover=0.4375, sky_base_m=1200.0)
    assert kind(rows) == "cold_front"


def test_post_frontal_windy():
    rows = night(wind_ms=lambda i: 6.0 if i < 5 else 1.5, wind_dir_deg=330.0, sky_cover=0.1875,
                 sky_base_m=1500.0)
    assert kind(rows) == "post_frontal_decoupling"


def test_partly_cloudy_is_mixed():
    assert kind(night(sky_cover=0.6, sky_base_m=1500.0, wind_ms=2.0)) == "mixed"


def test_types_listed_and_config_order_known():
    from bb import config
    order = config.load("climo")["night_types"]["order"]
    assert set(order) | {"mixed"} == set(nighttype.TYPES)


def test_real_night_classifies():
    n = climo.nights(climo.parse_history(merged_2023()))[date(2023, 3, 11)]
    k, f = nighttype.classify(n["rows"], n["start_utc"])
    assert k in nighttype.TYPES and f["temp_range_k"] > 0
