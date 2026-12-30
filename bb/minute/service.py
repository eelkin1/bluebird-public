"""    python -m bb.minute.service --home DIR          run
    python -m bb.minute.service --home DIR --once   one look, printed, nothing sent

Under --home: where.json (the place and the day's rules), state.json (what was told), strip.json, health.json (read by the signed report and
wayback.py, never public), forecasts-YYYYMM.jsonl (every forecast with its result), sent-YYYYMM.jsonl (every alert, sent or held, and why).
The web part listens on 127.0.0.1 only; the server's web front (Caddy) adds HTTPS.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import hmac
import http.client
import http.server
import json
import io
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import zipfile
from pathlib import Path

import yaml

from bb.minute import ahead as AH
from bb.minute import alerts as A
from bb.minute import hrrr as H
from bb.minute import lightning as L
from bb.minute import official as O
from bb.minute import product as P
from bb.minute import radar as R
from bb.minute import layers, radarmarks, radarpic
from bb.minute import lookup as U
from bb.minute import score as S

UTC = dt.timezone.utc
KEEP_SCANS = 13
STALE_MIN = 8


def now() -> dt.datetime:
    return dt.datetime.now(UTC)


def iso(t: dt.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def plain(x):
    if isinstance(x, dt.datetime):
        return iso(x)
    return x.item() if hasattr(x, "item") else str(x)


def derive(password: str, use: str) -> bytes:
    """"""
    return hashlib.pbkdf2_hmac("sha256", password.encode(), f"example-minute-{use}".encode(), 300_000)


def sign(key: bytes, stamp: str, path: str, body: bytes) -> str:
    return hmac.new(key, f"{stamp}\n{path}\n".encode() + body, hashlib.sha256).hexdigest()


def signed(key: bytes, stamp: str, path: str, body: bytes, sig: str, at: float) -> bool:
    try:
        fresh = abs(at - int(stamp)) <= 300
    except ValueError:
        return False
    return fresh and hmac.compare_digest(sign(key, stamp, path, body), sig)


def check_where(w: dict) -> dict:
    """Only the fields the program uses, in range; anything else is dropped or refused."""
    lat, lon = float(w["lat"]), float(w["lon"])
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("not a place")
    q = w.get("quiet") or {}
    return {"place": str(w["place"])[:60], "lat": round(lat, 2), "lon": round(lon, 2), "tz": str(w["tz"])[:40],
            "daily_limit": int(w["daily_limit"]), "others_today": int(w.get("others_today", 0)), "reserve": int(w.get("reserve", 0)), "day": str(w.get("day", ""))[:10],
            "quiet": {"start": str(q.get("start", "00:00"))[:5], "end": str(q.get("end", "07:00"))[:5]},
            "glow": None if w.get("glow") is None else min(5000.0, max(0.0, float(w["glow"]))),
            "paused": bool(w.get("paused")), "off": bool(w.get("off")), "until": str(w.get("until") or "")[:20], "next": [
                check_where({**w, **n, "next": []}) | {"from": str(n["from"])[:20]} for n in (w.get("next") or [])[:6]]}


def place_now(w: dict, at: dt.datetime) -> dict:
    """The place in force: the last `next` row whose time has come. Another day's push count doesn't carry over."""
    out = w
    for n in sorted(w.get("next", []), key=lambda n: n["from"]):
        if n["from"] <= iso(at):
            out = {**n, "others_today": w["others_today"], "day": w["day"]}
    from zoneinfo import ZoneInfo
    if out.get("day") != at.astimezone(ZoneInfo(out["tz"])).date().isoformat():
        out = {**out, "others_today": 0}
    return out


class Desk:
    """Everything that remembers. `getter(url)` and `push(title, text, urgent)` are passed in, so tests run offline."""

    def __init__(self, home: Path, cfg: dict, fit: dict, getter=R.http_get, push=None, get_range=None):
        self.home, self.c, self.fit, self.get, self.push = home, cfg, fit, getter, push
        self.get_range = get_range or _get_range
        home.mkdir(parents=True, exist_ok=True)
        raw = self._load("state.json", {})
        self.state = A.State(**{k: v for k, v in raw.get("alerts", {}).items() if k in A.State.__dataclass_fields__})   # an older copy, after a way back, too
        self.waiting: list[dict] = raw.get("waiting", [])
        self.seen: dict[int, bool] = {int(k): v for k, v in raw.get("seen", {}).items()}
        self.spot = raw.get("spot")
        self.scans: list[dict] = []
        self.pics: dict[dt.datetime, object] = {}      # the radar map's last hour
        self.showers: tuple = (None, None)
        self.ahead: dict | None = None                 # what the newest look says comes to the place, for the map's marks
        self.struck: tuple | None = None               # (time, ground strikes on the map's cells)
        self.marked: tuple | None = None               # (scan, its marks): worked out once a scan, when somebody asks
        self.deep: tuple | None = None                 # (place, when made, the map's other layers): made when the page asks
        self.digging = False
        self.later: tuple | None = None                # (place, when made, the map's pictures ahead of now): the same
        self.drawing = False
        self.hrrr: list[dict] = []
        self.hrrr_run: dt.datetime | None = None
        self.warned_at: dt.datetime | None = None
        self.last_scan: dt.datetime | None = None
        self.radar_here = True
        self.beat_at = 0.0
        self.health = {"started": iso(now()), "errors": {}}
        self.lock = threading.RLock()

    # files -------------------------------------------------------------------------------------------------------
    def _load(self, name: str, default):
        try:
            return json.loads((self.home / name).read_text())
        except (OSError, ValueError):
            return default

    def _save(self, name: str, doc) -> None:
        tmp = self.home / (name + ".tmp")
        tmp.write_text(json.dumps(doc, default=plain))
        os.replace(tmp, self.home / name)

    def _log(self, kind: str, row: dict, at: dt.datetime) -> None:
        with (self.home / f"{kind}-{at:%Y%m}.jsonl").open("a") as f:
            f.write(json.dumps(row, default=plain) + "\n")

    def save(self) -> None:
        self._save("state.json", {"alerts": self.state.dump(), "waiting": self.waiting, "spot": self.spot,
                                  "seen": {k: v for k, v in self.seen.items()}})

    def where(self, at: dt.datetime) -> dict | None:
        w = self._load("where.json", None)
        return place_now(w, at) if w else None

    # one look ------------------------------------------------------------------------------------------------------
    def box(self, w: dict) -> R.Box:
        h = self.c["radar"]["half_deg"]
        return R.Box(w["lat"], w["lon"], round(h[0] * 100), round(h[1] * 100))

    def moved(self, w: dict) -> None:
        """A new place forgets the old one's scans, spell and waiting scores; the day's count and the warnings stay."""
        spot = [w["lat"], w["lon"]]
        if self.spot != spot:
            self.scans, self.pics, self.hrrr, self.hrrr_run, self.waiting, self.seen = [], {}, [], None, [], {}
            self.ahead = self.struck = self.marked = None
            self.state = A.State(sent=self.state.sent, warned=self.state.warned, looked=self.state.looked)
            self.spot = spot

    def load_scans(self, w: dict, at: dt.datetime, wait_flag_s: float = 25.0) -> bool:
        """Any new scans, oldest first. True when there is a new picture."""
        have = {s["t"] for s in self.scans}
        since = at - dt.timedelta(minutes=2 * KEEP_SCANS + 2)
        z = R.listing(R.HSR, since, at, self.get)
        new = [t for t in z if t not in have][-KEEP_SCANS:]
        if not new:
            return False
        t_end = time.monotonic() + wait_flag_s
        f = R.listing(R.FLAG, since, at, self.get)
        while max(new) not in f and time.monotonic() < t_end:
            time.sleep(3)
            f = R.listing(R.FLAG, since, at, self.get)
        b, got = self.box(w), False
        for t in new:
            if t not in f:
                continue               # its type file is late: taken on a later pass, or skipped
            wide = []                  # the same two grids cut wider, for the radar map

            def take(key: str, fill: float):
                grid = R.decode(self.get(f"{R.BUCKET}/{key}"))
                wide.append(self.guard("radar map", self.wide, grid, w, fill))
                return R.crop(grid, b, fill)
            self.scans.append({"t": t, "z": take(z[t], -999.0), "f": take(f[t], R.NO_COVER)})
            self.guard("radar map", self.picture, t, *wide)
            got = True
        self.scans = sorted(self.scans, key=lambda s: s["t"])[-KEEP_SCANS:]
        return got

    def wide(self, grid, w: dict, fill: float):
        return radarpic.piece(grid, w["lat"], w["lon"], self.c["map"], fill) if "map" in self.c else None

    def picture(self, t: dt.datetime, z, f) -> None:
        """"""
        if z is None or f is None:
            return
        c = self.c["map"]
        self.pics[t] = radarpic.coarse(radarpic.codes(z, f, c), c["every"])
        old = max(self.pics) - dt.timedelta(minutes=c["loop_min"] + 4)
        self.pics = {k: v for k, v in self.pics.items() if k >= old}
        self.guard("radar map at home", self.fell, t, self._load("fell.json", {}), c)

    def fell(self, t: dt.datetime, kept: dict, c: dict) -> None:
        """What each scan had over the place itself, for grading a call about the next hour: [[scan, code], ...], a line only where it changes."""
        a = self.pics[t]
        code, spot, rows = int(a[a.shape[0] // 2, a.shape[1] // 2]), list(self.spot or []), kept.get("rows", [])
        if kept.get("spot") != spot:
            kept, rows = {"spot": spot, "from": iso(t)}, []
        if rows and iso(t) <= kept.get("to", ""):
            return
        if rows and (t - dt.datetime.fromisoformat(kept["to"].replace("Z", "+00:00"))).total_seconds() > 60 * c["home_gap_min"]:
            rows.append([kept["to"], radarpic.UNSEEN])                  # the server was away: nobody knows
        if not rows or rows[-1][1] != code:
            rows.append([iso(t), code])
        old = iso(t - dt.timedelta(hours=c["home_h"]))
        while len(rows) > 1 and rows[1][0] < old:
            rows.pop(0)
        self._save("fell.json", {**kept, "to": iso(t), "rows": rows})

    def radar(self) -> dict:
        """"""
        at = now()
        with self.lock:
            w, pics, here = self.where(at), dict(self.pics), self.spot
        if not w or w.get("off") or not R.covered(w["lat"], w["lon"], 50):
            return {"kind": "radar", "v": 1, "none": True}
        if here != [w["lat"], w["lon"]] or not pics or (at - max(pics)).total_seconds() > 60 * STALE_MIN:
            return {"kind": "radar", "v": 1, "wait": True}
        doc = radarpic.pack(w["place"], w["lat"], w["lon"], w["tz"], [(t, pics[t]) for t in radarpic.keep(list(pics), self.c["map"])], self.c["map"])
        got = self.guard("radar marks", self.marks, w, pics)      # without them the map still opens
        home = self._load("fell.json", {})
        if home.get("spot") == [w["lat"], w["lon"]]:
            doc["home"] = {k: home[k] for k in ("to", "rows")}
        return {**doc, "marks": got} if got else doc

    def marks(self, w: dict, pics: dict) -> dict | None:
        """What is worth pointing at on the newest scan (bb/minute/radarmarks.py)."""
        t = max(pics)
        with self.lock:
            kept, ahead, struck = self.marked, self.ahead, self.struck
        if kept and kept[0] == t:
            return kept[1]
        look = ahead if ahead and abs((t - ahead["at"]).total_seconds()) <= 240 else None   # the newest look may be one scan behind
        bolts = struck[1] if struck and abs((t - struck[0]).total_seconds()) <= 600 else None
        got = radarmarks.marks(sorted(pics.items()), w, radarpic.edges(w["lat"], w["lon"], self.c["map"]), self.c["map"], self.c["motion"], look, bolts)
        if look and look["at"] == t:                              # a scan whose own look isn't done yet is worked out again
            with self.lock:
                if self.spot == [w["lat"], w["lon"]]:
                    self.marked = (t, got)
        return got

    def layers(self, start=lambda fn: threading.Thread(target=fn, daemon=True).start()) -> dict:
        """Rotation, hail, storm height, lightning, clouds and the model's own radar (bb/minute/layers.py). They take some seconds to fetch,
        so the first ask starts that and answers {wait}; the page asks again."""
        at = now()
        with self.lock:
            w, pics, here, kept = self.where(at), dict(self.pics), self.spot, self.deep
        spot = [w["lat"], w["lon"]] if w else None
        if not w or w.get("off") or not R.covered(w["lat"], w["lon"], 50):
            return {"kind": "layers", "v": 1, "none": True}
        if kept and kept[0] == spot and (at - kept[1]).total_seconds() < 60 * self.c["map"]["layers"]["keep_min"]:
            return kept[2]
        if here == spot and pics and (at - max(pics)).total_seconds() <= 60 * STALE_MIN:
            with self.lock:
                busy, self.digging = self.digging, True
            if not busy:
                def dig() -> None:
                    try:
                        doc = self.guard("radar layers", layers.look, w, self.c, self.get, self.get_range, sorted(pics.items()),
                                         lambda name, e: self.bad(f"radar layer {name}", e))
                        for name in (doc or {}).get("layers", {}):
                            self.ok(f"radar layer {name}")
                        for name in ("model", "ground", "talk"):
                            if doc and name in doc:
                                self.ok(f"radar layer {name}")
                        with self.lock:
                            self.deep = (spot, now(), doc or {"kind": "layers", "v": 1, "none": True})
                    finally:
                        self.digging = False
                start(dig)
        return {"kind": "layers", "v": 1, "wait": True}

    def coming(self, start=lambda fn: threading.Thread(target=fn, daemon=True).start()) -> dict:
        """The map's pictures ahead of now (bb/minute/ahead.py). They take some seconds, so the first ask starts that and answers {wait}."""
        at = now()
        with self.lock:
            w, pics, here, kept = self.where(at), dict(self.pics), self.spot, self.later
        spot = [w["lat"], w["lon"]] if w else None
        if not w or w.get("off") or not AH.WEIGHTS.exists() or not R.covered(w["lat"], w["lon"], 50):
            return {"kind": "ahead", "v": 1, "none": True}
        if kept and kept[0] == spot and (at - kept[1]).total_seconds() < 60 * self.c["map"]["ahead"]["keep_min"]:
            return kept[2]
        if here == spot and pics and (at - max(pics)).total_seconds() <= 60 * STALE_MIN:
            with self.lock:
                busy, self.drawing = self.drawing, True
            if not busy:
                def work() -> None:
                    try:
                        doc = self.guard("radar ahead", AH.look, w, self.c, self.get_range, sorted(pics.items()))
                        with self.lock:
                            self.later = (spot, now(), doc or {"kind": "ahead", "v": 1, "none": True})
                    finally:
                        self.drawing = False
                start(work)
        return {"kind": "ahead", "v": 1, "wait": True}

    def lightning(self, w: dict, at: dt.datetime) -> tuple[dict | None, float | None]:
        b, out = self.box(w), [None, None]
        for i, prod in enumerate((L.STRIKES, L.CHANCE)):
            ks = R.listing(prod, at - dt.timedelta(minutes=8), at, self.get)
            if not ks:
                continue
            t, key = list(ks.items())[-1]
            grid = R.decode(self.get(f"{R.BUCKET}/{key}"))
            g = R.crop(grid, b, L.fill(prod))
            if i == 0:
                self.guard("radar map strikes", self.strikes, t, grid, w)
                out[0] = L.nearest(g, b.km)
                if out[0]:
                    out[0]["at"] = t
            else:
                p = L.chance(g, b.km, self.c["lightning"]["watch_km"])
                out[1] = None if p is None else round(float(P.curve(p, self.fit["lightning"]["curve"])), 2)
        return out[0], out[1]

    def strikes(self, t: dt.datetime, grid, w: dict) -> None:
        wide = self.wide(grid, w, L.fill(L.STRIKES))
        if wide is not None:
            self.struck = (t, radarpic.coarse((wide > 0).astype("u1"), self.c["map"]["every"]))

    def refresh_hrrr(self, w: dict, at: dt.datetime) -> None:
        run = (at - dt.timedelta(minutes=self.c["hrrr"]["ready_min"])).replace(minute=0, second=0, microsecond=0)
        if self.hrrr_run == run:
            return
        got = H.fetch(run, [1, 2, 3, 4], H.Near(w["lat"], w["lon"], self.c["hrrr"]["near_km"]), self.c["wet"], self.get_range)
        with self.lock:
            if self.spot == [w["lat"], w["lon"]]:
                self.hrrr, self.hrrr_run = got, run

    def hrrr_pass(self, at: dt.datetime) -> None:
        w = self.where(at)
        if w and not w.get("off") and R.covered(w["lat"], w["lon"]):
            with self.lock:
                self.moved(w)
            self.refresh_hrrr(w, at)

    def tell(self, got: list[dict], at: dt.datetime, scan: dt.datetime | None) -> None:
        """Push what may go. Only an accepted push is marked told and counted; a held or failed one is logged once and
        comes round again on the next scan while it is still true."""
        for g in got:
            if not g["send"] and not A.worth_logging(self.state, g, at, self.c, "held"):
                continue
            row = {"at": iso(at), "scan": iso(scan) if scan else None, "what": g["what"], "title": g["text"][0], "text": g["text"][1],
                   "send": g["send"], "why": g["why"]}
            if g["send"] and self.push:
                try:
                    self.push(g["text"][0], g["text"][1], g["what"] == "warning")
                    row["phone_after_s"] = round((now() - scan).total_seconds()) if scan else None
                    self.ok("push")
                except (OSError, http.client.HTTPException) as e:
                    row["push_failed"] = f"{type(e).__name__}: {e}"[:120]
                    self.bad("push", e)
                    if not A.worth_logging(self.state, g, at, self.c, "failed"):
                        continue
                else:
                    A.delivered(self.state, g, at)
            self._log("sent", row, at)

    def ok(self, name: str) -> None:
        self.health["errors"].pop(name, None)

    def bad(self, name: str, e: Exception) -> None:
        """`since` is when it first failed, so the hourly run can tell a hiccup from a broken feed."""
        was = self.health["errors"].get(name) or {}
        self.health["errors"][name] = {"since": was.get("since") or iso(now()), "at": iso(now()), "error": f"{type(e).__name__}: {e}"[:160]}

    def guard(self, name: str, fn, *a):
        """One source failing never stops the others; the health file says so."""
        try:
            r = fn(*a)
            self.ok(name)
            return r
        except Exception as e:  # noqa: BLE001 (a long-running program must outlive any one bad file)
            self.bad(name, e)
            traceback.print_exc()
            return None

    def radar_pass(self, at: dt.datetime, wait_flag_s: float = 25.0) -> dict | None:
        """New scan -> look -> alerts. None when there is nothing new, no place, or no radar there."""
        w = self.where(at)
        self.radar_here = bool(w and not w.get("off") and R.covered(w["lat"], w["lon"], 50))
        if not w:
            return None
        with self.lock:
            self.moved(w)
        if not self.radar_here:
            why = "no exact spot set for this place" if w.get("off") else "no national radar here"
            self._save("strip.json", {"at": iso(at), "place": w["place"], "seen": False, "why": why})
            return None
        if not self.load_scans(w, at, wait_flag_s):
            return None
        strike, chance = self.guard("lightning", self.lightning, w, at) or (None, None)
        k, strip = P.look(self.scans, self.box(w), self.c, self.fit, self.hrrr, extra={"strike": strike, "strike_chance": chance})
        if (at - k.at).total_seconds() > 60 * STALE_MIN:
            k.seen = False                 # an old picture is never told as news
        with self.lock:
            got = A.decide(self.state, k, w, self.c)
            self.tell(got, now(), k.at)
            self.score(k)
            self._save("strip.json", {**strip, "place": w["place"], "strike": strike, "strike_chance": chance,
                                      "p_start": k.p_start, "start": k.start, "p_stop": k.p_stop, "stop": k.stop,
                                      "later": [h for h in self.hrrr if h["at"] > k.at]})
            self.ahead = {**strip, "start": k.start, "stop": k.stop, "p_start": k.p_start, "p_stop": k.p_stop} if k.seen else None
            self.last_scan = k.at
            self.beat(at)
            self.save()
        return {"look": k, "strip": strip, "told": got}

    def score(self, k: A.Look) -> None:
        t = int(k.at.timestamp())
        if not k.seen:
            return
        self.seen[t] = bool(self.wet_now())
        self.seen = {a: v for a, v in self.seen.items() if a > t - 4 * 3600}
        if t % 600 == 0 and (k.dry or k.wet):
            self.waiting.append({"t": t, "what": "S" if k.dry else "E", "kind": k.kind,
                                 "p": {str(h): v for h, v in (k.p_start if k.dry else k.p_stop).items()}, "q": k.start if k.dry else k.stop})
        done, self.waiting = S.settle(self.waiting, self.seen, t, self.c)
        for d in done:
            self._log("forecasts", d, k.at)

    def wet_now(self) -> bool:
        from bb.minute import nowcast as N
        s, r = self.scans[-1], 6
        cy, cx = (s["z"].shape[0] - 1) // 2, (s["z"].shape[1] - 1) // 2
        cut = (slice(cy - r, cy + r + 1), slice(cx - r, cx + r + 1))
        b = R.Box(self.spot[0], self.spot[1], 1, 1)
        return N.near_max(N.margin(R.echo(s["z"][cut], s["f"][cut]), s["f"][cut], self.c["wet"]), b.km, self.c["wet"]["near_km"])[r, r] > 0

    def warning_pass(self, at: dt.datetime) -> list[dict]:
        """Every half minute, on its own thread: a slow radar file never delays a Tornado Warning."""
        w = self.where(at)
        if not w or w.get("off"):
            self.warned_at = at            # nowhere to watch is not a failure
            return []
        got = O.warnings(self.get(O.url(w["lat"], w["lon"])), w["lat"], w["lon"], at, self.c["alerts"]["warnings"])
        with self.lock:
            self.warned_at = at
            told = A.decide(self.state, A.Look(at=at, seen=False, warnings=got), w, self.c)
            told = [g for g in told if g["what"] == "warning"]
            self.tell(told, at, None)
            if told:
                self.save()
        return told

    def shower(self, w: dict, at: dt.datetime, c: dict) -> dict | None:
        """Tonight's meteor shower, worked out once for each run of the model."""
        ready = self.c["hrrr"]["ready_min"]
        key = [w["lat"], w["lon"], iso(at - dt.timedelta(minutes=ready))[:13]]
        if not U.due(at, w["tz"], c):
            return None
        if self.showers[0] != key:
            self.showers = (key, U.meteors(w, at, c, ready, self.get_range))
        return self.showers[1]

    def lookup_pass(self, at: dt.datetime, look=lambda: None) -> list[dict]:
        """"""
        w, c = self.where(at), self.c["lookup"]
        if not w or w.get("off") or not U.in_reach(w):
            return []
        with self.lock:
            self.moved(w)
        got = [self.guard("northern lights", U.aurora, w, at, c, self.get, look),
               self.guard("meteor showers", self.shower, w, at, c)]
        with self.lock:
            got = [g for g in got if g and g["id"] not in self.state.looked]
            if self.spot != [w["lat"], w["lon"]] or not got:
                return []
            told = A.gate(self.state, got, at, w, self.c)
            self.tell(told, at, None)
            self.save()
        return told

    def _version(self) -> str | None:
        try:
            return Path("/var/lib/ntfy-version").read_text().strip()[:80]
        except OSError:
            return None

    def beat(self, at: dt.datetime) -> None:
        """health.json, about once a minute whether or not there was a new scan: a late radar feed is not a dead server.
        `release` and `healthy` are what the way-back script (ops/minute/first-boot.yaml, wayback.py) waits for after a code
        update: every loop has gone round since the start with no error, and where there is radar, a scan was read."""
        scan, err = self.last_scan, self.health["errors"]
        well = self.warned_at is not None and not ({"warnings", "radar"} & set(err)) and (scan is not None or not self.radar_here)
        undone = self._load("rolled_back.json", {})
        self.health.update({"release": Path(__file__).resolve().parents[2].name, "at": iso(at), "scan": iso(scan) if scan else None,
                            "scan_age_s": round((at - scan).total_seconds()) if scan else None,
                            "warnings_at": iso(self.warned_at) if self.warned_at else None,
                            "hrrr_run": iso(self.hrrr_run) if self.hrrr_run else None, "waiting": len(self.waiting),
                            "radar_here": self.radar_here, "healthy": well, "ntfy": self._version(),
                            "rolled_back": undone.get("release") if str(undone.get("at", "")) > iso(at - dt.timedelta(days=2)) else None})
        self._save("health.json", self.health)
        self.beat_at = time.monotonic()

    def round(self, at: dt.datetime) -> None:
        """One turn of the main loop."""
        self.guard("radar", self.radar_pass, at)
        if time.monotonic() - self.beat_at >= 60 or not self.beat_at:
            with self.lock:
                self.beat(now())

    def report(self) -> dict:
        """What the hourly run reads (signed): sends, held alerts and scores of the last two months."""
        def tail(kind: str) -> list[dict]:
            rows = []
            for f in sorted(self.home.glob(f"{kind}-*.jsonl"))[-2:]:
                rows += [json.loads(x) for x in f.read_text().splitlines() if x.strip()]
            return rows
        w = self.where(now())
        # the beat waits for a slow scan; the warnings run on their own thread, so say when they really last ran
        health = {**self.health, "warnings_at": iso(self.warned_at) if self.warned_at else None}
        return {"health": health, "sent": tail("sent")[-60:], "scores": S.summary(tail("forecasts")),
                "strip": self._load("strip.json", None), "sent_today": A.sent_today(self.state, now(), w["tz"]) if w else 0}


