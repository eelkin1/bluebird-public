"""The pictures the snow trial's second forecaster gets beside the page: soundings, and the storm tracks of two ensembles.

    t = snowpictures.tracks(day, raw)                    storm centres in the same frozen runs the snow is counted from
    files = snowpictures.draw(rows, raw, evidence, t)     {"BOS-20270106-soundings.png": bytes, "BOS-20270106-storms.png": bytes}

Nothing is drawn between a model's own steps except the straight line that joins one storm centre to the next.
"""

from __future__ import annotations

import io
from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from bb import snowchance, snowfreeze, snowpage, stormtrack, usmap

INK, GREY, PALE, RED, GREEN, BLUE = "#1c2430", "#6b7480", "#d9dee5", "#c62828", "#2e7d32", "#1565c0"
KINDS = {"snow": "#0b57d0", "no": "#9aa3ad"}


@lru_cache(maxsize=16)
def font(size: int):
    return ImageFont.load_default(size)


# ----- the storm tracks -------------------------------------------------------------------------------------------------------
def tracks(day: date, raw: dict, srv: snowfreeze.Server | None = None) -> dict:
    """{family: {"run", "members": {member: [[[UTC, lat, lon, hPa], ...], ...]}}}, from the runs already frozen, so nothing newer can come in."""
    srv, c, area = srv or snowfreeze.Server(), stormtrack.cfg(), tuple(snowfreeze.cfg()["tracks"]["area"])
    out = {}
    for fam in ("gefs", "ecmwf"):
        if not raw.get(fam):
            continue
        run = snowpage.utc(raw[fam]["run"])
        steps = [f for f in range(6, max(raw[fam]["steps"]) + 13, 6) if run + timedelta(hours=f) >= snowfreeze.at_hour(day, 12)]
        got = stormtrack.fields(fam, run, steps, area, c, srv.get, srv.get)
        if len(got["p"]) < int(c["sources"][fam]["least"]):
            continue
        out[fam] = {"run": raw[fam]["run"], "members": {m: [[[f"{run + timedelta(hours=f):%Y-%m-%dT%H}", la, lo, round(p / 100, 1)] for f, la, lo, p in k] for k in T]
                                                        for m, T in stormtrack.tracks(got, c).items()}}
    return out


# ----- a sounding -------------------------------------------------------------------------------------------------------------
P0, P1, SKEW = 105000.0, 30000.0, 34.0            # the panel's bottom and top (Pa); degrees C the lines lean over its height


def sounding(d: ImageDraw.ImageDraw, box: tuple[int, int, int, int], levels: list, title: str) -> None:
    x0, y0, x1, y1 = box
    lo, hi = -32.0, 18.0
    Y = lambda p: y1 - (np.log(P0 / p) / np.log(P0 / P1)) * (y1 - y0)  # noqa: E731
    X = lambda t, p: x0 + (t - lo + SKEW * np.log(P0 / p) / np.log(P0 / P1)) / (hi - lo) * (x1 - x0)  # noqa: E731
    d.rectangle(box, fill="white", outline=GREY)
    d.text((x0, y0 - 24), title, fill=INK, font=font(17))
    ground = levels[0][0]

    def line(pts, colour, width, clip=True):
        for (a, b), (e, f) in zip(pts, pts[1:]):
            if not clip or (x0 <= a <= x1 and x0 <= e <= x1):
                d.line([(a, b), (e, f)], fill=colour, width=width)
    steps = np.geomspace(P0, P1, 60)
    for a, b in zip(steps, steps[1:]):                          # where dendrites grow: -12 to -18 C
        q = [(max(x0, min(x1, X(t, p))), Y(p)) for t, p in ((-18, a), (-12, a), (-12, b), (-18, b))]
        d.polygon(q, fill="#e6f0fb")
    for t in range(-80, 31, 10):
        line([(X(t, p), Y(p)) for p in steps], RED if t == 0 else PALE, 3 if t == 0 else 1)
    for p in range(1000, 299, -100):
        d.line([(x0, Y(p * 100)), (x1, Y(p * 100))], fill=PALE, width=1)
        if p > 300:
            d.text((x0 + 3, Y(p * 100) - 15), f"{p}", fill=GREY, font=font(12))
    if ground < P0:
        d.rectangle((x0, Y(ground), x1, y1), fill="#e9e4dc", outline=GREY)
    for t in (-30, -20, -10, 0, 10):
        d.text((X(t, P0) - 10, y1 + 3), f"{t}", fill=RED if t == 0 else GREY, font=font(13))
    for k, colour, width in ((3, GREEN, 3), (2, BLUE, 2), (1, INK, 3)):
        line([(X(x[k] - 273.15, x[0]), Y(x[0])) for x in levels if x[k] is not None], colour, width)
    last = 1e9
    for x in levels:                                            # wind: an arrow the way it blows, its speed beside it
        y = Y(x[0])
        if x[4] is None or last - y < 34:
            continue
        last, a = y, np.radians(x[4] + 180)
        u, v, cx = np.sin(a) * 13, -np.cos(a) * 13, x1 - 48
        d.line([(cx - u, y - v), (cx + u, y + v)], fill=INK, width=2)
        d.ellipse((cx + u - 3, y + v - 3, cx + u + 3, y + v + 3), fill=INK)
        d.text((x1 - 28, y - 7), f"{x[5] * snowpage.KT:.0f}", fill=INK, font=font(13))


