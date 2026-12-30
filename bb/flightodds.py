"""Three free sources: the government's record of every US airline flight (BTS), the National Blend's station bulletins, and the FAA's live list
of airport delays. A model fitted off-line (reports/flightodds/) learned what happened to millions of flights given the Blend forecast
that stood 2 hours to a week before each; this side reads today's Blend for both airports and for the airline's other airports, builds the same
inputs and walks the same trees. Beyond the Blend's reach the answer is the flight's usual chance for the time of year.

What each number is a chance of: `late60` is landing an hour or more after schedule, or being cancelled or diverted; `late30` and `late120` the
same for half an hour and two hours; `cancel` is cancelled or diverted. `usual` is the same flight with no forecast.
Not in it: the plane's own whereabouts, crews, repairs, and anything the FAA says today, which is shown beside it (`faa`).
"""

from __future__ import annotations

import gzip
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, net

UTC = timezone.utc
NAN = float("nan")
TARGETS = ("late30", "late60", "late120", "cancel")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
TRAIL = "ops/runs/dashboard/flightodds.json"


class NoOdds(Exception):
    """"""


def cfg() -> dict:
    return config.load("flightodds")


@lru_cache(maxsize=4)
def _load(path: str) -> dict:
    return json.loads(gzip.decompress((config.ROOT / path).read_bytes()))


def model() -> dict:
    return _load(cfg()["model"])


def history() -> dict:
    return _load(cfg()["history"])


# ----- the forest ---------------------------------------------------------------------------------------------------------------
def _leaf(tree: list, x: list[float], part: list[float] | None = None, group: list[int] | None = None) -> float:
    """One tree: [feature, threshold, missing goes left, left, right, value]; a child below zero is leaf -(i+1).
    `part` collects how far each split moved the answer, by the group its input belongs to."""
    feat, thr, nleft, left, right, val, leaves = tree
    i = 0
    while True:
        v = x[feat[i]]
        go = left[i] if (nleft[i] if v != v else v <= thr[i]) else right[i]
        if part is not None:
            part[group[feat[i]]] += (leaves[-go - 1] if go < 0 else val[go]) - val[i]
        if go < 0:
            return leaves[-go - 1]
        i = go


def _sig(z: float) -> float:
    return 1 / (1 + math.exp(-z))


def predict(which: str, feats: dict) -> tuple[dict, dict]:
    """({late30..cancel}, {group: how many points of late60 it adds}) from one set of inputs. `which` is S, E or H."""
    m = model()[which]
    x = [float(feats.get(f, NAN)) for f in m["features"]]
    x = [NAN if v is None else v for v in x]
    out, moved = {}, {}
    for t in TARGETS:
        part = [0.0] * len(m["groups"])
        z = sum(_leaf(tr, x, part, m["group_of"]) for tr in m["trees"][t]) + m["base"][t]
        a, b = m["scale"][t]
        out[t] = _sig(a + b * z)
        if t == "late60":
            tot = sum(part)
            moved = {g: (out[t] - _sig(a + b * (z - part[i]))) if tot else 0.0 for i, g in enumerate(m["groups"])}
    # nested by meaning, so nested in number: two hours late is also an hour late
    out["late120"] = max(out["late120"], out["cancel"])
    out["late60"] = max(out["late60"], out["late120"])
    out["late30"] = max(out["late30"], out["late60"])
    return out, moved


# ----- history ------------------------------------------------------------------------------------------------------------------
Y = ("y30", "y60", "yc")


def _rates(table: str, key: str, prior: dict, k: float) -> tuple[dict, float]:
    row = history()["tables"][table].get(key) or [0, 0, 0, 0]
    n = row[0]
    return {y: (row[1 + i] + k * prior[y]) / (n + k) for i, y in enumerate(Y)}, n


def _hol(d: date) -> float:
    def nth(y, m, wd, n):
        f = date(y, m, 1)
        return f + timedelta((wd - f.weekday()) % 7 + 7 * (n - 1))
    hs = []
    for y in (d.year - 1, d.year, d.year + 1):
        may = date(y, 5, 31)
        hs += [date(y, 1, 1), nth(y, 1, 0, 3), nth(y, 2, 0, 3), may - timedelta(may.weekday()), date(y, 6, 19), date(y, 7, 4), nth(y, 9, 0, 1), nth(y, 10, 0, 2),
               nth(y, 11, 3, 4), date(y, 12, 25)]
    hs.sort()
    after = next(h for h in hs if h >= d)
    before = [h for h in hs if h < d][-1]
    off = (d - after).days if (after - d).days < (d - before).days else (d - before).days
    return float(max(-8, min(8, off)))


