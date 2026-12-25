"""Loaded by every Python process inside the sealed test copy (bb.faultlab puts this folder on PYTHONPATH), never by a real run.

Every request bb makes goes through urllib. Here each one is, in order: refused unless it only reads from a weather
source; broken on purpose when a fault covers it; answered from the lab's own saved replies; or fetched and saved.
"""
import email
import fnmatch
import hashlib
import io
import json
import os
import pickle
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.response

LAB = os.environ.get("BB_FAULTLAB")


def install(lab, faults, allow, saved_only):
    real = urllib.request.OpenerDirector.open
    saved = os.path.join(os.environ.get("BB_FAULTLAB_SAVED") or lab, "replies")
    os.makedirs(saved, exist_ok=True)

    def note(what, url):
        with open(os.path.join(lab, "requests.log"), "a") as f:
            f.write(json.dumps([round(time.time(), 1), what, url[:300]]) + "\n")

    def answer(url, code, headers, body):
        msg = email.message_from_string("".join(f"{k}: {v}\n" for k, v in headers))
        if code >= 400:
            raise urllib.error.HTTPError(url, code, "from the lab", msg, io.BytesIO(body))
        r = urllib.response.addinfourl(io.BytesIO(body), msg, url, code)
        r.msg = "OK"
        return r

    def broken(kind, url, timeout):
        if kind.isdigit():
            return answer(url, int(kind), [("Content-Type", "text/html")], b"<html>refused by the lab</html>")
        if kind == "hang":
            time.sleep(min(timeout, 60) if isinstance(timeout, (int, float)) else 60)
            raise urllib.error.URLError(TimeoutError("timed out"))
        if kind == "reset":
            raise urllib.error.URLError(ConnectionResetError(104, "Connection reset by peer"))
        if kind == "html":
            return answer(url, 200, [("Content-Type", "text/html")], b"<html><body>We are down for maintenance.</body></html>")
        if kind == "empty":
            return answer(url, 200, [], b"")
        if kind == "nodata":
            return answer(url, 200, [("Content-Type", "application/json")], b"{}")
        raise ValueError(f"unknown fault {kind}")

    def lab_open(self, fullurl, data=None, timeout=30, *a, **k):
        req = fullurl if isinstance(fullurl, urllib.request.Request) else urllib.request.Request(fullurl, data)
        url, host = req.full_url, (urllib.parse.urlsplit(req.full_url).hostname or "")
        body = data if data is not None else req.data
        if not url.startswith("https://") or body is not None or req.get_method() not in ("GET", "HEAD") \
                or not any(fnmatch.fnmatchcase(host, p) for p in allow):
            note("sealed", url)
            raise urllib.error.URLError("the lab is sealed: " + host)
        for f in faults:
            if any(fnmatch.fnmatchcase(host, p) for p in f["hosts"]) and f.get("has", "") in url:
                note(f["kind"], url)
                return broken(f["kind"], url, timeout)
        key = hashlib.sha256(f"{req.get_method()} {url} {req.get_header('Range')}".encode()).hexdigest()[:40]
        p = os.path.join(saved, key)
        if os.path.exists(p):
            with open(p, "rb") as f:
                code, headers, got = pickle.load(f)      # noqa: S301 - written by this file only
            note("saved", url)
            return answer(url, code, headers, got)
        if any(fnmatch.fnmatchcase(host, q) for q in saved_only):
            note("not asked", url)
            return answer(url, 429, [], b"the lab doesn't ask this source")
        try:
            with real(self, fullurl, data, timeout, *a, **k) as r:
                code, headers, got = r.status, list(r.headers.items()), r.read()
        except urllib.error.HTTPError as e:
            code, headers, got = e.code, list(e.headers.items()), e.read()
            note(f"live {code}", url)
            if code in (429, 407) or code >= 500:
                return answer(url, code, headers, got)     # a passing refusal isn't worth keeping
        else:
            note("live", url)
        with open(f"{p}.{os.getpid()}.{time.monotonic_ns()}", "wb") as f:
            pickle.dump((code, headers, got), f)
        os.replace(f.name, p)
        return answer(url, code, headers, got)

    urllib.request.OpenerDirector.open = lab_open


if LAB:
    with open(os.path.join(LAB, "faults.json")) as _f:
        _c = json.load(_f)
    install(LAB, _c["faults"], _c["allow"], _c["saved_only"])
