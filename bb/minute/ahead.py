"""The radar map ahead of now: every quarter hour for the next hours, as a small trained network draws it.

What goes in: the last hour of the map's own scans, carried along with the measured motion to where that air will be; the HRRR's own radar
(NOAA's hourly storm model) for the same quarter hour, from its two newest runs; the hour, the season and the place. What comes out, for each cell
of the map: how likely each strength is. It learned from past storms how rain grows, fades and forms (reports/radar-ahead.md says how, and how it did
on storms it had never seen). Its weights are `ahead.npz` beside this file; the sums here are plain numpy, so the server needs nothing new.
Every picture stands at one of the HRRR's own 15-minute steps: nothing is drawn between two of them.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np

from bb.minute import layers as Y
from bb.minute import radarmarks as K
from bb.minute import radarpic as Q

UTC = dt.timezone.utc
WEIGHTS = Path(__file__).with_name("ahead.npz")
AGES = (0, 10, 20, 30, 60)          # minutes: the scans it is shown
LEG = 5                             # minutes in one step along the motion
SCALE = 28.0                        # the inputs are kept in 1/28ths, as they were when it learned


# the network -----------------------------------------------------------------------------------------------------------
def conv(x: np.ndarray, w: np.ndarray, b: np.ndarray, rows: int = 16) -> np.ndarray:
    """A 3 x 3 (or 1 x 1) convolution over (channels, rows, columns), a few rows at a time so that it stays small in memory."""
    n, m, k, _ = w.shape
    if k == 1:
        return np.tensordot(w[:, :, 0, 0], x, (1, 0)) + b[:, None, None]
    c, h, v = x.shape
    p = np.pad(x, ((0, 0), (1, 1), (1, 1)))
    out, flat = np.empty((n, h, v), "f4"), w.reshape(n, m * 9)
    for r in range(0, h, rows):
        e = min(h, r + rows)
        cols = np.lib.stride_tricks.sliding_window_view(p[:, r:e + 2], (3, 3), axis=(1, 2))      # c, rows, columns, 3, 3
        out[:, r:e] = (flat @ cols.transpose(0, 3, 4, 1, 2).reshape(m * 9, -1)).reshape(n, e - r, v)
    return out + b[:, None, None]


def pool(x: np.ndarray) -> np.ndarray:
    return (x[:, ::2, ::2] + x[:, 1::2, ::2] + x[:, ::2, 1::2] + x[:, 1::2, 1::2]) / 4


def double(x: np.ndarray) -> np.ndarray:
    return x.repeat(2, 1).repeat(2, 2)


def net(x: np.ndarray, w: dict[str, np.ndarray]) -> np.ndarray:
    """(channels, h, w) -> how likely each of the 8 strengths or stronger is, (8, 2h, 2w)."""
    def block(name: str, t: np.ndarray) -> np.ndarray:
        for i in (0, 2):
            t = np.maximum(conv(t, w[f"{name}.{i}.weight"], w[f"{name}.{i}.bias"]), 0)
        return t
    h, v = x.shape[1:]
    a = block("e1", np.pad(x, ((0, 0), (0, -h % 8), (0, -v % 8))))
    b = block("e2", pool(a))
    c = block("e3", pool(b))
    y = block("d3", np.concatenate([double(block("e4", pool(c))), c]))
    y = block("d2", np.concatenate([double(y), b]))
    y = block("d1", np.concatenate([double(y), a]))
    y = conv(y, w["out.weight"], w["out.bias"])[:, :h, :v]
    y = y.reshape(-1, 2, 2, h, v).transpose(0, 3, 1, 4, 2).reshape(-1, 2 * h, 2 * v)
    return 1 / (1 + np.exp(-np.clip(y, -30, 30)))


def weights(path: Path = WEIGHTS) -> dict[str, np.ndarray]:
    """Kept as whole numbers from -127 to 127 with a scale (`<name>:by`) for each output, to fit in one update of the server."""
    with np.load(path) as z:
        return {k: z[k].astype("f4") * (z[k + ":by"] if k + ":by" in z.files else 1) for k in z.files if not k.endswith(":by")}


# what it is shown ------------------------------------------------------------------------------------------------------
def level(code: np.ndarray) -> np.ndarray:
    return np.where(code > 1, code >> 1, 0).astype("f4")


def sample(f: np.ndarray, y: np.ndarray, x: np.ndarray) -> np.ndarray:
    """The field between its cells at (y, x); nothing beyond its edge."""
    h, w = f.shape
    y0, x0 = np.floor(y).astype("i4"), np.floor(x).astype("i4")
    fy, fx = (y - y0).astype("f4"), (x - x0).astype("f4")
    out = np.zeros(y.shape, "f4")
    for dy, wy in ((0, 1 - fy), (1, fy)):
        for dx, wx in ((0, 1 - fx), (1, fx)):
            yy, xx = y0 + dy, x0 + dx
            out += np.where((yy >= 0) & (yy < h) & (xx >= 0) & (xx < w), f[np.clip(yy, 0, h - 1), np.clip(xx, 0, w - 1)], 0) * wy * wx
    return out


def half(a: np.ndarray) -> np.ndarray:
    h, w = a.shape[0] // 2, a.shape[1] // 2
    return a[:2 * h, :2 * w].reshape(h, 2, w, 2).mean((1, 3))


class Air:
    """Where the air over each cell was, so many minutes before, by the motion measured on the last scans."""

    def __init__(self, v: K.Seen):
        h, w = v.H, v.W
        g = np.stack(np.meshgrid((np.arange(0, h, 8) - h / 2) * v.km[0], (np.arange(0, w, 8) - w / 2) * v.km[1], indexing="ij"), -1)
        s = v.motion.at(g.reshape(-1, 2)).reshape(*g.shape)
        j, i = np.mgrid[0:h, 0:w].astype("f4")
        self.flow = [sample(s[..., k], np.minimum(j / 8, g.shape[0] - 1.001), np.minimum(i / 8, g.shape[1] - 1.001)) / v.km[k] * LEG / 60 for k in (0, 1)]
        self.legs = [(j, i)]

    def back(self, minutes: int) -> tuple[np.ndarray, np.ndarray]:
        h, w = self.flow[0].shape
        while len(self.legs) <= minutes // LEG:
            y, x = self.legs[-1]
            a, b = np.clip(y, 0, h - 1.001), np.clip(x, 0, w - 1.001)
            self.legs.append((y - sample(self.flow[0], a, b), x - sample(self.flow[1], a, b)))
        return self.legs[minutes // LEG]


def inputs(old: list[np.ndarray], now0: list[np.ndarray], then: list[np.ndarray], air: Air, ahead: int, when: dt.datetime, lat: float, lon: float) -> np.ndarray:
    """`old`: the scans at AGES, in the map's codes. `now0`, `then`: the HRRR's two runs, in strengths, for now and for the time itself."""
    now = level(old[0])
    y, x = air.back(ahead)
    rows = [sample(now, y, x), sample((now >= 5).astype("f4"), y, x), sample(level(old[2]), *air.back(ahead + 20)), sample(level(old[4]), *air.back(ahead + 60)),
            ((y >= 0) & (y <= now.shape[0] - 1) & (x >= 0) & (x <= now.shape[1] - 1)).astype("f4"),
            then[0], then[1], (np.maximum(*then) >= 5).astype("f4"), sample((now0[0] + now0[1]) / 2, y, x), now]
    pic = np.stack([half(r) for r in rows])
    pic = np.rint(np.clip(pic * SCALE, 0, 255)) / SCALE
    sun, year = ((when.hour + when.minute / 60 + lon / 15) / 24 * 2 * np.pi, when.timetuple().tm_yday / 365.25 * 2 * np.pi)
    one = [ahead / 90 - 1, np.sin(sun), np.cos(sun), np.sin(year), np.cos(year), (lat - 38) / 8, np.hypot(air.flow[0].mean(), air.flow[1].mean()) / 4 - 1]
    return np.concatenate([pic, np.broadcast_to(np.array(one, "f4")[:, None, None], (len(one), *pic.shape[1:]))]).astype("f4")


# NOAA's storm model ----------------------------------------------------------------------------------------------------
def runs(place: dict, scan: dt.datetime, times: list[dt.datetime], c: dict, ready_min: int, get_range) -> dict:
    """The HRRR's own radar, in the map's strengths, from its two newest runs: {run, now: [2 maps], then: {time: [2 maps]}, snow: {time: mask}}."""
    import eccodes
    first = (scan - dt.timedelta(minutes=ready_min)).replace(minute=0, second=0, microsecond=0)
    pts = Y.model_cells(place["lat"], place["lon"], c)
    epoch = dt.datetime(1970, 1, 1, tzinfo=UTC)
    here = epoch + dt.timedelta(minutes=15 * round((scan - epoch).total_seconds() / 900))

    def field(u: str, span: tuple[int, int | None]) -> np.ndarray:
        g = eccodes.codes_new_from_message(get_range(u, f"bytes={span[0]}-{'' if span[1] is None else span[1]}"))
        try:
            v = eccodes.codes_get_values(g)
        finally:
            eccodes.codes_release(g)
        if v.size != 1799 * 1059:
            raise ValueError("the HRRR's grid changed")
        return np.where(pts >= 0, v[np.maximum(pts, 0)], -99).astype("f4")

    got: dict = {"run": first, "now": [], "then": {t: [] for t in times}, "snow": {}}
    for back in (0, 1):
        run = first - dt.timedelta(hours=back)
        files: dict[int, list[dt.datetime]] = {}
        for t in dict.fromkeys([here, *times]):
            files.setdefault(max(1, -(-int((t - run).total_seconds() // 60) // 60)), []).append(t)
        for h, ts in files.items():
            u = f"https://noaa-hrrr-bdp-pds.s3.amazonaws.com/hrrr.{run:%Y%m%d}/conus/hrrr.t{run:%H}z.wrfsubhf{h:02d}.grib2"
            mins = {t: int((t - run).total_seconds() // 60) for t in ts}
            w = Y.wanted(get_range(u + ".idx", None).decode(), list(mins.values()))
            for t in ts:
                z = field(u, w[(mins[t], "echo")])
                lev = np.where(z >= c["layers"]["model"]["least_dbz"], 1 + np.digitize(z, c["steps"]), 0).astype("f4")
                if t == here:
                    got["now"].append(lev)
                if t in got["then"]:
                    got["then"][t].append(lev)
                    if back == 0:
                        got["snow"][t] = field(u, w[(mins[t], "snow")]) > 0.5
    return got


# all of it together ----------------------------------------------------------------------------------------------------
def times(scan: dt.datetime, c: dict) -> list[dt.datetime]:
    """The quarter hours ahead of a scan, from a few minutes after it on: the HRRR's own steps."""
    t = scan.replace(minute=0, second=0, microsecond=0)
    q = c["ahead"]
    return [x for x in (t + dt.timedelta(minutes=15 * i) for i in range(1, 60))
            if q["least_min"] <= (x - scan).total_seconds() / 60 <= q["most_min"]]