def soundings(code: str, day: date, e: dict, tz) -> bytes | None:
    """The HRRR's and the GFS's own profiles every 6 hours of the day, side by side."""
    a, b = snowfreeze.window(day, str(tz))
    rows = []
    for m, label in (("hrrr", "HRRR"), ("gfs", "GFS")):
        x = e.get(f"{m} {code}")
        if not x:
            continue
        T = [t for t in sorted(x["levels"]) if a <= snowpage.utc(t) <= b and x["levels"][t]]
        T = [t for t in T if (snowpage.utc(t) - snowpage.utc(T[0])).total_seconds() % 21600 == 0][:5]
        if T:
            rows.append((label, x["run"], [(t, x["levels"][t]) for t in T]))
    if not rows:
        return None
    w, h, n = 330, 430, max(len(r[2]) for r in rows)
    im = Image.new("RGB", (30 + n * (w + 20), 70 + len(rows) * (h + 60)), "#f7f8fa")
    d = ImageDraw.Draw(im)
    d.text((20, 10), f"{snowpage.places()[code][1]} (K{code}), {day:%A %d %B}. Black: air. Blue: wet bulb. Green: dew point (C). Red line: 0 C.  Blue band: -12 to -18 C.  Right: wind, knots.", fill=INK, font=font(17))
    for r, (label, run, T) in enumerate(rows):
        for k, (t, L) in enumerate(T):
            x, y = 20 + k * (w + 20), 74 + r * (h + 60)
            sounding(d, (x, y, x + w, y + h), L, f"{label} {snowpage.utc(run):%HZ} run: {snowpage.clock(snowpage.utc(t), tz)}")
    return png(im)


