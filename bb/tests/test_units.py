"""bb.units: SI inside, °F / mph / inches only at render."""

import pytest

from bb import units


def test_to_si_temperature():
    assert units.to_si(32, "degF", "temperature") == pytest.approx(273.15)
    assert units.to_si(-1.0, "C", "temperature") == pytest.approx(272.15)
    assert units.to_si(271.15, "K", "temperature") == pytest.approx(271.15)


def test_to_si_speed_and_length():
    assert units.to_si(10, "kt", "speed") == pytest.approx(5.14444, rel=1e-4)
    assert units.to_si(1, "mph", "speed") == pytest.approx(0.44704)
    assert units.to_si(25.4, "kg m-2", "length") == pytest.approx(0.0254)  # 1 kg/m² water = 1 mm
    assert units.to_si(1, "in", "length") == pytest.approx(0.0254)
    assert units.to_si(1013.25, "hPa", "pressure") == pytest.approx(101325)


def test_missing_stays_missing():
    assert units.to_si(None, "K", "temperature") is None
    assert units.to_si(float("nan"), "K", "temperature") is None
    assert units.render(None, "temperature") == "—"


def test_render_display_units():
    assert units.render(273.15, "temperature") == "32°F"
    assert units.render(units.f_to_k(31), "temperature") == "31°F"
    assert units.render(4.4704, "speed") == "10 mph"
    assert units.render(0.0254, "length") == "1.00 in"
    assert units.render(0.35, "fraction") == "35%"
    assert units.render(255.372, "temperature", 1) == "0.0°F"


def test_render_never_prints_negative_zero():
    assert units.render(units.f_to_k(-0.2), "temperature") == "0°F"


def test_round_trip():
    for f in (-10, 0, 31, 32, 50.5):
        assert units.from_si(units.f_to_k(f), "temperature", "degF") == pytest.approx(f)


def test_render_delta():
    from bb import units
    assert units.render_delta(0.5) == "+0.9 °F" and units.render_delta(-1.0) == "-1.8 °F"
    assert units.render_delta(0.01) == "0.0 °F" and units.render_delta(None) == "—"
    assert units.render_delta(2.0, sign=False) == "3.6 °F"
