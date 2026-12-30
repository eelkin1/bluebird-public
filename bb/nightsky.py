"""How bright the night sky is over a place, from the towns around it: `glow`, in units of a natural dark sky.

Walker's rule: a town's glow grows with its people and falls with distance to the power 2.5. It is an estimate, half a magnitude
out as a rule, and only decides how many faint meteors a place would lose. The minute-alert server gets the number with the place.

    python -m bb.nightsky 42.36 -71.06
"""

from __future__ import annotations

import sys

import numpy as np

from bb import config, radarmap


def glow(lat: float, lon: float) -> float:
    c, t = config.load("minute")["lookup"]["glow"], radarmap.world()["towns"]
    km = 111.2 * np.hypot(t[:, 0] - lat, (t[:, 1] - lon) * np.cos(np.radians(lat)))
    near = km <= c["reach_km"]
    return round(float((c["per_person"] * t[near, 2] * np.maximum(km[near], c["least_km"]) ** -2.5).sum()), 1)


if __name__ == "__main__":
    from bb.minute.lookup import faintest
    g = glow(float(sys.argv[1]), float(sys.argv[2]))
    print({"glow": g, "faintest_star": round(faintest(g), 1)})