def operator(airline: str, number: str, o: str, d: str) -> str:
    """The airline that flies it: a flight sold by one airline can be flown, and counted by the government, as its regional partner."""
    tables = history()["tables"]["flight"]
    if f"{airline}|{number}|{o}|{d}" in tables or not number:
        return airline
    others = [a for a in history()["share"] if f"{a}|{number}|{o}|{d}" in tables and a in history()["regional"]]
    return others[0] if len(others) == 1 else airline


def past(airline: str, number: str, o: str, d: str, dep: datetime, arr: datetime, miles: float | None = None) -> dict:
    """The history inputs, the same as the fit's (reports/flightodds/rows1.py): rates pulled toward a broader rate when flights are few."""
    base = {"y30": .16, "y60": .095, "yc": .016}
    out: dict = {}

    def put(name, r):
        out.update({f"h_{name}_{y}": r[y] for y in Y})
        return r
    ro = put("o", _rates("origin", o, base, 200)[0])
    rd = put("d", _rates("dest", d, base, 200)[0])
    ra = put("a", _rates("airline", airline, base, 200)[0])
    put("ao", _rates("airline_origin", f"{airline}|{o}", ra, 150)[0])
    oh = put("oh", _rates("origin_hour", f"{o}|{dep.hour}", ro, 100)[0])
    put("dh", _rates("dest_hour", f"{d}|{arr.hour}", rd, 100)[0])
    rt = put("r", _rates("route", f"{o}|{d}", oh, 150)[0])
    rf, n = _rates("flight", f"{airline}|{number}|{o}|{d}", rt, 60)
    put("f", rf)
    f = history()["tables"]["first"].get(f"{airline}|{o}|{dep.hour}") or [0, 0]
    out |= {"h_f_n": n, "h_first": (f[1] + 20 * .2) / (f[0] + 20)}
    for nm, k in (("o", o), ("d", d)):
        s = history()["tables"][f"month_{nm}"].get(f"{k}|{dep.month}") or [0, 0]
        out[f"h_sm_{nm}"] = (s[1] + 300 * out[f"h_{nm}_y60"]) / (s[0] + 300)
    route = history()["tables"]["route"].get(f"{o}|{d}")
    out |= {"dh": dep.hour, "ah": arr.hour, "dow": dep.weekday(), "doy": dep.timetuple().tm_yday, "hol": _hol(dep.date()),
            "dist": miles if miles is not None else route[4] if route else NAN}
    return out


# ----- the Blend's bulletins ------------------------------------------------------------------------------------------------------
_HEAD = re.compile(r"^\s*(\S+)\s+NBM\s+(?:V\S+\s+)?NB[A-Z]\s+GUIDANCE\s+(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{2})00 UTC")
PF = ("tmp", "wsp", "gst", "cig", "vis", "sky", "ifc", "ifv", "t03", "pzr", "psn", "p06", "q06", "s06", "i06", "wdr")
EF = ("tmp", "wsp", "gst", "sky", "t12", "pzr", "psn", "p12", "q12", "s12", "i12")


def read_bulletin(text: str, stations: set[str], which: str) -> tuple[datetime, dict[str, list[dict]]]:
    """(run time, {station: [{element: value} per step]}). Step 0 is the 3-hour (S) or 12-hour (E) block that holds the run, as in the fit.
    Values stay in the bulletin's units; each is three characters wide, right-aligned under its forecast hour ("35-88-88")."""
    want, dt, n = (PF, 3, 26) if which == "S" else (EF, 12, 17)
    out, run, cur, ends = {}, None, None, []
    for ln in text.splitlines():
        h = _HEAD.match(ln) if " GUIDANCE " in ln else None
        if h:
            cur, ends = h.group(1) if h.group(1) in stations else None, []
            if cur:
                run = datetime(int(h.group(4)), int(h.group(2)), int(h.group(3)), int(h.group(5)), tzinfo=UTC)
                out[cur] = [dict() for _ in range(n)]
            continue
        if cur is None or len(ln) < 5:
            continue
        name = ln[:5].strip()
        if name == "FHR":
            r = run.timestamp() / 3600
            ends = [(m.end(), int(math.floor((r + int(m.group())) / dt) - math.floor(r / dt)), (r + int(m.group())) % dt == 0) for m in re.finditer(r"\d+", ln[5:].replace("|", " "))]
            continue
        f = next((x for x in want if x.upper() == name), None)
        if not f or not ends:
            continue
        body = ln[5:].replace("|", " ")
        for end, s, whole in ends:
            tok = body[max(0, end - 3):end].strip()
            if whole and 0 <= s < n and re.fullmatch(r"-?\d+", tok) and tok != "-99":
                v = float(tok)
                out[cur][s][f] = 400.0 if f == "cig" and v < 0 else v * 10 if f == "wdr" else v         # wind direction comes in tens of degrees
    for steps in out.values():
        if which == "S":            # 6-hour amounts end at 00, 06, 12, 18Z: the 3-hour block before belongs to the same six hours
            for f in ("p06", "q06", "s06", "i06"):
                for i in range(n - 1):
                    if f not in steps[i] and f in steps[i + 1]:
                        steps[i][f] = steps[i + 1][f]
    if run is None:
        raise ValueError("no such station in the bulletin")
    return run, out


