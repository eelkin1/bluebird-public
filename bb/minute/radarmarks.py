"""What is worth pointing at on the radar map: found by code in the last hour's scans, with every number about it.

The forecasters explain these on the page (app/longsky/js/88-radarteam.js); they choose and they explain, and no number is theirs.

    marks(scans, place, c, ahead) -> {"at", "moving", "all", "flow", "marks": [...]}

`flow`: how the rain moves over the map, for whatever else is pointed at: `n` = [rows, columns] of points spread evenly over it (the middles of
that many equal boxes), and `v` = east and south in cells an hour for each, row by row.

A mark: {id, kind, x, y (cells of the map from its northwest corner, on the newest scan), rx, ry, turn (its shape: an ellipse, degrees),
vx, vy (cells an hour: where it was on an earlier scan, and where it goes if nothing changes), label (code's own few words), fact (code's
sentence with the numbers), says (more facts, for the forecasters)}. Kinds: storm, heavy, band, line (rain to snow), and on the way to the
place itself: edge, gap, thin, end, peak. What is coming is the scans carried along their own motion, so every such sentence says "if".
"""

from __future__ import annotations

import datetime as dt

import numpy as np

from bb.minute import motion as M
from bb.minute import radar as R
from bb.minute.words import MI_KM, clock, pct, rounded

POINTS = ("north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest")
DBZ = np.array([-99.0, 10, 17, 22, 27, 32, 37, 45, 53], "f4")     # the middle of each step of config `steps`


def toward(e: float, n: float) -> str:
    return POINTS[round((np.degrees(np.arctan2(e, n)) % 360) / 45) % 8]


def strength(a: np.ndarray) -> np.ndarray:
    """0 nothing (or not seen), 1 the lightest step to 8."""
    return np.where(a == 1, 0, a >> 1).astype("i2")


def grow(m: np.ndarray, n: int = 1) -> np.ndarray:
    for _ in range(n):
        p = np.pad(m, 1)
        m = p[1:-1, 1:-1] | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
    return m


