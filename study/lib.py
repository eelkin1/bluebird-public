"""Shared by every part of the study: where files live, the settings, and polite downloads."""
import base64
import http.client
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [p for p in (str(HERE), str(ROOT)) if p not in sys.path]
DATA = Path(os.environ.get("STUDY_DATA", HERE / "data"))
CFG = yaml.safe_load((HERE / "settings.yaml").read_text(encoding="utf-8"))
UTC = timezone.utc


def read(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def write(p: Path, d) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    q = p.with_name(p.name + ".part")
    q.write_text(d if isinstance(d, str) else json.dumps(d, indent=1), encoding="utf-8", newline="\n")
    q.replace(p)


def plan() -> dict:
    return read(HERE / "plan.json")


def pages(stage: int | None = None) -> list[dict]:
    """The plan's pages in running order; with a stage, the ones that stage asks about."""
    return [p for p in plan()["pages"] if stage is None or stage in p["stages"]]


def when(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y%m%dT%H%M").replace(tzinfo=UTC)


LOCAL = threading.local()


def _ask(u: str, method: str, headers: dict):
    """One request over a connection this thread keeps open: thousands of small pieces come from the same few archives."""
    s = urllib.parse.urlsplit(u)
    kept = LOCAL.__dict__.setdefault("kept", {})
    c = kept.pop(s.netloc, None)
    if c is None:
        px = urllib.request.getproxies().get("https")
        if px and not urllib.request.proxy_bypass(s.netloc):
            p = urllib.parse.urlsplit(px)
            c = http.client.HTTPSConnection(p.hostname, p.port or 80, timeout=60)
            auth = {"Proxy-Authorization": "Basic " + base64.b64encode(f"{urllib.parse.unquote(p.username)}:{urllib.parse.unquote(p.password or '')}".encode()).decode()} if p.username else {}
            c.set_tunnel(s.netloc, 443, auth)
        else:
            c = http.client.HTTPSConnection(s.netloc, timeout=60)
    c.request(method, s.path + ("?" + s.query if s.query else ""), headers=headers)
    r = c.getresponse()
    body = r.read()
    if r.will_close:
        c.close()
    else:
        kept[s.netloc] = c
    if r.status not in (200, 206):
        raise urllib.error.HTTPError(u, r.status, r.reason, r.headers, None)
    return r.headers if method == "HEAD" else body


def get(u: str, rng: str | None = None, method: str = "GET", tries: int = 6):
    """One download, retried; Iowa State's free server gets at most one request every 1.3 seconds."""
    err: Exception = OSError(u)
    for k in range(tries):
        if "iastate" in u:
            time.sleep(1.3)
        try:
            h = {"User-Agent": "weather-study", "Accept-Encoding": "identity", **({"Range": rng} if rng else {})}
            return _ask(u, method, h)
        except Exception as e:  # noqa: BLE001 - retried, then raised
            err = e
            code = getattr(e, "code", 0)
            if code in (403, 404):
                break
            time.sleep(6 * (k + 1) if code == 429 else 0.7 * (k + 1))
    raise err


def posted(u: str) -> datetime:
    """When the archive received the file: the proof that it was out by the page's cut-off."""
    return datetime.strptime(get(u, method="HEAD")["Last-Modified"], "%a, %d %b %Y %H:%M:%S GMT").replace(tzinfo=UTC)


def ec_posted(d, f: int) -> datetime:
    """The European run's file went out to two public mirrors: it was out once the first had it (the second copied it hours late in 2024-25)."""
    tail = f"{d:%Y%m%d}/00z/ifs/0p25/enfo/{d:%Y%m%d}000000-{f}h-enfo-ef.grib2"
    out = []
    for base in ("https://storage.googleapis.com/ecmwf-open-data", "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com"):
        try:
            out.append(posted(f"{base}/{tail}"))
        except Exception:  # noqa: BLE001 - the other mirror decides
            continue
    return min(out)