class Blend:
    """The newest S and E bulletins, fetched once for a run and cut down to the airports that count."""

    def __init__(self, now: datetime, session=None, texts: dict | None = None):
        self.now, self.session, self.texts, self._got = now, session or net.default(), texts, {}

    def _text(self, which: str) -> str | None:
        if self.texts is not None:
            return self.texts.get(which)
        c = cfg()
        t = self.now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        for back in range(1, int(c["max_back_h"]) + 1):
            cyc = t - timedelta(hours=back)
            try:
                return self.session.get(f"{c['bucket']}/blend.{cyc:%Y%m%d}/{cyc:%H}/text/{c['products'][which]}.t{cyc:%H}z", cache=False).decode("utf-8", "replace")
            except OSError:          # not out yet, or refused: the hour before
                continue
        return None

    def get(self, which: str, also: set[str] = frozenset()) -> tuple[datetime, dict] | None:
        want = {f"K{a}" for a in (*history()["airports"], *also)}
        if which not in self._got:
            self._raw = getattr(self, "_raw", {})
            self._raw[which] = self._text(which)
            self._got[which] = {}
        raw = self._raw[which]
        if raw is None:
            return None
        k = frozenset(want)
        if k not in self._got[which]:
            self._got[which][k] = read_bulletin(raw, want, which)
        return self._got[which][k]


def _mean(xs: list[float]) -> float:
    xs = [x for x in xs if x == x]
    return sum(xs) / len(xs) if xs else NAN


NET = {"S": ("gst", "ifc", "ifv", "t03", "s06", "pzr", "q06"), "E": ("gst", "t12", "s12", "q12", "pzr")}
WORST = {"S": (("gst", max), ("ifc", max), ("ifv", max), ("t03", max), ("pzr", max), ("cig", min), ("vis", min), ("s06", sum), ("q06", sum), ("i06", sum)),
         "E": (("gst", max), ("s12", sum), ("q12", sum), ("t12", max), ("i12", sum))}


def weather(which: str, run: datetime, steps: dict[str, list[dict]], airline: str, o: str, d: str, dep: datetime, arr: datetime) -> dict:
    """The forecast inputs, the same as the fit's (reports/flightodds/rows2.py)."""
    dt, F = (3, PF) if which == "S" else (12, EF)
    r = run.timestamp() / 3600
    base = math.floor(r / dt)

    def step(t: datetime) -> int:
        h = t.timestamp() / 3600
        return (round(h / dt) if which == "S" else math.ceil(h / dt)) - base

    def at(a: str, s: int) -> dict:
        row = steps.get(f"K{a}")
        return row[s] if row and 0 <= s < len(row) else {}
    out = {"lead": dep.timestamp() / 3600 - r}
    around, before = (range(-4, 2), range(-3, 1)) if which == "S" else (range(-1, 1), range(-1, 1))
    for e, a, t in (("o", o, dep), ("d", d, arr)):
        s = step(t)
        if "tmp" not in at(a, s):
            raise NoOdds(f"the forecast has no numbers for {a} at that time")
        out |= {f"{e}_{f}": at(a, s).get(f, NAN) for f in F}
        for f, fn in WORST[which]:
            xs = [v for x in around if (v := at(a, s + x).get(f)) is not None]
            out[f"{e}w_{f}"] = fn(xs) if xs else (0.0 if fn is sum else NAN)
    s, share = step(dep), history()["share"].get(airline) or {}
    ports = history()["airports"]
    for nm, w in (("al", share), ("us", {a: 1 / len(ports) for a in ports})):
        for f in NET[which]:
            vals = []
            for x in before:
                got = [(w.get(a, 0), v - 20 if f == "gst" and v > 20 else 0.0 if f == "gst" else v) for a in ports if (v := at(a, s + x).get(f)) is not None]
                den = sum(g[0] for g in got)
                vals.append(sum(g[0] * g[1] for g in got) / den if den > .6 else NAN)
            out[f"{nm}_{f}"] = _mean(vals)
    return out