NAMES = re.compile(r"(bb/__init__|bb/minute/[a-z_]+)\.py|bb/minute/ahead\.npz|config/minute(_fit\.json|\.yaml)")


def install(blob: bytes, root: Path, check=None) -> str:
    """A signed code update: a zip of this package, the weights ahead.py reads and its two config files, nothing else. It is unpacked beside the running
    copy, tried, and only then made current; a bad one changes nothing, and one that starts but isn't healthy within a few
    minutes is undone by wayback.py. Returns the new release's name."""
    z = zipfile.ZipFile(io.BytesIO(blob))
    names = z.namelist()
    if not names or not all(NAMES.fullmatch(n) for n in names) or sum(i.file_size for i in z.infolist()) > 2_000_000:
        raise ValueError("not a Bluebird bundle")
    name = hashlib.sha256(blob).hexdigest()[:12]
    new = root / "releases" / name
    for n in names:
        f = new / n
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(z.read(n))
    (check or _check)(new)
    was = (root / "current").resolve().name if (root / "current").exists() else None
    if was and was != name:                # wayback.py goes back to `previous` unless this copy reports healthy in time
        try:
            good = json.loads((root / "trial.json").read_text())["previous"]       # an unproven copy is no way back
        except (OSError, ValueError, KeyError):
            good = was
        if good != name:
            tmp = root / "trial.tmp"
            tmp.write_text(json.dumps({"release": name, "previous": good, "at": time.time()}))
            os.replace(tmp, root / "trial.json")
        else:
            (root / "trial.json").unlink(missing_ok=True)
    link = root / "next"
    link.unlink(missing_ok=True)
    link.symlink_to(new)
    os.replace(link, root / "current")
    return name


