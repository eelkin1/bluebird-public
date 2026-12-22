"""Units: SI inside bb, °F / mph / inches only at render (Product Document section 10)."""

from __future__ import annotations

import math
from functools import lru_cache

import pint

ureg = pint.UnitRegistry()
Q_ = ureg.Quantity

# What each kind of quantity is stored as inside bb.
SI = {
    "temperature": "kelvin",
    "speed": "meter / second",
    "length": "meter",          # precipitation, snow and ice depth, visibility, heights
    "pressure": "pascal",
    "duration": "second",
    "fraction": "dimensionless",  # cloud cover, probability, relative humidity (0-1)
    "height": "meter",            # heights above ground in a profile (level 3.4, bb sounding)
}

# What `render` shows for each kind: unit, decimals.
DISPLAY = {
    "temperature": ("degF", 0),
    "speed": ("mph", 0),
    "length": ("inch", 2),
    "pressure": ("hPa", 0),
    "duration": ("minute", 0),
    "fraction": ("percent", 0),
    "height": ("foot", -2),       # rounded to the nearest 100 ft
}

SYMBOL = {"degF": "°F", "mph": " mph", "inch": " in", "hPa": " hPa", "minute": " min", "percent": "%", "foot": " ft"}

# Spellings sources use, mapped to pint names.
ALIASES = {
    "K": "kelvin", "C": "degC", "°C": "degC", "degC": "degC", "F": "degF", "°F": "degF",
    "degF": "degF", "m/s": "meter / second", "m s-1": "meter / second", "m s**-1": "meter / second",
    "kt": "knot", "kts": "knot", "knots": "knot", "mph": "mph", "km/h": "kilometer / hour",
    "kg m-2": "kg_m2", "kg m**-2": "kg_m2", "mm": "millimeter", "in": "inch", "inch": "inch",
    "m": "meter", "cm": "centimeter", "Pa": "pascal", "hPa": "hectopascal", "mb": "hectopascal",
    "s": "second", "%": "percent", "": "dimensionless", "inHg": "inch_Hg", "ft": "foot",
}


@lru_cache(maxsize=None)
def _unit(name: str):
    name = ALIASES.get(name, name)
    if name == "kg_m2":
        # 1 kg of liquid water per m² is 1 mm of depth (density 1000 kg/m³).
        return ureg.millimeter
    if name == "dimensionless":
        return ureg.dimensionless
    return ureg(name).units


def to_si(value: float | None, unit: str, kind: str) -> float | None:
    """Convert one value from a source's unit into bb's SI unit for `kind`. None stays None."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    q = Q_(value, _unit(unit))
    return float(q.to(SI[kind]).magnitude)


def from_si(value: float, kind: str, unit: str) -> float:
    """SI value -> any unit. For render and tests only; math stays SI."""
    return float(Q_(value, SI[kind]).to(_unit(unit)).magnitude)


def render(value: float | None, kind: str, decimals: int | None = None) -> str:
    """The only place display units appear: 271.15 K -> '28°F'. None -> '—'."""
    if value is None:
        return "—"
    unit, default = DISPLAY[kind]
    d = default if decimals is None else decimals
    shown = from_si(value, kind, unit)
    text = f"{round(shown, d):.0f}" if d < 0 else f"{shown:.{d}f}"
    if text in ("-0", "-0.0", "-0.00"):
        text = text[1:]
    return text + SYMBOL[unit]


def render_delta(value_k: float | None, decimals: int = 1, sign: bool = True) -> str:
    """A temperature difference (K) in °F: 1 K = 1.8 °F, no offset. 0.5 -> '+0.9 °F'."""
    if value_k is None:
        return "—"
    v = value_k * 1.8
    text = f"{v:+.{decimals}f}" if sign else f"{v:.{decimals}f}"
    if text.lstrip("+-") == f"{0:.{decimals}f}":
        text = text.lstrip("+-")
    return text + " °F"


def f_to_k(value_f: float) -> float:
    """°F thresholds from config (31°F, 32°F) into kelvin for comparisons."""
    return to_si(value_f, "degF", "temperature")