# ----- one flight -----------------------------------------------------------------------------------------------------------------
def _r(p: dict) -> dict:
    return {k: round(v, 3) for k, v in p.items()}


def word(p: float, usual: float) -> str:
    c = cfg()
    if abs(p - usual) < float(c["same_points"]):
        return "about the usual"
    w = c["far_words"]
    x = p / usual if usual else 1.0
    return "much higher than usual" if x >= w["much"] else "higher than usual" if x >= w["higher"] else "lower than usual" if x <= w["lower"] else "about the usual"


def drivers(which: str, f: dict) -> list[dict]:
    """[{at: "from"|"to", say}]: what the forecast holds at each airport around the flight that slows airports down."""
    from bb import units
    n, out = cfg()["notable"], []

    def big(k):
        v = f.get(k, NAN)
        return None if v != v else v
    for e, role in (("o", "from"), ("d", "to")):
        say = []
        g = big(f"{e}w_gst")
        if g is not None and g >= n["gst"]:
            say.append(f"gusts up to {units.render(units.to_si(g, 'knot', 'speed'), 'speed', 0)}")
        low = big(f"{e}w_ifc") if which == "S" else None
        if low is not None and low >= n["ifc"]:
            say.append(f"a {low:.0f}% chance of low cloud")
        fog = big(f"{e}w_ifv") if which == "S" else None
        if fog is not None and fog >= n["ifv"]:
            say.append(f"a {fog:.0f}% chance of poor visibility")
        t = big(f"{e}w_t03" if which == "S" else f"{e}w_t12")
        if t is not None and t >= n["t03"]:
            say.append(f"a {t:.0f}% chance of thunderstorms")
        sn = big(f"{e}w_s06" if which == "S" else f"{e}w_s12")
        if sn is not None and sn >= n["snow"]:
            say.append("snow")
        z = big(f"{e}w_pzr" if which == "S" else f"{e}_pzr")
        wet = big(f"{e}_p06" if which == "S" else f"{e}_p12")
        if z is not None and z >= n["pzr"] and (wet or 0) >= n["p06"] / 2:
            say.append("a chance of freezing rain")
        if wet is not None and wet >= n["p06"] and "snow" not in say:
            say.append(f"a {wet:.0f}% chance of rain or snow")
        if say:
            out.append({"at": role, "say": ", ".join(say)})
    return out


def odds(o: str, d: str, dep: datetime, arr: datetime, airline: str, number: str, now: datetime, blend: Blend | None = None, slots: bool = True) -> dict:
    """The numbers for one flight. `dep` and `arr` carry each airport's own time zone. Raises NoOdds with the reason."""
    t = history()["tables"]
    if o not in t["origin"] or d not in t["dest"]:
        raise NoOdds("the delay record covers flights between US airports only")
    if now > arr + timedelta(hours=float(cfg()["gone_h"])):
        raise NoOdds("the flight is over")
    if airline not in t["airline"]:
        raise NoOdds("the delay record has no flights by this airline")
    fly = operator(airline, number, o, d)
    h = past(fly, number, o, d, dep, arr)
    usual, _ = predict("H", h)
    blend, c = blend or Blend(now), cfg()
    out = {"usual": _r(usual), "p": _r(usual), "by": "history", "run_utc": None, "lead_h": None, "drivers": [], "moved": {}, "slots": [],
           "flights": int(h["h_f_n"]), "from": o, "to": d, "airline": fly, "number": number}
    missed = None
    for which in ("S", "E"):
        end = arr if which == "S" else dep
        if (end - now).total_seconds() / 3600 > float(c["reach"][which]):
            continue
        got = blend.get(which, {o, d})
        if not got:
            missed = "the forecast files couldn't be read this hour"
            continue
        run, steps = got
        lead = (dep - run).total_seconds() / 3600
        if (end - run).total_seconds() / 3600 > float(c["reach"][which]):
            continue
        try:
            f = weather(which, run, steps, fly, o, d, dep, arr)
        except NoOdds as e:
            missed = str(e)
            continue
        f["lead"] = max(f["lead"], 2.0)
        p, moved = predict(which, h | f)
        out |= {"p": _r(p), "by": "forecast", "run_utc": run.strftime("%Y-%m-%dT%H:%MZ"), "lead_h": round(lead, 1), "drivers": drivers(which, f), "moved": _r(moved)}
        missed = None
        break
    if missed:
        out["missed"] = missed
    out["word"] = word(out["p"]["late60"], usual["late60"])
    if slots:
        out["slots"] = other_times(o, d, dep, arr, fly, now, blend, out)
    return out


