"""- `POST /minute/sky`, signed like every other order: the hourly run, which stores the look in the app;
- `POST /minute/mcp`, the app's own way (a claude.ai connector): the alerts password as its API key, checked against the key
  this server already holds. It can only look at the sky; it can't move the alerts or change the program;
- nothing for strangers.

The alerts come first: every look is made at a lower priority than the radar's own loop, whoever asked for it, and a failure
here never touches them. `sky.enabled: false` in config/minute.yaml switches all of it off. The one
library this needs that the server lacks (h5py, which reads the satellite's files) is fetched once, checked against its
published fingerprint, and kept beside the program.
"""

from __future__ import annotations

import ctypes
import datetime as dt
import gzip
import hashlib
import hmac
import io
import json
import math
import os
import resource
import sys
import threading
import time
import zipfile
from pathlib import Path

from bb.minute import sky as K
from bb.minute import skydoc as D
from bb.minute import skymodel as M
from bb.minute import skyunder as U

UTC = dt.timezone.utc
PROTOCOL = "2025-06-18"
TOOL = {
    "name": "look_at_sky", "title": "Look at the sky",
    "description": "What the sky over a place in the United States looks like right now, measured: cloud cover, how high and how thick the cloud is (weather satellite, "
                   "every 5 minutes), its underside (nearest airports), rain, snow and lightning (radar). With no place given it is the place Owner is at now. "
                   "Leave `form` out for an answer in words; the Bluebird app asks for `picture`, `radar` (the last hour of radar where he is) `layers` (hail, rotation and more on the same map) or `ahead` (that map for the next two hours), which are long and only it can draw.",
    "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
        "lat": {"type": "number", "minimum": -90, "maximum": 90}, "lon": {"type": "number", "minimum": -180, "maximum": 180},
        "place": {"type": "string", "maxLength": 60, "description": "What to call the place"}, "tz": {"type": "string", "maxLength": 40},
        "form": {"type": "string", "enum": ["words", "picture", "radar", "layers", "ahead"]}}},
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
}


def ensure(deps: dict, root: Path, fetch) -> None:
    """Each missing library, from its own pinned file: downloaded once, checked, unpacked, and put on the path."""
    for name, d in deps.items():
        try:
            __import__(name)
            continue
        except ImportError:
            pass
        at = root / "lib" / f"{name}-{d['sha256'][:12]}"
        if not at.exists():
            blob = fetch(d["url"], None)
            if hashlib.sha256(blob).hexdigest() != d["sha256"]:
                raise ValueError(f"{name} is not the file it should be")
            tmp = at.with_suffix(f".{os.getpid()}")
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                z.extractall(tmp)
            os.replace(tmp, at)
        if str(at) not in sys.path:
            sys.path.append(str(at))
        __import__(name)