def groups(m: np.ndarray) -> list[tuple[np.ndarray, np.ndarray]]:
    """The connected pieces of a mask: (rows, columns) of each."""
    left, out, w = set(np.flatnonzero(m).tolist()), [], m.shape[1]
    while left:
        k = left.pop()
        got, stack = [k], [k]
        while stack:
            k = stack.pop()
            for q in (k - w, k + w, k - 1 if k % w else -1, k + 1 if (k + 1) % w else -1):
                if q in left:
                    left.remove(q)
                    got.append(q)
                    stack.append(q)
        g = np.array(got)
        out.append((g // w, g % w))
    return out


def heavy(a: np.ndarray, c: dict) -> np.ndarray:
    s, snow = strength(a), (a & 1).astype(bool) & (a > 1)
    return (s >= np.where(snow, c["heavy_step"]["snow"], c["heavy_step"]["rain"])) & (a > 1)


class Seen:
    """The scans of one map, with what every search needs: distances, motion, and where a spot's air was."""

    def __init__(self, scans: list[tuple[dt.datetime, np.ndarray]], place: dict, edge: dict, c: dict, motion: dict):
        self.scans, self.c, self.edge = scans, c, edge
        self.at, self.now = scans[-1]
        self.km = (edge["cell"] * R.KM_PER_DEG, edge["cell"] * R.KM_PER_DEG * float(np.cos(np.radians(place["lat"]))))
        self.x0, self.y0 = (place["lon"] - edge["west"]) / edge["cell"], (edge["north"] - place["lat"]) / edge["cell"]
        self.name, self.tz = place["place"].split(",")[0], place["tz"]
        pics = []
        for lag in (0, *c["lags_min"]):
            t, a = self.back(lag)
            got = (self.at - t).total_seconds() / 60
            if not pics or (got > pics[-1][0] and abs(got - lag) <= 5):
                pics.append((got, np.where(a > 1, np.clip(DBZ[strength(a)] - M.FLOOR_DBZ, 0, 45), 0).astype("f4")))
        self.motion = M.estimate(pics, self.km, motion | c["motion"])
        self.H, self.W = self.now.shape

    def back(self, minutes: float) -> tuple[dt.datetime, np.ndarray]:
        return min(self.scans, key=lambda s: abs((self.at - s[0]).total_seconds() / 60 - minutes))

    def speed(self, x: float, y: float) -> tuple[float, float]:
        """km an hour, (south, east), at a cell."""
        p = [[(y - self.H / 2) * self.km[0], (x - self.W / 2) * self.km[1]]]
        s, e = self.motion.at(np.array(p))[0]
        return float(s), float(e)

    def away(self, x: float, y: float) -> tuple[float, str]:
        e, s = (x - self.x0) * self.km[1], (y - self.y0) * self.km[0]
        return float(np.hypot(e, s)), toward(e, -s)

    def where(self, x: float, y: float) -> str:
        km, to = self.away(x, y)
        return f"over {self.name}" if km < 5 else f"{miles(km)} {to} of {self.name}"

    def clock(self, minutes: float, step: int = 5) -> str:
        return clock(rounded(self.at + dt.timedelta(minutes=minutes + step / 2), step, False), self.tz)


def first(s: str) -> str:
    return s[:1].upper() + s[1:]


def miles(km: float) -> str:
    n = max(1, round(km / MI_KM))
    n = 5 * round(n / 5) if n >= 20 else n
    return f"{n} mile{'' if n == 1 else 's'}"


def heading(s: float, e: float) -> str:
    v = np.hypot(s, e) / MI_KM
    return "hardly moving" if v < 5 else f"moving {toward(e, -s)} at about {5 * round(v / 5)} mph"


def shape(j: np.ndarray, i: np.ndarray, km: tuple[float, float]) -> dict:
    """A piece as an ellipse on the map, in cells across (`rx`, `ry`, `turn`), and its true length and width in km."""
    x, y = i + 0.5, j + 0.5
    cx, cy = float(x.mean()), float(y.mean())
    q = np.cov(np.vstack([(x - cx) * km[1], (y - cy) * km[0]])) if len(i) > 2 else np.eye(2)
    val, vec = np.linalg.eigh(q + np.eye(2))
    a, b = 2 * np.sqrt(val[1]), 2 * np.sqrt(val[0])
    return {"x": cx, "y": cy, "rx": a / km[1], "ry": b / km[1], "turn": float(np.degrees(np.arctan2(vec[1, 1], vec[0, 1]))), "long_km": 2 * a, "wide_km": 2 * b}


def amount(a: np.ndarray, c: dict, km: tuple[float, float]) -> float:
    """km2 of heavy rain or snow."""
    return float(heavy(a, c).sum() * km[0] * km[1])


def followed(v: Seen, j: np.ndarray, i: np.ndarray, minutes: float) -> tuple[float, float, dt.datetime]:
    """Heavy area round a piece now, and round where the same air was `minutes` ago."""
    t, old = v.back(minutes)
    h = (v.at - t).total_seconds() / 3600
    s, e = v.speed(float(i.mean()), float(j.mean()))
    pad = v.c["follow_cells"]
    a, b, p, q = j.min() - pad, j.max() + pad + 1, i.min() - pad, i.max() + pad + 1
    dy, dx = round(s * h / v.km[0]), round(e * h / v.km[1])

    def cut(g, oy, ox):
        a1, b1, p1, q1 = a - oy, b - oy, p - ox, q - ox
        if a1 < 0 or p1 < 0 or b1 > v.H or q1 > v.W:
            return None                                                          # it came in over the map's edge: nothing to compare with
        return amount(g[a1:b1, p1:q1], v.c, v.km)
    was = cut(old, dy, dx)
    now = amount(v.now[max(0, a):b, max(0, p):q], v.c, v.km)
    return now, was, t


def trend(now: float, was: float | None, c: dict) -> str | None:
    if was is None:
        return None
    if was < c["new_km2"]:
        return "new"
    r = now / was
    if abs(now - was) < c["grew_km2"]:
        return "steady"
    return "growing" if r >= c["grew"] else "shrinking" if r <= 1 / c["grew"] else "steady"


def square(km2: float) -> int:
    n = km2 / MI_KM ** 2
    return int(max(5, 5 * round(n / 5) if n < 100 else 10 * round(n / 10)))


def meets(v: Seen, m: dict) -> tuple[float, float] | None:
    """(minutes until it is nearest the place, how near its middle passes in km), if it is coming at all."""
    s, e = v.speed(m["x"], m["y"])
    dx, dy = (v.x0 - m["x"]) * v.km[1], (v.y0 - m["y"]) * v.km[0]
    sq = s * s + e * e
    if sq < 100:
        return None
    h = (dx * e + dy * s) / sq
    return (60 * h, float(np.hypot(dx - e * h, dy - s * h))) if h > 0 else None


def base(v: Seen, kind: str, g: dict) -> dict:
    s, e = v.speed(g["x"], g["y"])
    return {"kind": kind, **{k: round(float(g[k]), 1) for k in ("x", "y", "rx", "ry", "turn")}, "vx": round(e / v.km[1], 1), "vy": round(s / v.km[0], 1)}


def cores(v: Seen, strikes: np.ndarray | None) -> list[dict]:
    """The heaviest pieces: where, how big, what they have done in the last 20 minutes, and whether they come here."""
    c, out = v.c, []
    h = heavy(v.now, c)
    if not h.any():
        return []
    lit = strikes if strikes is not None and strikes.shape == v.now.shape else None
    for j, i in groups(grow(h, 2)):
        own = h[j, i]
        j, i = j[own], i[own]
        area = len(j) * v.km[0] * v.km[1]
        top = int(strength(v.now[j, i]).max())
        snow = bool((v.now[j, i] & 1).mean() > 0.5)
        bolts = int(lit[max(0, j.min() - 3):j.max() + 4, max(0, i.min() - 3):i.max() + 4].sum()) if lit is not None else 0
        if area < (c["core_km2"] if top < 8 else c["core_km2"] / 3) and not bolts:
            continue
        g = shape(j, i, v.km)
        now, was, t = followed(v, j, i, c["trend_min"])
        tr = trend(now, was, c)
        km, _ = v.away(g["x"], g["y"])
        near = float(np.hypot((i + 0.5 - v.x0) * v.km[1], (j + 0.5 - v.y0) * v.km[0]).min())
        what = "snow" if snow else "rain"
        band = g["long_km"] >= c["band_km"] and g["long_km"] >= 2.5 * g["wide_km"]
        kind = "storm" if bolts and not snow else "band" if band else "heavy"
        name = "Thunderstorm" if kind == "storm" else f"{'Band of heavy' if band else 'Heavy'} {what}"
        m = base(v, kind, g)
        s, e = v.speed(g["x"], g["y"])
        does = {"growing": "growing", "shrinking": "weakening", "new": "new", None: "", "steady": ""}[tr]
        label = f"{name}, {does}" if does else name
        fact = first(f"{f'over {v.name}' if near < 5 else v.where(g['x'], g['y'])}, {heading(s, e)}.")
        if tr == "new":
            fact += f" There was next to no heavy {what} in it at {clock(t, v.tz)}."
        elif tr in ("growing", "shrinking"):
            fact += f" About {square(now)} square miles of heavy {what} now, {square(was)} at {clock(t, v.tz)}."
        says = [f"strongest step {top} of 8", f"heavy area {square(area)} square miles", {None: "no trend: it came in over the map's edge"}.get(tr, f"last 20 minutes: {tr}")]
        if bolts:
            says.append("ground lightning in it in the last five minutes")
        if band:
            says.append(f"a band about {miles(g['long_km'])} long and {miles(g['wide_km'])} wide")
            if np.hypot(s, e) > 25:
                along = abs(np.cos(np.radians(m["turn"] - np.degrees(np.arctan2(s, e)))))
                if along > 0.9:
                    says.append("it moves along its own length, so the same towns stay under it")
        hit = meets(v, g)
        on = near < 5
        if on:
            says.append(f"it is over {v.name} now")
        elif hit and hit[0] <= c["reach_min"] and hit[1] <= c["reach_km"] + g["wide_km"] / 2:
            m["reach"] = round(hit[0])
            fact += f" If it keeps going, it reaches {v.name} about {v.clock(hit[0])}."
        elif hit and hit[0] <= c["reach_min"]:
            says.append(f"on this course its middle passes {miles(hit[1])} from {v.name}")
        else:
            says.append(f"it isn't coming to {v.name}")
        weight = np.log1p(area / 30) * (1 + 0.5 * (top >= 8)) * (1.6 if bolts else 1) * (1.3 if tr in ("growing", "new") else 1) * (2 if "reach" in m or on else 1) / (1 + km / 120)
        out.append(m | {"label": label, "fact": fact, "says": says, "w": float(weight)})
    return sorted(out, key=lambda m: -m["w"])


def snow_line(v: Seen) -> list[dict]:
    """Where rain meets snow nearest the place, and which way it has gone in the hour."""
    c = v.c

    def nearest(a: np.ndarray) -> tuple[float, float, float] | None:
        wet, snow = a > 1, (a > 1) & ((a & 1) == 1)
        rain = wet & ~snow
        n = wet.sum()
        if n < 200 or min(snow.sum(), rain.sum()) < c["line_share"] * n:
            return None
        k = np.ones(5) / 5

        def soft(m):
            m = np.apply_along_axis(np.convolve, 0, m.astype("f4"), k, "same")
            return np.apply_along_axis(np.convolve, 1, m, k, "same")
        s, w = soft(snow), soft(wet)
        edge = (w > 0.6) & (np.abs(s / np.maximum(w, 1e-3) - 0.5) < 0.2)
        if edge.sum() < 8:
            return None
        y, x = np.nonzero(edge)
        d = np.hypot((x + .5 - v.x0) * v.km[1], (y + .5 - v.y0) * v.km[0])
        n = np.argsort(d)[:8]
        return float(np.median(x[n]) + .5), float(np.median(y[n]) + .5), float(np.median(d[n]))
    got = nearest(v.now)
    if not got or got[2] > c["line_km"]:
        return []
    x, y, km = got
    here = v.now[max(0, int(v.y0) - 3):int(v.y0) + 4, max(0, int(v.x0) - 3):int(v.x0) + 4]
    wet = here[here > 1]
    mine = "" if len(wet) < 5 else "snow" if (wet & 1).mean() > 0.5 else "rain"
    t, old = v.scans[0]
    was, says = nearest(old) if (v.at - t).total_seconds() >= 2400 else None, ["the radar product's own call: it can't see sleet or freezing rain"]
    fact = first(f"{v.where(x, y)}.")
    if was:
        moved = was[2] - km
        if abs(moved) >= 8:
            fact += f" It has come {miles(moved)} closer since {clock(t, v.tz)}." if moved > 0 else f" It has gone {miles(-moved)} farther away since {clock(t, v.tz)}."
        else:
            says.append("it has hardly moved in the last hour")
    if mine:
        says.append(f"{v.name} is on the {mine} side")
    return [{"kind": "line", "x": round(x, 1), "y": round(y, 1), "rx": 5.0, "ry": 5.0, "turn": 0.0, "vx": 0.0, "vy": 0.0, "label": "Rain turns to snow here", "fact": fact, "says": says, "w": 2.2 if km < 60 else 1.2}]


def gap(strip: list[dict], c: dict) -> tuple[int, int] | None:
    """The first likely break between two wet spells in the two-hour strip: its first and last minute. The strip's chance at that minute isn't passed on:
    picked out as the driest spot it is far too sure of itself (reports/radar-marks.md)."""
    p, t = np.array([q["p"] for q in strip]), [q["min"] for q in strip]
    wet = np.flatnonzero(p >= c["wet_p"])
    k = int(wet[0]) if len(wet) else len(p)
    while k < len(p):
        if p[k] > c["dry_p"]:
            k += 1
            continue
        e = k
        while e + 1 < len(p) and p[e + 1] <= c["dry_p"]:
            e += 1
        low = float(p[k:e + 1].min())
        if t[e] - t[k] >= c["least_min"] and t[k] >= 4 and (p[e + 1:] >= max(c["dry_p"], low + c["back_p"])).any():
            return int(t[k]), int(t[e])
        k = e + 1
    return None


def thinning(v: Seen, c: dict) -> dict | None:
    """Rain on its way to the place that has opened up in the last 20 minutes: air that was wet then and is dry now."""
    s, e = v.speed(v.x0, v.y0)
    if np.hypot(s, e) < 15:
        return None
    t, old = v.back(v.c["trend_min"])
    h = (v.at - t).total_seconds() / 3600
    steps = np.arange(c["from_min"], c["to_min"] + 1, 4) / 60
    n = max(1, round(c["wide_km"] / v.km[0]))
    was, now = [], []
    for k in steps:
        y, x = v.y0 - s * k / v.km[0], v.x0 - e * k / v.km[1]
        for g, o, dy, dx in ((now, v.now, 0, 0), (was, old, s * h / v.km[0], e * h / v.km[1])):
            a, b = int(y - dy), int(x - dx)
            if a - n < 0 or b - n < 0 or a + n >= v.H or b + n >= v.W:
                g.append(np.nan)
            else:
                g.append(float((o[a - n:a + n + 1, b - n:b + n + 1] > 1).mean()))
    was, now = np.array(was), np.array(now)
    open_ = (was >= c["was_wet"]) & (now <= c["now_wet"])
    best, k = (0, 0), 0
    while k < len(open_):
        e2 = k
        while e2 < len(open_) and open_[e2]:
            e2 += 1
        if e2 - k > best[1] - best[0]:
            best = (k, e2)
        k = max(e2, k + 1)
    if best[1] - best[0] < 2:
        return None
    return {"min": float(steps[best[0]:best[1]].mean() * 60), "len": 4 * (best[1] - best[0]), "t": t}


def ahead(v: Seen, d: dict) -> list[dict]:
    """What the last scans, carried on, bring to the place itself. `d`: the alerts' own look (service.py): strip, start, stop, p_start, p_stop, kind."""
    c, out = v.c["ahead"], []
    s, e = v.speed(v.x0, v.y0)
    kind, strip = d.get("kind") or "rain", d.get("minutes") or []
    if np.hypot(s, e) < 10 or not strip:
        return []
    late = (v.at - d["at"]).total_seconds() / 60
    if abs(late) > 4:
        return []

    def spot(minutes: float) -> tuple[float, float]:
        return v.x0 - e * minutes / 60 / v.km[1], v.y0 - s * minutes / 60 / v.km[0]

    def mark(what: str, minutes: float, label: str, fact: str, says: list[str], w: float, r: float = 5.0) -> None:
        x, y = spot(minutes)
        if 3 < x < v.W - 3 and 3 < y < v.H - 3:
            out.append(base(v, what, {"x": x, "y": y, "rx": r, "ry": r, "turn": 0.0}) | {"vx": round(e / v.km[1], 1), "vy": round(s / v.km[0], 1), "reach": round(minutes), "label": label, "fact": fact, "says": says, "w": w})
    p = d.get("p_start") or {}
    if d.get("start") and p.get(60, 0) >= c["least_p"]:
        lo, mid, hi = d["start"]
        mark("edge", mid, f"{kind.capitalize()} on its way", f"{pct(p[60])} chance of {kind} in {v.name} within the hour, most likely starting about {v.clock(mid)}.", [f"range {v.clock(lo)} to {v.clock(hi)}"], 2.6)
    p = d.get("p_stop") or {}
    if d.get("stop") and p.get(60, 0) >= c["least_p"]:
        lo, mid, hi = d["stop"]
        mark("end", mid, f"The {kind} ends here", f"{pct(p[60])} chance the {kind} in {v.name} stops within the hour, most likely about {v.clock(mid)}.", [f"range {v.clock(lo)} to {v.clock(hi)}"], 2.6)
    got = gap(strip, c["gap"])
    if got:
        a, b = got
        mid = (a + b) / 2
        mark("gap", mid, "A gap", f"A break in the {kind} may reach {v.name} about {v.clock(mid)}, give or take 20 minutes, with more behind it." + (" Only about half of breaks this far off make it." if mid > c["gap"]["far_min"] else ""),
             ["it may turn out shorter than it looks", "most breaks this near do come" if mid <= c["gap"]["far_min"] else "far off: about half never come"], 3.0,
             max(4.0, min(20.0, np.hypot(s, e) * (b - a) / 60 / 2 / v.km[1])))
    elif not any(m["kind"] == "end" for m in out):
        th = thinning(v, c["thin"])
        if th:
            mark("thin", th["min"], "A gap may be opening", f"It was {kind} at {clock(th['t'], v.tz)} and has opened up since. If it holds, it reaches {v.name} about {v.clock(th['min'])}.", [], 2.4, max(4.0, np.hypot(s, e) * th["len"] / 60 / 2 / v.km[1]))
    mm = np.array([q["mm_h"] * (q["p"] >= 0.5) for q in strip])
    k = int(mm.argmax()) if len(mm) else 0
    if len(mm) and mm[k] >= c["heavy_mm_h"]["snow" if kind == "snow" else "rain"] and strip[k]["min"] >= 10 and mm[k] >= 1.5 * mm[:3].max():
        mark("peak", strip[k]["min"], "Heaviest part for you", f"The heaviest {kind} on this course reaches {v.name} about {v.clock(strip[k]['min'])}.", [], 2.0)
    return out


def quarters(v: Seen, look: dict | None, ahead: tuple[int, ...] = (15, 30, 45, 60)) -> list[dict]:
    """Code's own call for the place, every quarter hour from the scan on: {at, code} in the map's own steps (0: nothing falls). The strip's
    minute nearest each time; the strip counts from its own scan."""
    if not look or not look.get("minutes"):
        return []
    late = (v.at - look["at"]).total_seconds() / 60
    out = []
    for m in ahead:
        q = min(look["minutes"], key=lambda q: abs(q["min"] - m - late))
        snow, hard = look.get("kind") == "snow", q["mm_h"]
        step = 0 if q["p"] < 0.5 else ((2, 4, 5) if snow else (3, 5, 7))[int(np.digitize(hard, (1.0, 2.5) if snow else (2.5, 7.6)))]
        out.append({"at": f"{v.at + dt.timedelta(minutes=m):%Y-%m-%dT%H:%M:%SZ}", "code": 2 * step + snow if step else 0})
    return out


def flow(v: Seen, n: tuple[int, int] = (5, 7)) -> dict:
    out = []
    for j in range(n[0]):
        for i in range(n[1]):
            s, e = v.speed((i + 0.5) * v.W / n[1], (j + 0.5) * v.H / n[0])
            out += [round(e / v.km[1], 1), round(s / v.km[0], 1)]
    return {"n": list(n), "v": out}


def marks(scans: list[tuple[dt.datetime, np.ndarray]], place: dict, edge: dict, c: dict, motion: dict, look: dict | None = None, strikes: np.ndarray | None = None) -> dict | None:
    """`scans`: (time, coded map) oldest first. None when there is too little to compare."""
    m = c["marks"]
    if len(scans) < 2 or (scans[-1][0] - scans[0][0]).total_seconds() < 600:
        return None
    v = Seen(scans, place, edge, m, motion)
    if not v.motion.known and not (v.now > 1).any():
        return {"at": f"{v.at:%Y-%m-%dT%H:%M:%SZ}", "moving": "", "all": [], "marks": []}
    found = [*(ahead(v, look) if look and v.motion.known else []), *cores(v, strikes), *snow_line(v)]
    out: list[dict] = []
    for q in sorted(found, key=lambda q: -q["w"]):
        if all(np.hypot((q["x"] - o["x"]) * v.km[1], (q["y"] - o["y"]) * v.km[0]) > m["apart_km"] for o in out):
            out.append(q)
        if len(out) >= m["most"]:
            break
    for n, q in enumerate(out, 1):
        q["id"] = f"m{n}"
        q.pop("w")
    t, old = v.back(30)
    a, b, was = (v.now > 1).mean(), heavy(v.now, m), heavy(old, m)
    wide = [f"{round(100 * a)}% of the map has something falling, {round(100 * (old > 1).mean())}% at {clock(t, v.tz)}",
            f"heavy: {square(b.sum() * v.km[0] * v.km[1]) if b.any() else 0} square miles on the map, {square(was.sum() * v.km[0] * v.km[1]) if was.any() else 0} at {clock(t, v.tz)}"]
    s, e = v.speed(v.x0, v.y0) if v.motion.known else (0.0, 0.0)
    return {"at": f"{v.at:%Y-%m-%dT%H:%M:%SZ}", "moving": heading(s, e) if v.motion.known else "", "all": wide, "heavy": dict(m["heavy_step"]), "next": quarters(v, look), **({"flow": flow(v)} if v.motion.known else {}), "marks": out}
