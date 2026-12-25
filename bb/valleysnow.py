"""Where a place's height is over 100 m off the ground of the model's grid square, Open-Meteo deletes the snow of every hour whose
2 m temperature, moved to the place's height, is 0 °C or above. On two winters of storms that read too low near freezing, and
the model's untouched snow too high; deleting only at 1 °C or above scored better than either. So for those places, and for
the families in config/events.yaml snow_families.valley_line, the untouched snow is pulled from the same grid square
(`elevation=nan` switches Open-Meteo's height step off) and the line applied here. Every other place keeps the first pull
exactly as it came.

    hourly, ways = valleysnow.recut("ecmwf", body, q, get)     # q: the query that gave `body`
"""

from __future__ import annotations

import json
from functools import lru_cache
from urllib.parse import urlencode

import numpy as np

from bb import config

URL = "https://ensemble-api.open-meteo.com/v1/ensemble"
LAPSE = 0.0065                  # °C a metre: how Open-Meteo moves a temperature to a place's height
SEA = -999


def cfg() -> dict:
    return config.load("events")["snow_families"]["valley_line"]


@lru_cache(maxsize=4)
def _heights(path: str) -> np.ndarray:
    """Open-Meteo's own ground heights of a model's grid (m; -999 sea), south to north from 90 S, west to east from 180 W."""
    return np.load(config.ROOT / path)["h"]


def ground(fam: str, lat: float, lon: float) -> float:
    """The model's ground height at one of its own grid points. Open-Meteo counts sea as 0 m."""
    h = _heights(cfg()["heights"][fam])
    n = (h.shape[0] - 1) / 180.0
    v = float(h[round((lat + 90) * n), round((lon + 180) * n) % h.shape[1]])
    return 0.0 if v == SEA else v


def gap_m(fam: str, body: dict) -> float | None:
    """How far the model's ground stands above the place, where that is past Open-Meteo's limit; None where its rule isn't used."""
    if fam not in cfg()["heights"] or any(body.get(k) is None for k in ("latitude", "longitude", "elevation")):
        return None
    d = ground(fam, body["latitude"], body["longitude"]) - float(body["elevation"])
    return d if abs(d) > cfg()["rule_m"] else None


def _snow(hourly: dict) -> list[str]:
    return [k for k in hourly if k.startswith("snowfall")]


def untouched(body: dict, q: dict, get) -> dict:
    """The same grid square's snow and temperature with Open-Meteo's height step off. Raises when it isn't the same pull."""
    q2 = q | {"latitude": body["latitude"], "longitude": body["longitude"], "elevation": "nan", "hourly": "snowfall,temperature_2m"}
    raw = json.loads(get(f"{URL}?{urlencode(q2)}").decode())
    if any(abs(raw[k] - body[k]) > 1e-3 for k in ("latitude", "longitude")) or raw["hourly"]["time"] != body["hourly"]["time"] \
            or set(_snow(raw["hourly"])) != set(_snow(body["hourly"])):
        raise ValueError("the second snow pull came back for another grid square or time")
    return raw["hourly"]


def drop_warm(raw: dict, gap: float, line_c: float) -> dict:
    """{snowfall column: hours} with none in the hours at or above `line_c` at the place's own height."""
    out = {}
    for k in _snow(raw):
        t = raw["temperature_2m" + k[len("snowfall"):]]
        out[k] = [0.0 if s is not None and c is not None and c + gap * LAPSE >= line_c else s for s, c in zip(raw[k], t)]
    return out


def recut(fam: str, body: dict, q: dict, get, ways: bool = False, init=None) -> tuple[dict, dict]:
    """(the hourly columns to count from, {way: columns}). The first has the line's snow for a family it is used for, at a
    place Open-Meteo's rule reaches, and is otherwise the pull as it came. `ways` (the scorecard): also that same snow
    untouched ("own"), with the line ("line") and as Open-Meteo gives it ("om"), for any family; empty where the rule isn't used. `init`, the
    run's start: in the lower 48, with the town formula on (bb.snowlive), its snow is the first answer instead and ways is {"town": ...}."""
    hourly = body.get("hourly") or {}
    if init is not None and not ways:
        from bb import snowlive
        town = snowlive.recut(fam, body, q, get, init)
        if town:
            return hourly | town, {"town": {"time": hourly["time"]} | town}
    live = cfg()["enabled"] and fam in cfg()["families"]
    gap = gap_m(fam, body) if live or ways else None
    if gap is None:
        return hourly, {}
    try:
        raw = untouched(body, q, get)
    except (OSError, ValueError, KeyError):
        if live:
            raise                       # no European share this pull: never the other way of counting under the same name
        return hourly, {}
    line = drop_warm(raw, gap, float(cfg()["line_c"]))
    got = {"own": {k: raw[k] for k in _snow(raw)}, "line": line, "om": {k: hourly[k] for k in _snow(hourly)}}
    return (hourly | line if live else hourly), {w: {"time": hourly["time"]} | c for w, c in got.items()}
