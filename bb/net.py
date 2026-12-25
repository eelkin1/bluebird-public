"""Network access for every bb fetcher (named net, not http, so it never shadows the standard library): rate governor, retries, gaps and a per-run cache.

Product Document section 10: "One shared token bucket per host. Open-Meteo calls count with
their weights against a daily budget of 4,000, and the governor honours Retry-After and backs
off. After two 429 responses from a host, the command returns partial data with `gaps`, and
the briefing names the gap. Each run has its own HTTP cache, and writes are atomic." """

from __future__ import annotations

import fnmatch
import hashlib
import http.client
import os
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path

from bb import config, output


class HostNotAllowed(ValueError):
    pass


class Throttled(OSError):
    """The host refused us twice with 429 this run; the caller records a gap."""


class HostDown(Throttled):
    """The host is dropping connections: a request used every retry, so calls to it fail at once for
    `down_for_s`. A Throttled, so callers record a gap or use a backup instead of trying again."""


class BudgetSpent(OSError):
    """The host's weighted per-run cap is used up; the caller records a gap."""


@dataclass
class HostState:
    name: str
    rate: float
    burst: float
    max_concurrent: int
    weight_cap: float | None
    tokens: float = 0.0
    last: float = 0.0
    weight_used: float = 0.0
    n429: int = 0
    throttled: bool = False
    requests: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)
    slots: threading.Semaphore | None = None

    def __post_init__(self):
        self.tokens = self.burst
        self.slots = threading.Semaphore(self.max_concurrent)


def _urlopen(req: urllib.request.Request, timeout: float) -> bytes:
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (hosts from config)
        return resp.read()


def retry_after_s(value: str | None, now: float | None = None) -> float | None:
    """Retry-After as seconds: either a number or an HTTP date."""
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError):
        return None
    return max(0.0, when - (time.time() if now is None else now))


