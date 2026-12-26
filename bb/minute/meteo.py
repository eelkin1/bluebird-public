"""Only Open-Meteo's forecast pages, only signed callers, and at most `calls_day` calls, `weight_day` by Open-Meteo's own count and `mb_day` sent a UTC day: far under the
free allowance and the machine's free traffic. A refusal here is final for that call."""

from __future__ import annotations

import datetime as dt
import threading
import time
import urllib.parse
import urllib.request

HOSTS = {"ensemble-api.open-meteo.com": ("/v1/ensemble", "/data/"), "api.open-meteo.com": ("/v1/forecast", "/data/")}
AGENT = "Bluebird/0.1 (personal weather desk; non-commercial)"


def allowed(url: str) -> bool:
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return (u.scheme == "https" and u.netloc in HOSTS and url.isascii() and url.isprintable() and " " not in url
            and ".." not in u.path and "%" not in u.path and "\\" not in u.path
            and any(u.path == p or (p.endswith("/") and u.path.startswith(p)) for p in HOSTS[u.netloc]))


def weight(url: str, members: dict) -> float:
    """What Open-Meteo counts one page as: places x (days / 14, at least 1) x (variables x members / 10, at least 1). Its small run
    files count as one. An ensemble not in `members`, or a number that can't be read, counts as the largest."""
    u = urllib.parse.urlsplit(url)
    if u.path.startswith("/data/"):
        return 1.0
    q = {k: v for k, v in urllib.parse.parse_qsl(u.query)}
    many = lambda k: len([x for x in q.get(k, "").split(",") if x])
    days = sum(int(q[k]) if q.get(k, "").isdigit() else 0 for k in ("forecast_days", "past_days")) or 16
    most = max(members.values())
    models = [x for x in q.get("models", "").split(",") if x] or [""]
    each = sum(members.get(m, most) for m in models) if u.netloc.startswith("ensemble") else len(models)
    wanted = max(1, many("hourly") + many("daily") + many("current") + many("minutely_15"))
    return max(1, many("latitude")) * max(1.0, days / 14) * max(1.0, wanted * each / 10)


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                        # a redirect is an error: nobody is led anywhere else


def fetch(url: str, most: int, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    b, end = b"", time.monotonic() + timeout          # `timeout` is for the whole answer, not for each piece
    with urllib.request.build_opener(_Stay).open(req, timeout=timeout) as r:
        while part := r.read1(65536):
            b += part
            if len(b) > most:
                raise OSError("answer too big")
            if time.monotonic() > end:
                raise OSError("too slow")
        if r.length:
            raise OSError("answer cut short")
    return b


def _held() -> int:
    from bb.minute.skyserve import held_mb
    return held_mb()


class Meteo:
    def __init__(self, c: dict, get=fetch, held=None, today=lambda: dt.datetime.now(dt.timezone.utc).date().isoformat()):
        self.c, self.get, self.today = c, get, today
        self.held = held or _held
        self.lock, self.day, self.calls, self.sent = threading.Lock(), "", 0, 0
        self.weighed = 0.0
        self.slots, self.line = threading.Semaphore(int(c["at_once"])), threading.Semaphore(int(c["at_once"]) + int(c["waiting"]))

    def _roll(self) -> None:
        if self.day != self.today():
            self.day, self.calls, self.sent, self.weighed = self.today(), 0, 0, 0.0

    def serve(self, q: dict, send) -> None:
        """Fetch and send one answer. `send(doc)` returns the bytes sent. The slot is held until it is gone, so the memory in use
        is bounded; the thread runs behind the radar and the warnings, and above `most_held_mb` the answer is no: alerts first."""
        from bb.minute.skyserve import back_seat, give_back
        url = q["url"]
        if not isinstance(url, str) or not allowed(url):
            raise ValueError("not a page this server fetches")
        back_seat()
        if not self.line.acquire(blocking=False):
            raise OSError("busy")
        try:
            self._turn(url, send)
        finally:
            self.line.release()
            give_back()

    def _turn(self, url: str, send) -> None:
        if not self.slots.acquire(timeout=float(self.c["wait_s"])):
            raise OSError("busy")
        try:
            if self.held() > float(self.c["most_held_mb"]):
                raise OSError("short of memory: the alerts come first")
            w = weight(url, self.c["members"])
            with self.lock:
                self._roll()
                if self.calls >= int(self.c["calls_day"]) or self.weighed + w > float(self.c["weight_day"]) or self.sent >= float(self.c["mb_day"]) * 1e6:
                    raise OSError("today's share is used up")
                self.calls += 1
                self.weighed += w
            sent = send({"body": self.get(url, int(float(self.c["most_mb"]) * 1e6), float(self.c["timeout_s"])).decode()})
            with self.lock:
                self.sent += sent
        finally:
            self.slots.release()

    def used(self) -> dict:
        with self.lock:
            self._roll()
            return {"day": self.day, "calls": self.calls, "sent_mb": round(self.sent / 1e6, 2), "weight": round(self.weighed)}
