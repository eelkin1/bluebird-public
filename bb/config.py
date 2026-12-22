"""Read config/*.yaml. Values, not constants, for places, models and limits."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"


def load(name: str) -> dict:
    frame = os.environ.get("BB_BT_FRAME") if name == "backtest" else None
    return _load(name, frame)


load.cache_clear = lambda: _load.cache_clear()  # type: ignore[attr-defined]


@lru_cache(maxsize=None)
def _load(name: str, frame: str | None) -> dict:
    with open(CONFIG / f"{name}.yaml", encoding="utf-8") as f:
        out = yaml.safe_load(f) or {}
    if frame == "holdout":
        out = _holdout(out)
    return out


def _holdout(cfg: dict) -> dict:
    """The backtest config for the shoulder-season holdout frame (config/backtest_holdout.yaml)."""
    with open(CONFIG / "backtest_holdout.yaml", encoding="utf-8") as f:
        h = yaml.safe_load(f)
    cfg = dict(cfg, nights=dict(cfg["nights"], **h["nights"]))
    r = h["redirect"]
    for key in r["keys"]:
        *parents, leaf = key.split(".")
        d = cfg
        for k in parents:
            d[k] = dict(d[k])
            d = d[k]
        d[leaf] = d[leaf].replace(r["from"], r["to"], 1)
    return cfg


def place(key: str) -> dict:
    """A config/places.yaml entry, else any place (LAT,LON or the case's own; bb/anyplace.py)."""
    places = load("places")["places"]
    if key in places:
        return places[key]
    from bb import anyplace
    try:
        return anyplace.get(key)
    except anyplace.PlaceError as e:
        raise KeyError(str(e)) from None