class Session:
    def __init__(self, run_id: str | None = None, cfg: dict | None = None, *, cache_root: Path | None = None,
                 opener=_urlopen, clock=time.monotonic, sleep=time.sleep, rng: random.Random | None = None,
                 use_cache: bool = True):
        self.cfg = cfg or config.load("http")
        self.d = self.cfg["defaults"]
        self.run_id = run_id
        self.opener, self.clock, self.sleep = opener, clock, sleep
        self.rng = rng or random.Random()
        self.hosts: dict[str, HostState] = {}
        self._hosts_lock = threading.Lock()
        self.gap_set: dict[str, str] = {}
        root = cache_root or config.ROOT / self.cfg.get("cache_dir", "out/http-cache")
        self.cache_dir = (root / run_id) if (use_cache and run_id) else None
        self.cache_hits = 0
        self._down: dict[str, float] = {}      # hostname -> wall-clock time it is tried again
        self._bad: dict[str, tuple[float, float]] = {}      # hostname -> (failures since it last answered, when they began)

    # ----- host rules -------------------------------------------------------------------
    def host_rule(self, host: str) -> tuple[str, dict]:
        for name, rule in self.cfg["hosts"].items():
            if any(fnmatch.fnmatchcase(host, pat) for pat in rule["match"]):
                return name, rule
        raise HostNotAllowed(f"host {host!r} is not in config/http.yaml")

    def _state(self, url: str) -> HostState:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https":
            raise HostNotAllowed(f"only https is allowed: {url[:60]}")
        name, rule = self.host_rule(parts.hostname or "")
        if (rule.get("build_only") and os.environ.get("BLUEBIRD_RUN_ID", "").startswith("r")
                and os.environ.get("BLUEBIRD_ROLE") not in rule.get("allow_roles", [])):
            raise HostNotAllowed(f"host {parts.hostname!r} is build-only; not used in runs")
        with self._hosts_lock:
            if name not in self.hosts:
                st = HostState(name, float(rule["rate_per_s"]), float(rule["burst"]),
                               int(rule.get("max_concurrent", 1)), rule.get("weight_cap_per_run"))
                st.last = self.clock()
                self.hosts[name] = st
            return self.hosts[name]

    @property
    def gaps(self) -> list[str]:
        return [f"{h}: {why}" for h, why in sorted(self.gap_set.items())]

    def usage(self) -> dict:
        return {n: {"requests": s.requests, "weight": s.weight_used, "429s": s.n429,
                    "throttled": s.throttled} for n, s in sorted(self.hosts.items())}

    # ----- token bucket -----------------------------------------------------------------
    def _take(self, st: HostState, weight: float) -> None:
        while True:
            with st.lock:
                if st.throttled:
                    raise Throttled(f"{st.name}: throttled earlier this run")
                if st.weight_cap is not None and st.weight_used + weight > st.weight_cap:
                    self.gap_set.setdefault(st.name, f"per-run budget of {st.weight_cap} spent")
                    raise BudgetSpent(f"{st.name}: per-run budget of {st.weight_cap} spent")
                now = self.clock()
                st.tokens = min(st.burst, st.tokens + (now - st.last) * st.rate)
                st.last = now
                need = min(weight, st.burst)
                if st.tokens >= need:
                    st.tokens -= need
                    st.weight_used += weight
                    st.requests += 1
                    return
                wait = (need - st.tokens) / st.rate
            self.sleep(wait)

    # ----- hosts that are down ----------------------------------------------------------
    def _down_marker(self, host: str) -> Path | None:
        return None if self.cache_dir is None else self.cache_dir / f"down-{host}"

    def _check_down(self, host: str) -> None:
        until = self._down.get(host, 0.0)
        marker = self._down_marker(host)
        if marker is not None and marker.exists():
            try:
                until = max(until, float(marker.read_text()))
            except (OSError, ValueError):
                pass
        if until > time.time():
            self.gap_set.setdefault(host, "not answering")
            raise HostDown(f"{host}: not answering; not tried again yet")

    def _mark_down(self, host: str, seconds: float) -> None:
        self._down[host] = until = time.time() + seconds
        self.gap_set.setdefault(host, "not answering")
        marker = self._down_marker(host)
        if marker is not None:
            output.atomic_write(marker, f"{until:.0f}".encode())

    def _patience(self, timeout: float) -> float:
        """With several hosts already silent the trouble is likely the network's: the rest get a short wait each."""
        return min(timeout, float(self.d["short_timeout_s"])) if self._many_down() else timeout

    def _many_down(self) -> bool:
        return sum(until > time.time() for until in list(self._down.values())) >= int(self.d["short_after_hosts"])

    def _failed(self, host: str, weight: float) -> bool:
        """Count a failed try"""
        alone = not self._many_down()           # with the network itself bad, one silent wait is enough to move on
        if not alone and weight > 1:
            self._bad.pop(host, None)
            self._mark_down(host, float(self.d["down_many_for_s"]))
            return True
        with self._hosts_lock:
            n, since = self._bad.get(host, (0.0, self.clock()))
            self._bad[host] = n + weight, since
            if n + weight < float(self.d["down_after_tries"]) or self.clock() - since < float(self.d["down_after_s"]):
                return False
            self._bad.pop(host)
        many = 0.0 if alone else float(self.d["down_many_for_s"])
        self._mark_down(host, max(many, float(self.host_rule(host)[1].get("down_for_s") or self.d["down_for_s"])))
        return True

    # ----- cache ------------------------------------------------------------------------
    def _cache_path(self, method: str, url: str, range_header: str | None, body: bytes | None) -> Path | None:
        if self.cache_dir is None:
            return None
        h = hashlib.sha256()
        for part in (method, url, range_header or "", body or b""):
            h.update(part.encode() if isinstance(part, str) else part)
            h.update(b"\0")
        return self.cache_dir / h.hexdigest()[:32]

    # ----- requests ---------------------------------------------------------------------
    def get(self, url: str, range_header: str | None = None, *, weight: float = 1.0,
            timeout: float | None = None, cache: bool = True, even_if_down: bool = False) -> bytes:
        return self.request("GET", url, range_header=range_header, weight=weight, timeout=timeout, cache=cache,
                            even_if_down=even_if_down)

    def post_form(self, url: str, fields: dict, *, weight: float = 1.0, timeout: float | None = None) -> bytes:
        """Form-encoded POST (Synoptic: the proxy adds the token to the body; never pass one)."""
        if any(k.lower() == "token" for k in fields):
            raise ValueError("never put a token in a request; the environment adds it")
        body = urllib.parse.urlencode(fields).encode()
        return self.request("POST", url, body=body, weight=weight, timeout=timeout,
                            headers={"Content-Type": "application/x-www-form-urlencoded"})

    def request(self, method: str, url: str, **kw) -> bytes:
        """One governed request. When the host is down and config names a second server for the same files, that one is asked."""
        try:
            return self._request(method, url, **kw)
        except (HostDown, urllib.error.HTTPError, OSError) as exc:
            if isinstance(exc, urllib.error.HTTPError) and exc.code < 500:
                raise
            parts = urllib.parse.urlsplit(url)
            base = (self.cfg.get("mirrors") or {}).get(parts.hostname or "")
            if not base or method != "GET":
                raise
            try:
                return self._request(method, base + parts.path, **kw)
            except urllib.error.HTTPError as other:
                if other.code == 403:         # how NOMADS says "no such file"
                    raise urllib.error.HTTPError(url, 404, "not on the second server", other.headers, None) from exc
                raise

    def _request(self, method: str, url: str, *, range_header: str | None = None, body: bytes | None = None,
                weight: float = 1.0, timeout: float | None = None, headers: dict | None = None,
                cache: bool = True, even_if_down: bool = False) -> bytes:
        st = self._state(url)
        cpath = self._cache_path(method, url, range_header, body) if cache else None
        if cpath is not None and cpath.exists():
            self.cache_hits += 1
            return cpath.read_bytes()
        host = urllib.parse.urlsplit(url).hostname or ""
        down_for = self.host_rule(host)[1].get("down_for_s")
        if not even_if_down:
            self._check_down(host)
        hdrs = {"User-Agent": self.cfg.get("user_agent", "Bluebird/0.1")}
        if range_header:
            hdrs["Range"] = range_header
        hdrs.update(headers or {})
        retries = int(self.d["retries"])
        attempt = 0
        while True:
            self._take(st, weight)
            req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
            try:
                with st.slots:
                    data = self.opener(req, self._patience(float(timeout or self.d["timeout_s"])))
            except urllib.error.HTTPError as exc:
                ra = retry_after_s(exc.headers.get("Retry-After") if exc.headers else None)
                if exc.code == 429:
                    with st.lock:
                        st.n429 += 1
                        if st.n429 >= int(self.d["throttle_after_429"]):
                            st.throttled = True
                            self.gap_set[st.name] = f"HTTP 429 x{st.n429}; partial data"
                    if st.throttled:
                        raise Throttled(f"{st.name}: HTTP 429 twice this run") from exc
                    self.sleep(min(ra if ra is not None else self._backoff(attempt), float(self.d["retry_after_max_s"])))
                    attempt += 1
                    continue
                if exc.code >= 500 and not even_if_down and self._failed(host, 1):
                    raise HostDown(f"{st.name}: HTTP {exc.code}, again and again") from exc
                if exc.code < 500:
                    self._bad.pop(host, None)         # a "no such file" is an answer
                if exc.code >= 500 and attempt < retries:
                    wait = ra if (exc.code == 503 and ra is not None) else self._backoff(attempt)
                    self.sleep(min(wait, float(self.d["retry_after_max_s"])))
                    attempt += 1
                    continue
                raise
            except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead) as exc:
                silent = isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError)
                if not even_if_down and self._failed(host, float(self.d["timeout_counts"]) if silent else 1):
                    raise HostDown(f"{st.name}: {exc}") from exc
                if attempt < retries:
                    self.sleep(self._backoff(attempt))
                    attempt += 1
                    continue
                if down_for:
                    self._mark_down(host, float(down_for))
                    raise HostDown(f"{st.name}: {exc}") from exc
                raise OSError(f"{st.name}: {exc}") from exc
            self._bad.pop(host, None)
            if cpath is not None:
                output.atomic_write(cpath, data)
            return data

    def _backoff(self, attempt: int) -> float:
        base = float(self.d["backoff_base_s"]) * (2 ** attempt)
        return min(float(self.d["backoff_max_s"]), base * (0.5 + self.rng.random()))


_default: Session | None = None
_default_lock = threading.Lock()


def default() -> Session:
    """The process-wide session; it caches under the run id from BLUEBIRD_RUN_ID if set."""
    global _default
    with _default_lock:
        if _default is None:
            import os
            rid = os.environ.get("BLUEBIRD_RUN_ID")
            _default = Session(rid)
        return _default


def insist(url: str, range_header: str | None = None) -> bytes:
    """A governed GET that tries even a host marked down: for a caller with no backup that spaces out its own
    retries (K-ville's warnings, `gracerun.patient`), so the block never eats them."""
    return default().get(url, range_header, even_if_down=True)


def reset_default(session: Session | None = None) -> None:
    global _default
    with _default_lock:
        _default = session