# ----- the storms -------------------------------------------------------------------------------------------------------------
def storms(code: str, day: date, raw: dict, T: dict, tz) -> bytes | None:
    """Every member's storm centres near the airport about that day, one panel an ensemble, blue where that member gives the airport an inch."""
    c, (_, _, lat, lon, *_) = snowfreeze.cfg()["tracks"], snowpage.places()[code]
    a, b = snowfreeze.window(day, str(tz))
    a, b = a - timedelta(hours=c["around_h"]), b + timedelta(hours=c["around_h"])
    w, km = 760, 1700.0
    shown = [f for f in ("gefs", "ecmwf") if T.get(f)]
    if not shown:
        return None
    im = Image.new("RGB", (20 + len(shown) * (w + 20), w + 100), "#f7f8fa")
    d = ImageDraw.Draw(im)
    d.text((20, 10), f"Storm centres near {snowpage.places()[code][1]} (K{code}), {snowpage.clock(a, tz)} to {snowpage.clock(b, tz)}. One line a member; a dot every 6 hours, its hour and pressure (hPa) where the storm is nearest.", fill=INK, font=font(17))
    for k, fam in enumerate(shown):
        x0, y0 = 20 + k * (w + 20), 78
        pane = Image.new("RGB", (w, w), "white")
        p = ImageDraw.Draw(pane)
        at = lambda la, lo: (w / 2 + (lo - lon) * 111.2 * np.cos(np.radians((la + lat) / 2)) * w / 2 / km, w / 2 - (la - lat) * 111.2 * w / 2 / km)  # noqa: E731
        for rings, colour in ((usmap._map()[1], "#eceff3"), ([r for _, r in usmap._map()[0]], "#b8c0ca")):
            for r in rings:
                q = [at(la, lo) for lo, la in r]
                if any(-w < x < 2 * w and -w < y < 2 * w for x, y in q):
                    p.line(q + q[:1], fill=colour, width=1)
        ends, B = snowchance.by_block(fam, raw[fam], day, code)
        inch = {n: float(s) >= snowchance.INCH - 1e-9 for n, s in zip(raw[fam]["members"], B.sum(axis=1)) if np.isfinite(s)}
        near, labels = {"snow": 0, "no": 0}, []
        for name in sorted(T[fam]["members"], key=lambda n: inch.get(n, False)):
            kind, seen = "snow" if inch.get(name) else "no", False
            for track in T[fam]["members"][name]:
                pts = [q for q in track if a <= snowpage.utc(q[0]) <= b]
                if not pts:
                    continue
                far = [float(stormtrack.km(lat, lon, q[1], q[2])) for q in pts]
                if min(far) > c["near_km"]:
                    continue
                seen = True
                xy = [at(q[1], q[2]) for q in pts]
                if len(xy) > 1:
                    p.line(xy, fill=KINDS[kind], width=1)
                for x, y in xy:
                    p.ellipse((x - 3, y - 3, x + 3, y + 3), fill=KINDS[kind])
                j = int(np.argmin(far))
                labels.append((*xy[j], f"{snowpage.clock(snowpage.utc(pts[j][0]), tz)} {pts[j][3]:.0f}", KINDS[kind]))
            near[kind] += seen
        used: list[tuple] = []
        for x, y, text, colour in reversed(labels):             # as many as fit without covering each other
            if 0 < x < w - 110 and 10 < y < w - 10 and all(abs(x - u) > 105 or abs(y - v) > 15 for u, v in used):
                p.text((x + 6, y - 7), text, fill=colour, font=font(12))
                used.append((x, y))
        p.line([(w / 2 - 9, w / 2), (w / 2 + 9, w / 2)], fill=RED, width=3)
        p.line([(w / 2, w / 2 - 9), (w / 2, w / 2 + 9)], fill=RED, width=3)
        p.rectangle((0, 0, w - 1, w - 1), outline=GREY)
        im.paste(pane, (x0, y0))
        yes = sum(inch.values())
        d.text((x0, 40), f"{snowpage.FAMS[fam]} {snowpage.utc(T[fam]['run']):%HZ} run. Blue: gives an inch here ({yes} of {len(inch)}; {near['snow']} with a storm on the map).", fill=INK, font=font(15))
        d.text((x0, 57), f"Grey: doesn't ({len(inch) - yes}; {near['no']} with one). Red cross: the airport.", fill=INK, font=font(15))
    return png(im)


def png(im: Image.Image) -> bytes:
    b = io.BytesIO()
    im.convert("P", palette=Image.ADAPTIVE, colors=64).save(b, "PNG")
    return b.getvalue()


def draw(rows: list[dict], raw: dict, e: dict, T: dict) -> dict[str, bytes]:
    out = {}
    for code, day in dict.fromkeys((q["place"], q["date"]) for q in snowpage.asked(rows)):
        tz, d1 = ZoneInfo(snowpage.places()[code][5]), date.fromisoformat(day)
        for name, b in (("soundings", soundings(code, d1, e, tz)), ("storms", storms(code, d1, raw, T, tz))):
            if b:
                out[f"{code}-{d1:%Y%m%d}-{name}.png"] = b
    return out