def other_times(o, d, dep, arr, airline, now, blend, mine) -> list[dict]:
    """The same airline and route at other times of that day, as often as it has flown them lately: [{hour, late60, usual}]."""
    c, flown = cfg(), history()["hours"].get(f"{airline}|{o}|{d}") or []
    out = []
    for h in flown:
        if abs(h - dep.hour) < int(c["slot_near_h"]) or any(abs(h - x["hour"]) < int(c["slot_near_h"]) for x in out):
            continue
        t0 = dep.replace(hour=h, minute=0)
        if t0 <= now:
            continue
        try:
            x = odds(o, d, t0, (t0.astimezone(UTC) + (arr - dep)).astimezone(arr.tzinfo), airline, "", now, blend, slots=False)
        except NoOdds:
            continue
        if x["by"] == mine["by"]:
            out.append({"hour": h, "late60": x["p"]["late60"], "usual": x["usual"]["late60"]})
    return out


# ----- the FAA's live list ----------------------------------------------------------------------------------------------------------
def faa_now(ports: set[str], session=None) -> list[dict]:
    """[{airport, what, why, detail}]: ground stops, delay programs, general delays and closures in force at these airports now."""
    root = ET.fromstring((session or net.default()).get(cfg()["faa"], cache=False))
    out = []

    def add(node, what, *bits):
        a = (node.findtext("ARPT") or "").strip()
        if a in ports:
            said = [b for b in bits if b]
            out.append({"airport": a, "what": what, "why": re.sub(r"^\s*WX:\s*", "", node.findtext("Reason") or "").strip().lower() or None, "detail": ", ".join(said) or None})
    for n in root.iter("Program"):
        add(n, "ground stop", f"until {n.findtext('End_Time')}" if n.findtext("End_Time") else None)
    for n in root.iter("Ground_Delay"):
        add(n, "arrivals held back", f"{n.findtext('Avg')} on average" if n.findtext("Avg") else None)
    for n in root.iter("Delay"):
        for x in n.iter("Arrival_Departure"):
            kind = "arrival delays" if x.get("Type") == "Arrival" else "departure delays"
            add(n, kind, f"{x.findtext('Min')} to {x.findtext('Max')}" if x.findtext("Max") else None, (x.findtext("Trend") or "").lower() or None)
    for n in root.iter("Airport"):
        why = n.findtext("Reason") or ""
        if "CLSD" in why and not re.search(r"\bEXC|EXCEPT|PPR|NON\s?SKED|TO\s", why):      # most of this list is notes about private planes
            add(n, "closed")
    return out


_NUM = re.compile(r"^([A-Z0-9]{2})\s*(\d{1,4})[A-Z]?$")


def _code(place: dict | None) -> str | None:
    x = str((place or {}).get("code") or "").upper()
    return x[1:] if re.fullmatch(r"K[A-Z]{3}", x) else None


def for_plan(p: dict, now: datetime, session=None, root: Path | None = None, blend: Blend | None = None) -> dict | None:
    """What a flight plan's page shows; None for a plan that is not a flight. Never raises: a reason stands in for a number."""
    if p.get("type") != "flight":
        return None
    try:
        o, d = _code(p.get("place")), _code(p.get("to"))
        m = _NUM.match(str(p.get("flight_number") or "").strip().upper())
        if not o or not d:
            raise NoOdds("the delay record covers flights between US airports only")
        if not m:
            raise NoOdds("Bluebird needs the airline and flight number to look up its record")
        z = history()["tz"]
        s, e = (datetime.fromisoformat(p[k].replace("Z", "+00:00")) for k in ("start", "end"))
        dep, arr = s.astimezone(ZoneInfo(z.get(o) or p.get("tz") or "America/New_York")), e.astimezone(ZoneInfo(z.get(d) or p.get("tz") or "America/New_York"))
        out = odds(o, d, dep, arr, m.group(1), m.group(2), now, blend or Blend(now, session))
    except NoOdds as why:
        return {"none": str(why)}
    except Exception as x:  # noqa: BLE001 - the page says so; the rest of the plan's card still comes
        print(f"bb.flightodds: {type(x).__name__}: {str(x)[:120]}", file=sys.stderr)
        return {"none": "the delay odds couldn't be worked out this hour; Bluebird tries again next hour"}
    out["at_utc"], out["faa"] = now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), None
    if dep - now <= timedelta(hours=float(cfg()["faa_h"])):
        try:
            out["faa"] = faa_now({o, d}, session)
        except Exception:  # noqa: BLE001
            out["faa_missed"] = True
    out["record"] = history()["span"]
    out["trail"] = _trail(p, out, root or config.ROOT)
    return out