def small(look: dict, every: int) -> dict:
    """A look as one step of the last hour: every other cell, no wide view, no picture detail."""
    out = {k: look[k] for k in ("at", "sat", "over", "low", "words", "base_said", "missing") if k in look}
    for k in ("near", "under", "rain"):
        if k == "under":
            if k in look:
                out[k] = look[k]               # the model's own 3 km cells are few already
            continue
        g = look.get(k)
        if g and g.get("gz"):
            lay = K.unpack(g)
            n = next(iter(lay.values())).shape[0]
            a = ((n - 1) // 2) % every
            cut = {q: v[a::every, a::every] for q, v in lay.items()}
            out[k] = {**{q: v for q, v in g.items() if q not in ("n", "gz")}, "half_km": (next(iter(cut.values())).shape[0] - 1) / 2 * every * g["half_km"] * 2 / (n - 1), **K.pack(cut)}
        elif g:
            out[k] = g
    return out


class Sky:
    """Looks, newest first. `make(spot, at, scan)` and `model(spot, at)` are passed in, so tests run offline."""

    def __init__(self, desk, cfg: dict, root: Path, make=None, model=None, newest=None, under=None, clock=lambda: dt.datetime.now(UTC)):
        self.desk, self.c, self.root, self.clock = desk, cfg, root, clock
        self._make, self._model = make or self._real_make, model or self._real_model
        self._under = under or self._real_under
        self._newest = newest or (lambda spot, at: K.newest(spot["lat"], spot["lon"], at, cfg, desk.get))
        self.lock, self.busy = threading.Lock(), threading.Lock()
        self.now: dict[str, dict] = {}            # spot: {look, seen}
        self.hour: dict[str, list[dict]] = {}
        self.models: dict[str, dict] = {}         # spot: {hour, doc}
        self.unders: dict[str, dict] = {}         # spot: {hour, prof}, the model's cloud by height
        self.reports: dict[str, dict] = {}        # spot: the airports' last reports
        self.want: list[dict] = []                # other places whose HRRR sky was asked for
        self.told: set[str] = set()

    # making ------------------------------------------------------------------------------------------------------------
    def _real_make(self, spot: dict, at: dt.datetime, scan: dict | None) -> dict:
        back_seat()
        ensure(self.c["deps"], self.root, self.desk.get_range)
        return D.make(spot, at, self.c, self.desk.get, self.desk.get_range, scan, self.prof(spot, at), self.reports.setdefault(self.key(spot), {}))

    def _real_model(self, spot: dict, at: dt.datetime) -> dict:
        ready = self.desk.c["hrrr"]["ready_min"]
        try:
            return M.frames(spot, at, self.c, self.desk.get_range, ready)
        except OSError:                          # the newest run is late
            return M.frames(spot, at, self.c, self.desk.get_range, ready + 60)

    def _real_under(self, spot: dict, at: dt.datetime) -> dict:
        ready = self.desk.c["hrrr"]["ready_min"]
        try:
            return U.fetch(spot, at, self.c, self.desk.get_range, ready)
        except OSError:
            return U.fetch(spot, at, self.c, self.desk.get_range, ready + 60)

    def prof(self, spot: dict, at: dt.datetime) -> dict | None:
        """The model's cloud by height for a spot, while its hour is near enough to `at`."""
        p = (self.unders.get(self.key(spot)) or {}).get("prof")
        return p if p and abs((p["valid"] - at).total_seconds()) <= 60 * self.c["under"]["hold_min"] else None

    @staticmethod
    def key(spot: dict) -> str:
        return f"{spot['lat']:.2f},{spot['lon']:.2f}"

    def here(self) -> dict | None:
        w = self.desk.where(self.clock())
        return {k: w[k] for k in ("place", "lat", "lon", "tz")} if w else None

    def fresh(self, spot: dict, scan: dict | None = None, again: bool = False) -> dict:
        """The newest look at a spot, made only when the kept one is old (or `again`). One at a time: two requests never
        double the work."""
        k = self.key(spot)
        if not self.busy.acquire(timeout=self.c["wait_s"]):
            if k in self.now:
                return self.now[k]["look"]       # a feed is slow: the kept look, with its own time
            raise OSError("busy with another look")
        try:
            have, at = self.now.get(k), self.clock()
            if have and not again and (at - have["asked"]).total_seconds() < 60 * self.c["keep"]["minutes"]:
                return have["look"]
            if self.full():
                if have:
                    return have["look"]          # with its own time, so it never passes for now
                raise OSError("short of memory; the alerts come first")
            t0 = time.monotonic()
            try:
                look = self._make(spot, at, scan)
            except K.Unseen as e:
                look = {"kind": "sky", "v": 1, "none": True, "place": spot["place"], "lat": spot["lat"], "lon": spot["lon"], "tz": spot["tz"], "at": D.iso(at),
                        "words": {"line": "No live look here.", "more": [str(e)]}}
            self.note(look_s=round(time.monotonic() - t0, 1), looks=self.kept().get("looks", 0) + 1)
            with self.lock:
                self.now[k] = {"look": look, "asked": at}
                keep = {self.key(self.here() or spot), k}
                for old in sorted((x for x in self.now if x not in keep), key=lambda x: self.now[x]["asked"])[:max(0, len(self.now) - self.c["keep"]["places"])]:
                    self.now.pop(old), self.models.pop(old, None), self.unders.pop(old, None), self.reports.pop(old, None)
            return look
        finally:
            give_back()
            self.busy.release()

    def kept(self) -> dict:
        return self.desk.health.get("sky") or {}

    def note(self, **k) -> None:
        """For the server's report: how long a look takes, when the app last asked through the connector, and the most memory
        the whole program has held. Never where."""
        self.desk.health["sky"] = {**self.kept(), **k, "peak_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)}

    def full(self) -> bool:
        """Is the program near its memory limit? Going past it restarts the alerts too, so the sky waits instead."""
        mb = held_mb()
        self.note(now_mb=mb)
        if mb <= self.c["most_mb"]:
            return False
        self.note(waited=self.kept().get("waited", 0) + 1, waited_at=D.iso(self.clock()))
        return True

    def turn(self) -> None:
        """Every minute"""
        spot, at = self.here(), self.clock()
        if spot and not (self.desk.where(at) or {}).get("off"):
            k = self.key(spot)
            for old in [x for x in self.hour if x != k]:
                del self.hour[old]
            with self.desk.lock:
                scan = self.desk.scans[-1] if self.desk.scans and self.desk.spot == [spot["lat"], spot["lon"]] and (at - self.desk.scans[-1]["t"]).total_seconds() < 600 else None
            have = self.now.get(k)
            try:
                name = self._newest(spot, at)
            except K.Unseen:
                name = "none"
            new = have is None or name not in (None, have.get("scan"))
            if name != "none":
                self.beneath(spot, at)
            look = self.fresh(spot, scan, again=new)
            with self.lock:
                if new and (look.get("none") or name is None or D.iso(K.started(name)) == look["at"]):
                    self.now[k]["scan"] = name
                elif not new:
                    self.now[k]["asked"] = at        # still the newest there is
            if not look.get("none"):
                with self.lock:
                    got = [q for q in self.hour.get(k, []) if q["at"] != look["at"] and q["at"] >= D.iso(at - dt.timedelta(minutes=self.c["loop"]["minutes"] + 10))]
                    self.hour[k] = sorted([*got, small(look, self.c["loop"]["every"])], key=lambda q: q["at"])
                self.model(spot, at)
        while self.want:
            spot = self.want.pop(0)
            self.model(spot, at)
            had = self.prof(spot, at)
            self.beneath(spot, at)
            if had is None and self.prof(spot, at):
                with self.lock:
                    if self.key(spot) in self.now:       # made without it: the next ask makes it anew
                        self.now[self.key(spot)]["asked"] = at - dt.timedelta(days=1)

    def beneath(self, spot: dict, at: dt.datetime) -> None:
        """The model's cloud by height, once for each half hour. Without it the look still comes, and says its depth is a guess."""
        k, hour = self.key(spot), self.half(at)
        kept = self.unders.get(k) or {}
        if kept.get("hour") == hour or self.full():
            return
        try:
            prof = self._under(spot, at)
        except (OSError, ValueError, LookupError) as e:
            self.desk.bad("sky depth", e)
            prof = kept.get("prof")
        else:
            self.desk.ok("sky depth")
        finally:
            give_back()
        self.unders[k] = {"hour": hour, "prof": prof}

    @staticmethod
    def half(at: dt.datetime) -> str:
        return D.iso(at.replace(minute=0, second=0, microsecond=0)) + ("b" if at.minute >= 30 else "a")

    def model(self, spot: dict, at: dt.datetime) -> None:
        k, hour = self.key(spot), self.half(at)
        if (self.models.get(k) or {}).get("hour") == hour or self.full():
            return
        try:
            doc = self._model(spot, at)
        except (OSError, ValueError, LookupError) as e:
            self.desk.bad("sky model", e)
            doc = None if k not in self.models else self.models[k]["doc"]
        else:
            self.desk.ok("sky model")
        self.models[k] = {"hour": hour, "doc": doc}

    # asking ------------------------------------------------------------------------------------------------------------
    def answer(self, ask: dict) -> dict:
        """"""
        here, spot = self.here(), spot_of(ask)
        if spot is None or (here and math.hypot(*D.offset(here["lat"], here["lon"], spot["lat"], spot["lon"])) <= self.c["same_km"]):
            if here is None:
                raise ValueError("no place")
            spot = {**here, **({"place": spot["place"]} if spot and spot["place"] else {})}
        spot["place"] = spot["place"] or "This spot"
        look, k = self.fresh(spot), self.key(spot)
        if look.get("none"):
            return look
        out = {**look, "place": spot["place"], "loop": [q for q in self.hour.get(k, []) if q["at"] != look["at"]]}
        at, kept = self.clock(), self.models.get(k) or {}
        m = kept.get("doc")
        frames = [f for f in m["frames"] if f["at"] >= D.iso(at - dt.timedelta(minutes=30))] if m else []       # an hour that has passed is never handed out
        if frames:
            out["model"], out["snow_ground_pct"] = {"run": m["run"], "frames": frames}, m["snow_ground_pct"]
        if kept.get("hour") != self.half(at) and len(self.want) < 4 and k not in {self.key(w) for w in self.want}:
            self.want.append(spot)
        return out

    def loop(self) -> None:
        back_seat()
        while True:
            self.desk.guard("sky", self.turn)
            time.sleep(self.c["refresh_s"])

    # the connector -----------------------------------------------------------------------------------------------------
    def rpc(self, m: dict) -> dict | None:
        """One message of the Model Context Protocol; None for a notice, which gets no answer."""
        if not isinstance(m, dict) or "id" not in m:
            return None
        say = lambda **r: {"jsonrpc": "2.0", "id": m["id"], **r}
        method, p = m.get("method"), m.get("params") or {}
        if method == "initialize":
            return say(result={"protocolVersion": p.get("protocolVersion") if p.get("protocolVersion") in ("2025-03-26", PROTOCOL, "2025-11-25") else PROTOCOL,
                               "capabilities": {"tools": {}}, "serverInfo": {"name": "bluebird-sky", "title": "Bluebird sky", "version": "1"}})
        if method == "ping":
            return say(result={})
        if method == "tools/list":
            return say(result={"tools": [TOOL]})
        if method != "tools/call":
            return say(error={"code": -32601, "message": "no such method"})
        if p.get("name") != TOOL["name"]:
            return say(error={"code": -32602, "message": "no such tool"})
        ask = p.get("arguments") or {}
        try:
            if ask.get("form") == "radar":
                self.note(radar_asked=D.iso(self.clock()))
                return say(result={"content": [{"type": "text", "text": json.dumps(self.desk.radar(), separators=(",", ":"))}]})
            if ask.get("form") == "layers":
                return say(result={"content": [{"type": "text", "text": json.dumps(self.desk.layers(), separators=(",", ":"))}]})
            if ask.get("form") == "ahead":
                return say(result={"content": [{"type": "text", "text": json.dumps(self.desk.coming(), separators=(",", ":"))}]})
            r = self.answer(ask)
            self.note(**{"app_asked" if ask.get("form") == "picture" else "chat_asked": D.iso(self.clock())})
            text = json.dumps(r if ask.get("form") == "picture" else plain_words(r), separators=(",", ":"))
        except (ValueError, KeyError, TypeError) as e:
            return say(result={"isError": True, "content": [{"type": "text", "text": f"Can't look there: {str(e)[:120]}"}]})
        except Exception as e:  # noqa: BLE001 - a feed that is down is an answer, not a crash
            self.desk.bad("sky", e)
            return say(result={"isError": True, "content": [{"type": "text", "text": "The satellite feed didn't answer. Try again in a few minutes."}]})
        return say(result={"content": [{"type": "text", "text": text}]})

    def may(self, header: str, key: bytes, derive) -> bool:
        """Is this the alerts password? Stretching it takes a tenth of a second or more, so a good one is remembered by its hash."""
        kind, _, word = (header or "").partition(" ")
        if kind.lower() != "bearer" or not 10 <= len(word) <= 200:
            return False
        h = hashlib.sha256(word.encode()).hexdigest()
        if any(hmac.compare_digest(h, x) for x in self.told):
            return True
        if not hmac.compare_digest(derive(word, "sign"), key):
            return False
        self.told = {h}
        return True


def held_mb() -> int:
    """The memory this program holds right now; 0 where the system doesn't say."""
    try:
        return round(int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2**20)
    except (OSError, ValueError, IndexError):
        return 0


def give_back() -> None:
    """Freed memory goes back to the system after each look; left alone, it piles up as threads come and go."""
    try:
        ctypes.CDLL(None).malloc_trim(0)
    except (OSError, AttributeError):
        pass


def back_seat() -> None:
    """This thread, and any it starts, behind the radar's loop (10) and the warnings (0). Linux keeps it per thread, and a
    request's thread ends with the request."""
    try:
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 15)
    except OSError:
        pass


def spot_of(ask: dict) -> dict | None:
    if ask.get("lat") is None or ask.get("lon") is None:
        return None
    lat, lon = float(ask["lat"]), float(ask["lon"])
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("not a place")
    from zoneinfo import ZoneInfo
    tz = str(ask.get("tz") or "America/New_York")[:40]
    ZoneInfo(tz)
    return {"place": str(ask.get("place") or "")[:60], "lat": round(lat, 4), "lon": round(lon, 4), "tz": tz}


def plain_words(r: dict) -> dict:
    """What a conversation gets: the sentences, when the scan was, and the airports, without the picture."""
    out = {"place": r["place"], "seen_at_utc": r["at"], "now": " ".join([r["words"]["line"], *r["words"]["more"]])}
    if r.get("model"):
        out["hrrr_for_the_same_hour"] = " ".join([r["model"]["frames"][0]["words"]["line"], *r["model"]["frames"][0]["words"]["more"]])
    return out


def squeeze(doc, accept: str | None) -> tuple[bytes, bool]:
    b = json.dumps(doc, separators=(",", ":")).encode()
    return (gzip.compress(b, 5), True) if "gzip" in (accept or "") and len(b) > 2000 else (b, False)
