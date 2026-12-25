"""What happened, from the airports' own reports and the Weather Service's snowfall analysis. Refuses to run until every answer is locked."""
import csv
import hashlib
import io
import json
import math
import re
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta
from urllib.parse import urlencode

from lib import CFG, DATA, UTC, get, read, write
from places import PLACES

from bb.humanrecord import extremes, six

ASOS = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
LOCK = DATA / "lock.json"
HELD: dict = {}


def digest() -> dict[str, str]:
    files = [f for d in ("answers", "keys", "pages", "memory", "table") for f in sorted((DATA / d).rglob("*")) if f.is_file() and f.suffix != ".part"]
    return {f.relative_to(DATA).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest() for f in files}


def lock() -> str:
    """Freezes every answer. From here no forecast can be added or changed."""
    if LOCK.exists():
        raise SystemExit("The answers are already locked.")
    files = digest()
    code = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    write(LOCK, {"locked": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}", "code": code, "files": files})
    return code


def check_lock() -> dict:
    if not LOCK.exists():
        raise SystemExit("Lock the answers first: uv run --frozen study/study.py lock")
    L = read(LOCK)
    now = digest()
    odd = [k for k in {*L["files"], *now} if L["files"].get(k) != now.get(k)]
    if odd:
        raise SystemExit(f"{len(odd)} files changed after they were locked, such as {odd[:3]}. Say so in the report.")
    return L


def num(v):
    return None if v in (None, "", "M") else 0.0 if v == "T" else float(v)


COVER = {"CLR": 0, "SKC": 0, "FEW": .2, "SCT": .45, "BKN": .75, "OVC": 1, "VV": 1}


def sky(metar) -> float | None:
    """The part of the sky a report says is covered, by its cloudiest layer."""
    c = re.findall(r"\b(CLR|SKC|FEW|SCT|BKN|OVC|VV)(?:\d{3}|\b)", (metar or "").split(" RMK")[0])
    return max((COVER[x] for x in c), default=None)


def airport(st) -> list[dict]:
    """Every report of one airport over the study's year, asked for once and kept."""
    if st in HELD:
        return HELD[st]
    f = DATA / "airports" / f"{st}.csv"
    if not f.exists():
        q = urlencode([("station", st), *[("data", x) for x in ("tmpf", "dwpf", "p01i", "drct", "sknt", "gust", "metar")], ("sts", CFG["winter"]["first"] + "T00:00Z"), ("ets", "2026-12-26T00:00Z"),
                       ("tz", "Etc/UTC"), ("format", "onlycomma"), ("missing", "M"), ("trace", "T"), ("report_type", "3"), ("report_type", "4")])
        got = get(f"{ASOS}?{q}").decode("utf-8", "replace")
        if got.count("\n") < 7000:
            raise OSError(f"{st}: only {got.count(chr(10))} reports came back")
        write(f, got)
    out = []
    for r in csv.DictReader(io.StringIO(f.read_text(encoding="utf-8"))):
        out.append({"t": datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC), "f": num(r["tmpf"]), "td": num(r["dwpf"]), "p": num(r["p01i"]), "dir": num(r["drct"]), "s": num(r["sknt"]), "g": num(r["gust"]), "sky": sky(r["metar"]), **six(r["metar"])})
    HELD[st] = sorted(out, key=lambda r: r["t"])
    return HELD[st]


def between(R, a, b):
    k = lambda r: r["t"]  # noqa: E731
    return R[bisect_left(R, a, key=k):bisect_right(R, b, key=k)]


def rain(rows, a, b):
    """The gauge's total: the fullest report of each clock hour (a routine report at 12:51 closes the hour to 13:00)."""
    by = {}
    for r in rows:
        e = (r["t"] + timedelta(minutes=9)).replace(minute=0)
        if r["t"].minute < 51:
            e += timedelta(hours=1)
        if a < e <= b and r["p"] is not None:
            by[e] = max(by.get(e, 0.0), r["p"])
    return None if len(by) < .85 * (b - a).total_seconds() / 3600 else round(sum(by.values()), 3)


def happened(kind, R, a, b):
    """The airport's rain in inches, or its high or low in F, over the window; None when too many reports are missing."""
    rows = between(R, a - timedelta(hours=1), b + timedelta(hours=1))
    if kind in ("rain", "heavy"):
        return rain(rows, a, b)
    v = extremes(rows, a, b, "temp_max" if kind == "high" else "temp_min", .85)
    return None if v is None else float(math.floor(v + .5))


def fetch():
    """Every airport's year of reports, after the lock."""
    check_lock()
    bad = 0
    for n, p in enumerate(PLACES, 1):
        try:
            print(f"{n}/{len(PLACES)} {p[1]}: {len(airport(p[0]))} reports", flush=True)
        except Exception as e:  # noqa: BLE001 - the server was busy; running it again picks it up
            bad += 1
            print(f"{n}/{len(PLACES)} {p[1]} not yet: {type(e).__name__} {str(e)[:120]}", flush=True)
    return bad