def _kept(root: Path) -> dict:
    try:
        return json.loads((root / TRAIL).read_text())
    except (OSError, ValueError):
        return {}


def _trail(p: dict, x: dict, root: Path) -> list[dict]:
    """The flight's chance hour by hour since Bluebird began on it, for the line on its page. The newest answer is kept beside it, for the forecasters."""
    old = f"{datetime.fromisoformat(x['at_utc'].replace('Z', '+00:00')) - timedelta(days=9):%Y-%m-%d}"
    kept = {k: v for k, v in _kept(root).items() if v["at_utc"][:10] >= old}
    row = (kept.get(p["id"]) or {}).get("trail") or []
    if x["by"] == "forecast" and (not row or row[-1]["run_utc"] != x["run_utc"]):
        row = (row + [{"at_utc": x["at_utc"], "run_utc": x["run_utc"], **x["p"]}])[-int(cfg()["trail_keep"]):]
    kept[p["id"]] = {"at_utc": x["at_utc"], "start": p["start"], "end": p["end"], "trail": row} | {k: x[k] for k in ("p", "usual", "by", "from", "to", "airline", "number", "drivers", "faa")}
    f = root / TRAIL
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(kept, indent=1, sort_keys=True) + "\n")
    return row


def for_forecasters(q: dict, root: Path | None = None) -> str:
    """What a forecaster reads on a question about flights"""
    if q.get("playbook") != "flight":
        return ""
    lo, hi = min(e["window"]["start_utc"] for e in q["events"]), max(e["window"]["end_utc"] for e in q["events"])
    lines = [f"- {x['airline']} {x['number']}, {x['from']} to {x['to']}, leaving {x['start']}: {sentence(x)}; {pct(x['p']['cancel'])} chance of being cancelled or diverted "
             f"({'from the forecast' if x['by'] == 'forecast' else 'its record only, no forecast yet'}, worked out {x['at_utc']})."
             for x in _kept(root or config.ROOT).values() if x["start"] <= hi and x["end"] >= lo]
    return ("\n## His flight's own delay odds\n\nFrom millions of past US flights and the Blend forecast before each (`bb.flightodds`). It counts every cause of a late flight, "
            "not weather alone. Start from it, and say what you know that it can't.\n\n" + "\n".join(lines) + "\n") if lines else ""


def pct(p: float) -> str:
    return "under 1%" if p < .01 else f"{p * 100:.0f}%"


def sentence(x: dict) -> str:
    """"14% chance of landing an hour or more late, or being cancelled (usually 12%)"."""
    return f"{pct(x['p']['late60'])} chance of landing an hour or more late, or being cancelled (usually {pct(x['usual']['late60'])})"


def main(argv: list[str] | None = None) -> int:
    a = argv if argv is not None else sys.argv[1:]
    if len(a) != 5:
        print(__doc__, file=sys.stderr)
        return 2
    o, d, z = a[0].upper(), a[1].upper(), history()["tz"]
    m = _NUM.match(a[4].strip().upper())
    if not m:
        print("the flight number must look like \"XX 200\"", file=sys.stderr)
        return 2
    try:
        x = odds(o, d, datetime.fromisoformat(a[2]).replace(tzinfo=ZoneInfo(z.get(o, "America/New_York"))),
                 datetime.fromisoformat(a[3]).replace(tzinfo=ZoneInfo(z.get(d, "America/New_York"))), m.group(1), m.group(2), datetime.now(UTC))
    except NoOdds as e:
        print(json.dumps({"none": str(e)}))
        return 1
    print(json.dumps(x | {"say": sentence(x)}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