def even(p: np.ndarray) -> np.ndarray:
    """Each cell with its eight neighbours: the network works two cells at a time, which shows as dots along an edge."""
    q = np.pad(p, ((0, 0), (1, 1), (1, 1)), mode="edge")
    h, v = p.shape[1:]
    return sum(q[:, a:a + h, b:b + v] for a in range(3) for b in range(3)) / 9


def draw(p: np.ndarray, cut: np.ndarray, sure: list[float]) -> tuple[np.ndarray, np.ndarray]:
    """Likelihoods of each strength or stronger -> the strength drawn, and how sure its cell is of anything worth calling rain (0 a guess, 2 near sure)."""
    lev = (p >= cut[:, None, None]).cumprod(0).sum(0).astype("u1")
    return lev, np.digitize(p[1], sure).astype("u1")


def look(place: dict, cfg: dict, get_range, scans: list[tuple[dt.datetime, np.ndarray]], w: dict[str, np.ndarray] | None = None) -> dict:
    """The document the page draws: `gz` is one byte a cell, the map's own code with how sure above it (<< 5), time after time. `said`, for each time:
    `wet`, the share of the map with rain or snow it expects, percent; and from the test on past storms, in tenths, how often a cell drawn wet was wet,
    a cell drawn heavy had heavy rain within about 10 miles, and a heavy cell had been drawn that near."""
    c, scan = cfg["map"], scans[-1][0]
    if (scan - scans[0][0]).total_seconds() < 60 * c["ahead"]["history_min"]:
        return {"kind": "ahead", "v": 1, "none": True}
    w = w or weights()
    edge = Q.edges(place["lat"], place["lon"], c)
    v = K.Seen(scans, place, edge, c["marks"], cfg["motion"])
    air, ts = Air(v), times(scan, c)
    hrrr = runs(place, scan, ts, c, cfg["hrrr"]["ready_min"], get_range)
    old = [v.back(a)[1] for a in AGES]
    snow0, out, said = (v.now & 1).astype("f4") * (v.now > 1), [], []
    lead = w["lead"]
    for t in ts:
        m = int((t - scan).total_seconds() // 60)
        ahead = LEG * round(m / LEG)
        p = even(net(inputs(old, hrrr["now"], hrrr["then"][t], air, ahead, t, place["lat"], place["lon"]), w))
        lev, sure = draw(p, np.array([np.interp(m, lead, w["cut"][:, k]) for k in range(8)]), c["ahead"]["sure"])
        lev, sure = (np.pad(a, ((0, edge["ny"] - a.shape[0]), (0, edge["nx"] - a.shape[1])), mode="edge") for a in (lev, sure))
        y, x = air.back(ahead)
        wet = sample((v.now > 1).astype("f4"), y, x)
        snow = np.where(wet > 0.3, sample(snow0, y, x) > 0.5 * wet, hrrr["snow"][t])           # the radar's own snow is carried along; the model says it for the rest
        unseen = v.now == Q.UNSEEN
        out.append(np.where(unseen, Q.UNSEEN, np.where(lev > 0, (2 * lev + snow) | sure << 5, 0)).astype("u1"))
        i = int(abs(lead - m).argmin())
        clear = ~unseen[:p.shape[1], :p.shape[2]]
        said.append({"wet": round(100 * float(p[1][clear].sum() / max(1, clear.sum())), 1), **{k: round(10 * float(w["hit"][i, n])) for n, k in enumerate(("rain", "heavy", "found"))}})
    return {"kind": "ahead", "v": 1, "scan": f"{scan:%Y-%m-%dT%H:%M:%SZ}", "run": f"{hrrr['run']:%Y-%m-%dT%H:%M:%SZ}", **edge,
            "at": [f"{t:%Y-%m-%dT%H:%M:%SZ}" for t in ts], "said": said, "learned": int(w["learned"]), "gz": Y.pack(np.stack(out))}