def _check(new: Path) -> None:
    r = subprocess.run([sys.executable, "-m", "bb.minute.service", "--check"], cwd=new, capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise ValueError(f"the new copy doesn't start: {r.stderr[-200:]}")


def _get_range(url: str, rng: str | None) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "minute-weather/1", **({"Range": rng} if rng else {})})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
        return r.read()


def ntfy(base: str, topic: str, user: str, password: str):
    auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()

    def push(title: str, text: str, urgent: bool) -> None:
        body = json.dumps({"topic": topic, "title": title, "message": text, "priority": 5 if urgent else 4,
                           "tags": ["warning"] if urgent else []}).encode()
        req = urllib.request.Request(base, data=body, headers={"Authorization": auth, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 (127.0.0.1)
            r.read()
    return push


NTFY = re.compile(r"\d{1,3}\.\d{1,3}\.\d{1,3}")
ORDERS = {"/minute/where": 20_000, "/minute/sky": 500, "/minute/meteo": 3000, "/minute/test": 200, "/minute/bundle": 500_000, "/minute/ntfy": 500}    # and the most each may hold
UPDATES = ("/minute/bundle", "/minute/ntfy")       # signed with the update key, which the forecasters' environment never holds
BODY_S, AT_ONCE = 20.0, 24


def want_ntfy(doc: dict, root: Path) -> str:
    """Leaves an order for the updater (ntfyup.sh, its own root unit): one released version of ntfy and its checksum."""
    v, h = str(doc["version"]), str(doc["sha256"])
    if not NTFY.fullmatch(v) or not re.fullmatch(r"[0-9a-f]{64}", h):
        raise ValueError("not a version and a checksum")
    tmp = root / "ntfy.tmp"
    tmp.write_text(f"{v} {h}\n")
    os.replace(tmp, root / "ntfy.want")
    return v


class Server(http.server.ThreadingHTTPServer):
    """At most AT_ONCE connections: a stranger holding many open can't use up a 1 GB machine."""
    daemon_threads = True

    def __init__(self, *a):
        self.room = threading.BoundedSemaphore(AT_ONCE)
        super().__init__(*a)

    def process_request(self, request, client_address):
        if not self.room.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.room.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.room.release()


class Guesses:
    """Wrong signatures from one address: 30, then one a minute, the same as the sign-in page's own limit."""
    BURST, EVERY_S, MOST = 30, 60.0, 5000

    def __init__(self):
        self.lock, self.by = threading.Lock(), {}      # address: (wrong guesses still counted, when)

    def _now(self, who: str, t: float) -> float:
        n, at = self.by.get(who, (0.0, t))
        return max(0.0, n - (t - at) / self.EVERY_S)

    def shut(self, who: str, t: float) -> bool:
        with self.lock:
            return self._now(who, t) > self.BURST - 1

    def wrong(self, who: str, t: float) -> None:
        with self.lock:
            if len(self.by) >= self.MOST:
                self.by = {w: v for w, v in self.by.items() if self._now(w, t) > 0}
            if len(self.by) < self.MOST or who in self.by:
                self.by[who] = (self._now(who, t) + 1, t)


def cert_until(host: str, port: int = 443) -> str:
    """When the certificate this server shows for its own name runs out. Asked here, because the cloud runs see only their proxy's."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as raw, \
            ssl.create_default_context().wrap_socket(raw, server_hostname=host) as c:
        return iso(dt.datetime.fromtimestamp(ssl.cert_time_to_seconds(c.getpeercert()["notAfter"]), dt.timezone.utc))


def web(desk: Desk, key: bytes, port: int, root: Path | None = None, restart=lambda: os._exit(0), update_key: bytes | None = None, sky=None, meteo=None) -> Server:
    used: dict[str, float] = {}            # signatures of the last ten minutes: an order works once
    gate, guesses, looked = threading.Lock(), Guesses(), [0.0]

    def certificate(host: str) -> None:
        """At most hourly. A failed look keeps the last date, which then comes due by itself."""
        if time.time() - looked[0] < 3000 or not re.fullmatch(r"[a-z0-9.-]{4,100}", host):
            return
        looked[0] = time.time()
        try:
            until = cert_until(host)
        except (OSError, ValueError, KeyError):
            return
        with desk.lock:
            desk.health["cert_until"] = until

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = 10                       # one silent read

        def _out(self, code: int, doc) -> None:
            b = json.dumps(doc, default=plain).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _big(self, code: int, doc) -> int:
            """A long answer, zipped for whoever takes it that way: the machine's free traffic is small."""
            from bb.minute.skyserve import squeeze
            b, zipped = squeeze(doc, self.headers.get("Accept-Encoding"))
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            if zipped:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return len(b)

        def _mcp(self, n: int) -> None:
            """The app's way to the live sky (bb.minute.skyserve). Wrong passwords count against the caller like wrong signatures."""
            who = self._who()
            if sky is None or guesses.shut(who, time.time()):
                self._out(404 if sky is None else 429, {})
            elif not 0 < n <= 10_000:
                self._out(413, {})
            elif not sky.may(self.headers.get("Authorization", ""), key, derive):
                if self.headers.get("Authorization"):
                    guesses.wrong(who, time.time())
                self._out(401, {"error": "The alerts password goes in the API key box."})
            else:
                body = self._body(n)
                try:
                    m = json.loads(body or b"")
                except ValueError:
                    self._out(400, {})
                    return
                r = sky.rpc(m)
                if r is None:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._big(200, r)

        def _who(self) -> str:
            """The caller's address, as the web front in front of this program wrote it (it drops what the caller claims)."""
            return (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[-1].strip()[:60]

        def _ok(self, body: bytes, k: bytes | None) -> bool:
            good = k is not None and signed(k, self.headers.get("X-Stamp", ""), self.path, body, self.headers.get("X-Sign", ""), time.time())
            if not good:
                guesses.wrong(self._who(), time.time())
            return good

        def _body(self, n: int) -> bytes | None:
            """The whole body within BODY_S, or None: nobody may hold a line open before signing in."""
            out, end = b"", time.monotonic() + BODY_S
            while len(out) < n:
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self.connection.settimeout(min(left, self.timeout))
                part = self.rfile.read1(min(65536, n - len(out)))
                if not part:
                    return None
                out += part
            return out

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/minute/health":
                self._out(200, {"ok": True})       # and nothing more: strangers can find this address
            elif self.path == "/minute/mcp":
                self._out(405, {})                 # it answers questions; it has nothing to stream
            elif self.path != "/minute/report" or not self.headers.get("X-Sign"):
                self._out(404, {})
            elif guesses.shut(self._who(), time.time()):
                self._out(429, {})
            elif self._ok(b"", key):
                certificate(self.headers.get("Host", "").split(":")[0])
                with desk.lock:
                    self._out(200, desk.report() | ({"meteo": meteo.used()} if meteo else {}))
            else:
                self._out(404, {})

        def do_POST(self) -> None:  # noqa: N802
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if self.path == "/minute/mcp":
                self._mcp(n)
                return
            if self.path not in ORDERS or not self.headers.get("X-Sign"):
                self._out(404, {})
                return
            if guesses.shut(self._who(), time.time()):
                self._out(429, {})
                return
            if not 0 <= n <= ORDERS[self.path]:
                self._out(413, {})
                return
            body = self._body(n)
            if body is None or not self._ok(body, update_key if self.path in UPDATES else key):
                self._out(404, {})
                return
            sig, t = self.headers["X-Sign"], time.time()
            with gate:
                for old in [x for x, at in used.items() if at < t - 600]:
                    del used[old]
                again, used[sig] = sig in used, t
            if again:
                self._out(409, {"error": "already done"})
                return
            try:
                self._order(body)
            except (ValueError, KeyError, TypeError, zipfile.BadZipFile, subprocess.TimeoutExpired) as e:
                self._out(400, {"error": str(e)[:300]})
            except (OSError, LookupError, http.client.HTTPException) as e:
                self._out(502, {"error": str(e)[:100]})

        def _order(self, body: bytes) -> None:
            if self.path == "/minute/test":
                night = bool(json.loads(body or b"{}").get("night"))
                said = "Night test: this is how a tornado warning would arrive." if night else "If you can read this, minute alerts reach your phone."
                desk.push("Bluebird test", f"{said} Sent {iso(now())[11:19]} UTC.", night)
                self._out(200, {"ok": True})
            elif self.path == "/minute/sky":
                if sky is None:
                    raise ValueError("no live sky here")
                self._big(200, sky.answer(json.loads(body or b"{}")))
            elif self.path == "/minute/meteo":
                if meteo is None:
                    raise ValueError("no second line here")
                meteo.serve(json.loads(body or b"{}"), lambda doc: self._big(200, doc))
            elif self.path == "/minute/ntfy":
                self._out(200, {"wanted": want_ntfy(json.loads(body), root)})
            elif self.path == "/minute/bundle":
                self._out(200, {"release": install(body, root)})
                with desk.lock:                # nothing is mid-write when the program restarts into the new copy
                    desk.save()
                    threading.Timer(0.5, restart).start()
            else:
                w = check_where(json.loads(body))
                with desk.lock:
                    desk._save("where.json", w)
                self._out(200, {"ok": True})

        def log_message(self, *a) -> None:
            pass
    return Server(("127.0.0.1", port), Handler)


def load(root: Path) -> tuple[dict, dict]:
    return yaml.safe_load((root / "config" / "minute.yaml").read_text()), json.loads((root / "config" / "minute_fit.json").read_text())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.minute.service", description=__doc__.splitlines()[0])
    ap.add_argument("--home")
    ap.add_argument("--root", default="/opt/minute")
    ap.add_argument("--check", action="store_true", help="load everything, then stop: does this copy start?")
    ap.add_argument("--port", type=int, default=8081)
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args(argv)
    c, fit = load(Path(__file__).resolve().parents[2])
    if a.check:
        import eccodes  # noqa: F401 (the one library with a compiled part)
        return 0
    if a.once:
        r = Desk(Path(a.home), c, fit).radar_pass(now())
        print(json.dumps(None if r is None else {"look": vars(r["look"]), "told": r["told"], "minutes": r["strip"]["minutes"][::5]}, default=plain, indent=1))
        return 0
    desk = Desk(Path(a.home), c, fit, push=ntfy(os.environ.get("NTFY_URL", "http://127.0.0.1:2586"), os.environ["NTFY_TOPIC"], "server", os.environ["NTFY_SERVER_PASSWORD"]))
    try:                    # the live sky rides along; if it can't start, the alerts run without it
        from bb.minute.skyserve import Sky
        sky = Sky(desk, c["sky"], Path(a.root)) if c["sky"].get("enabled", True) else None
    except Exception as e:  # noqa: BLE001
        sky = None
        desk.bad("sky", e)
    try:                    # so does the second line to Open-Meteo
        from bb.minute.meteo import Meteo
        meteo = Meteo(c["meteo"]) if (c.get("meteo") or {}).get("enabled") else None
    except Exception as e:  # noqa: BLE001
        meteo = None
        desk.bad("meteo", e)
    srv = web(desk, bytes.fromhex(os.environ["MINUTE_KEY"]), a.port, Path(a.root),
              update_key=bytes.fromhex(os.environ["MINUTE_UPDATE_KEY"]), sky=sky, meteo=meteo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def warn_loop() -> None:
        while True:
            desk.guard("warnings", desk.warning_pass, now())
            time.sleep(30)
    def hrrr_loop() -> None:
        while True:
            desk.guard("hrrr", desk.hrrr_pass, now())
            time.sleep(60)
    def look() -> dict | None:
        here = sky.here() if sky else None
        with (sky.lock if sky else desk.lock):
            return (sky.now.get(sky.key(here)) or {}).get("look") if here else None
    def lookup_loop() -> None:
        while True:
            time.sleep(60 * c["lookup"]["every_min"])
            desk.guard("look up", desk.lookup_pass, now(), look)
    for loop in (warn_loop, hrrr_loop, *([sky.loop] if sky else []), *([lookup_loop] if (c.get("lookup") or {}).get("enabled") else [])):
        threading.Thread(target=loop, daemon=True).start()
    try:                    # Linux keeps this per thread: reading a dozen scans after a move never slows the warnings
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
    except OSError:
        pass
    while True:
        desk.round(now())
        time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
