"""Every other failure, and Bluebird's own per-run cap, is left alone. When both lines fail, bb.natens and the named gaps remain."""

from __future__ import annotations

import http.client
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import zlib

from bb import config, net

WAIT_S = 25.0                # longer than the server's own wait and fetch together (config/minute.yaml)
REST_S = 600                 # a second line that did not answer is left alone this long
_rest = [0.0]
SLOW_S, MOST_SLOW = 10.0, 3  # so many failures running that each took this long rest it too; a quick "busy" never does
_slow = [0]
HOSTS = ("ensemble-api.open-meteo.com", "api.open-meteo.com")


def ask(url: str, timeout: float = WAIT_S) -> bytes:
    from bb import minuteserver
    c = config.load("minuteserver")
    host = c.get("host") if c.get("open_meteo") else None
    if time.monotonic() < _rest[0]:
        raise OSError("the second line isn't answering")
    if not host or not os.environ.get("MINUTE_PASSWORD"):
        raise OSError("no second line here")
    # the server takes each signed order once, so the same page asked twice in a second needs its own mark
    body = json.dumps({"url": url, "mark": secrets.token_hex(8)}).encode()
    try:
        began = time.monotonic()
        got = minuteserver.call(host, "/minute/meteo", body, min(timeout, WAIT_S))["body"].encode()
        _slow[0] = 0
        return got
    except urllib.error.HTTPError:            # it answered: this page only
        _slow[0] = _slow[0] + 1 if time.monotonic() - began >= SLOW_S else 0
        if _slow[0] >= MOST_SLOW:
            _slow[0], _rest[0] = 0, time.monotonic() + REST_S
        raise
    except (OSError, http.client.HTTPException, EOFError, zlib.error, ValueError, KeyError, TypeError, AttributeError) as e:
        _rest[0] = time.monotonic() + REST_S
        raise OSError(f"the second line: {type(e).__name__}") from e


def through(first, url: str, *, second=None, timeout: float = WAIT_S) -> bytes:
    """`first()`; when that was refused, the second line; when that fails too, the first refusal."""
    try:
        return first()
    except net.HostDown:
        raise
    except net.Throttled as e:
        if urllib.parse.urlsplit(url).hostname not in HOSTS:
            raise
        try:
            return (second or ask)(url, timeout)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, SystemExit, http.client.HTTPException, EOFError, zlib.error):
            raise e from None


def get(url: str, rng: str | None = None, weight: float = 1.0) -> bytes:
    return through(lambda: net.default().get(url, rng, weight=weight), url)
