"""What the snow trial's sealed forecasters read: the words and soundings frozen beside the numbers, and the page made of them.

    e = snowpage.gather(day, rows)          the discussions, bulletins, airport reports and model soundings, as they stood at the cut-off
    files, asked = snowpage.build(day, rows, raw, e)     {"page.md": ..., "BOS.md": ..., "office-BOX.md": ..., "national.md": ...}

Both versions get the same page; pictures are added beside it for one of them (bb/snowpictures.py). Every number is made here, in code.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from bb import beside, bufkit, snowchance, snowfreeze

FAMS = {"gefs": "American", "ecmwf": "European", "geps": "Canadian"}
IN, KT = 0.0254, 1.943844
TYPES = (("WXTS", "snow"), ("WXTP", "sleet"), ("WXTZ", "freezing rain"), ("WXTR", "rain"))
WHO = {"PMDSPD": ("FXUS01", "Weather Prediction Center, the next two days", 4500), "QPFHSD": ("FOUS11", "Weather Prediction Center, heavy snow and ice", 6000)}


def places() -> dict[str, list]:
    return {p[0]: p for p in snowfreeze.cfg()["places"]}


def asked(rows: list[dict]) -> list[dict]:
    """The morning's questions: every airport day in doubt for an inch, and, on a morning that has any, those in doubt for ice."""
    order = list(places())
    S = sorted((r for r in rows if r["doubt"]), key=lambda r: (order.index(r["place"]), r["ahead"]))
    ice = sorted((r for r in rows if r["ice_doubt"]), key=lambda r: (order.index(r["place"]), r["ahead"])) if S else []
    return [{"id": f"{k}{n}", "kind": kind, "place": r["place"], "date": r["date"], "ahead": r["ahead"], "start": r[f"{pre}start"]}
            for k, kind, pre, R in (("S", "snow", "", S), ("I", "ice", "ice_", ice)) for n, r in enumerate(R, 1)]


# ----- frozen beside the numbers ----------------------------------------------------------------------------------------------
def sounding(model: str, code: str, day: date, srv: snowfreeze.Server) -> dict:
    c = snowfreeze.cfg()["soundings"]
    folder, file = c["models"][model]
    url = lambda r: c["url"].format(r=r, dir=folder, file=file, code=code.lower())  # noqa: E731
    run, posted = snowfreeze.newest(day, c["runs"], lambda r: srv.posted(url(r)))
    d = bufkit.parse(srv.get(url(run)).decode("utf-8", "replace"))
    last = snowfreeze.at_hour(day + timedelta(days=3), 9)
    level = lambda x: [round(x["pres_pa"]), *(None if x[k] is None else round(x[k], 1) for k in ("t_k", "tw_k", "td_k", "wdir_deg", "wspd_ms", "z_m"))]  # noqa: E731
    keep = ("t2m_k", "td2m_k", "P01M", "UWND", "VWND", "WXTS", "WXTP", "WXTZ", "WXTR")
    return {"run": f"{run:%Y-%m-%dT%HZ}", "posted": f"{posted:%Y-%m-%dT%H:%M:%SZ}",
            "surface": [{"t": f"{s['valid_utc']:%Y-%m-%dT%H}", **{k: s.get(k) for k in keep}} for s in d["surface"] if s["valid_utc"] <= last],
            "levels": {f"{s['valid_utc']:%Y-%m-%dT%H}": [level(x) for x in s["levels"] if x["pres_pa"] >= 30000 and x["z_m"] is not None and x["t_k"] is not None]
                       for s in d["soundings"] if s["valid_utc"] <= last and s["fhour"] % int(c["every_h"]) == 0}}


def gather(day: date, rows: list[dict], srv: snowfreeze.Server | None = None) -> dict:
    """Only for the airports asked about. A piece that can't be read is left out and named in `missing`."""
    S, srv, c, P = beside.study(), srv or snowfreeze.Server(), snowfreeze.cfg(), places()
    cut = snowfreeze.cutoff(day)
    codes = list(dict.fromkeys(q["place"] for q in asked(rows)))
    offices = list(dict.fromkeys(P[k][4] for k in codes))
    back = c["text_back_h"]
    out: dict = {"cutoff": f"{cut:%Y-%m-%dT%H:%MZ}", "missing": {}}

    def bulletins(kind: str, names: list[str], h: int) -> dict:
        got = S.pull.newest([f"{kind}{n}" for n in names], cut, h)
        return {k[len(kind):]: {"at": f"{t:%Y-%m-%dT%H:%MZ}", "text": x} for k, (t, x) in got.items()}

    def points() -> dict:
        return {w: t for w, t in S.pull.texts("PFM", offices, cut).items() if t}

    def blend(prod: str) -> dict:
        for b in range(int(c["runs"]["blend_back"]) + 1):
            run = cut.replace(minute=0) - timedelta(hours=b)
            try:
                B = S.pull.bulletin(prod, run)
            except Exception:  # noqa: BLE001 - no bulletin that hour, or not there yet
                continue
            if B["posted"] <= cut:
                return {"run": f"{run:%Y-%m-%dT%HZ}", "posted": f"{B['posted']:%Y-%m-%dT%H:%M:%SZ}", "text": {k: v for k, v in B["text"].items() if k in codes}}
        raise snowfreeze.Late(f"no {prod} bulletin")

    def reports() -> dict:
        lag = timedelta(minutes=int(c["text_lag_min"]))
        got = beside.reports(S, cut - timedelta(hours=int(c["reports_h"])), cut - lag)
        return {k: [{**r, "t": f"{r['t']:%Y-%m-%dT%H:%MZ}"} for r in got.get(k, []) if r["t"] <= cut - lag] for k in codes}

    jobs = {"afd": lambda: bulletins("AFD", offices, back["afd"]), "wsw": lambda: bulletins("WSW", offices, back["wsw"]), "taf": lambda: bulletins("TAF", codes, back["taf"]),
            "national": lambda: bulletins("", list(WHO), back["national"]), "pfm": points, "nbs": lambda: blend("nbs"), "nbe": lambda: blend("nbe"), "reports": reports}
    jobs |= {f"{m} {k}": (lambda m=m, k=k: sounding(m, k, day, srv)) for m in c["soundings"]["models"] for k in codes}

    def one(name: str):
        try:
            return name, jobs[name](), None
        except Exception as e:  # noqa: BLE001 - one lost piece never costs the page
            return name, None, f"{type(e).__name__}: {e}"[:160]
    with ThreadPoolExecutor(8) as pool:
        for name, got, why in pool.map(one, jobs):
            if why:
                out["missing"][name] = why
            else:
                out[name] = got
    return out


# ----- the page ---------------------------------------------------------------------------------------------------------------
def clock(t: datetime, tz) -> str:
    x = t.astimezone(tz)
    return f"{x:%a} {(x.hour - 1) % 12 + 1} {'am' if x.hour < 12 else 'pm'}"


def utc(s: str) -> datetime:
    s = s.replace("Z", "")
    return datetime.fromisoformat(s if ":" in s else s + ":00").replace(tzinfo=UTC)


def pct(p: float | None) -> str:
    return "not available" if p is None else f"{100 * p:.0f}%"


def quote(t: str) -> str:
    return "\n".join("> " + x.rstrip() for x in t.strip().splitlines() if x.strip())


def snow_table(raw: dict, code: str, day: date, tz) -> str:
    """Every ensemble's snow, water and ice that day, and when its snow falls."""
    out = []
    for fam, name in FAMS.items():
        if not raw.get(fam):
            continue
        m, run = snowchance.members(fam, raw[fam], day, code), utc(raw[fam]["run"])
        s, w = m["snow"] / IN, m["water"] / IN
        if not len(s):
            continue
        ends, B = snowchance.by_block(fam, raw[fam], day, code)
        B = B[np.isfinite(B).all(axis=1)] / IN
        step = 6 // snowfreeze.NATIVE[fam][0][0]
        when = [f"to {clock(run + timedelta(hours=ends[k + step - 1]), tz)}: {B[:, k:k + step].sum(axis=1).mean():.1f} in" for k in range(0, len(ends), step)]
        share = ", ".join(f"{x:g} in {100 * np.mean(s >= x - 1e-6):.0f}%" for x in (.1, .5, 1, 2, 4, 8))
        q = "/".join(f"{np.quantile(s, x):.1f}" for x in (.1, .25, .5, .75, .9))
        water = f"; rain and melted snow, middle {np.median(w):.2f} in, top tenth {np.quantile(w, .9):.2f}" if len(w) else ""
        ice = f"; freezing rain or sleet in {100 * m['ice'].mean():.0f}%" if len(m["ice"]) else ""
        out.append(f"- {name} {run:%HZ} run, {len(s)} members. Reaching: {share}. Snow 10/25/50/75/90%: {q} in{water}{ice}. Average snow by 6 hours: {'; '.join(when)}.")
    return "\n".join(out) or "- not available"


def air_table(raw: dict, code: str, days: list[date], tz) -> str:
    """The ensembles' own 2 m air every 6 hours, at the model's ground."""
    i, out = snowfreeze.codes().index(code), []
    for fam, name in FAMS.items():
        if not raw.get(fam):
            continue
        d, run = raw[fam], utc(raw[fam]["run"])
        t, c = snowfreeze.array(d, "t2")[:, :, i], []
        for k, f in enumerate(d["steps"]):
            v = t[np.isfinite(t[:, k]), k]
            if f % 6 == 0 and len(v):
                c.append(f"{clock(run + timedelta(hours=f), tz)} " + "/".join(f"{x * 1.8 - 459.67:.0f}" for x in np.quantile(v, (.1, .5, .9))))
        out.append(f"- {name}: " + ", ".join(c))
    return "\n".join(out)


def warmest(levels: list) -> tuple[float, float] | None:
    """The warmest wet-bulb above the lowest 300 m and below 500 hPa: (F, height above ground in ft)."""
    if not levels:
        return None
    z0 = levels[0][6]
    up = [x for x in levels if x[6] - z0 >= 300 and x[0] >= 50000 and x[2] is not None]
    if not up:
        return None
    x = max(up, key=lambda x: x[2])
    return x[2] * 1.8 - 459.67, (x[6] - z0) / .3048


def model_table(d: dict, tz) -> str:
    """One model's hours at the airport, three at a time: air, wind, water and its type, and the warmest air aloft."""
    s, out, every = d["surface"], [], int(snowfreeze.cfg()["soundings"]["every_h"])
    for k in range(every, len(s), every):
        x, back = s[k], s[k - every + 1:k + 1]
        if x["t2m_k"] is None:
            continue
        mm = sum(r["P01M"] or 0 for r in back)
        kinds = "+".join(n for f, n in TYPES if any((r[f] or 0) > 0 for r in back)) if mm >= .1 else ""
        dew = "" if x["td2m_k"] is None else f"/{x['td2m_k'] * 1.8 - 459.67:.0f}"
        wind = "" if x["UWND"] is None or x["VWND"] is None else f" wind {np.degrees(np.arctan2(-x['UWND'], -x['VWND'])) % 360:.0f} at {np.hypot(x['UWND'], x['VWND']) * KT * 1.15078:.0f} mph"
        w = warmest(d["levels"].get(x["t"], []))
        out.append(f"{clock(utc(x['t']), tz)}: {x['t2m_k'] * 1.8 - 459.67:.0f}{dew} F{wind}" + (f", {mm / 25.4:.2f} in {kinds}".rstrip() if mm >= .1 else ", dry")
                   + (f", warmest wet-bulb aloft {w[0]:.0f} F at {w[1]:,.0f} ft" if w else ""))
    return "\n".join(f"- {x}" for x in out)


def report_line(R: list[dict], tz) -> str:
    n = lambda v, s="": "" if v is None else f"{v:.0f}{s}"  # noqa: E731
    return " ".join(f"{utc(r['t']).astimezone(tz):%H%M} {n(r['f'])}/{n(r['td'])}F" + (f" {n(r['dir']) or 'variable'}@{r['s'] * 1.15078:.0f}mph" if r["s"] is not None else "")
                    + (f" {r['p']:.2f}in" if r["p"] else "") + ";" for r in R) or "none"


def office_file(w: str, e: dict, S) -> str:
    a, n = (e.get("afd") or {}).get(w), (e.get("wsw") or {}).get(w)
    body = [f"# What the Weather Service office {w} wrote",
            "## Forecast discussion" + (f", issued {a['at']}\n" + quote(discussion(a["text"])) if a else "\nnot available"),
            "## Winter weather message" + (f", issued {n['at']}\n" + quote(n["text"][:9000]) if n else "\nNone in the last day, or not available.")]
    return "\n\n".join(body) + "\n"


def discussion(t: str, most: int = 14000) -> str:
    t = re.split(r"\n\.(?:MARINE|TIDES|CLIMATE|HYDROLOGY|FIRE|BEACHES|EQUIPMENT)", t)[0]
    return re.sub(r"\n\s*\n+", "\n", t)[:most]


def build(day: date, rows: list[dict], raw: dict, e: dict, before: dict | None = None) -> tuple[dict[str, str], list[dict]]:
    """({file name: text}, the questions). `before`: {(airport, date): yesterday's chance}, where yesterday asked the same day."""
    S, Q, P, by = beside.study(), asked(rows), places(), {(r["place"], r["date"]): r for r in rows}
    import page as pages                         # the study's page: how it trims the Blend's text and the point forecast
    codes = list(dict.fromkeys(q["place"] for q in Q))
    files: dict[str, str] = {}
    cut = snowfreeze.cutoff(day)
    for k in codes:
        _, name, lat, lon, w, zone, _ = P[k]
        tz, h = ZoneInfo(zone), snowchance.heights(snowfreeze.cfg()["heights"])[k]
        mine = [q for q in Q if q["place"] == k]
        part = S.figures.pfm_part((e.get("pfm") or {}).get(w) or "", lat, lon)
        body = [f"# {name} (K{k})", f"Airport height {h['place_m'] / .3048:,.0f} ft. Times are local. Weather Service office {w}: see office-{w}.md.", "## Asked"]
        body.append("\n".join(f"- {q['id']}: {question(q)}. The code: {pct(q['start'])}." for q in mine))
        for d in dict.fromkeys(q["date"] for q in mine):
            r = by[k, d]
            old = (before or {}).get((k, d))
            votes = ", ".join(f"{FAMS[f]} {pct(r['votes'][c])}" for f, c in snowchance.CENTRE.items() if c in r["votes"])
            body.append(f"## {date.fromisoformat(d):%A %d %B}: the code's chance of an inch is {pct(r['start'])}\nMade of: {votes}" + (f"; National Blend {pct(r['blend'])}, counted for half" if r["blend"] is not None else "; the Blend gives no chance this far ahead")
                        + (f". Yesterday morning the code said {pct(old)} for this day." if old is not None else ".")
                        + (f" Its chance of freezing rain or sleet: {pct(r['ice_start'])}." if r["ice_start"] is not None else "") + "\n" + snow_table(raw, k, date.fromisoformat(d), tz))
        body.append("## Air temperature in the ensembles (F, 10/50/90% of members, at each model's own ground)\n" + air_table(raw, k, [], tz))
        for m, label in (("hrrr", "HRRR (3 km)"), ("gfs", "GFS")):
            if x := e.get(f"{m} {k}"):
                body.append(f"## {label}, {utc(x['run']):%HZ} run, three hours at a time\n" + model_table(x, tz))
        body.append("## Weather Service point forecast\n```\n" + pages.point_table(part) + "\n```")
        for prod in ("nbs", "nbe"):
            if t := ((e.get(prod) or {}).get("text") or {}).get(k):
                body.append(f"## National Blend text ({prod.upper()}, {utc(e[prod]['run']):%HZ} run)\n```\n" + "\n".join(x[:120].rstrip() for x in t.splitlines()) + "\n```")
        taf = (e.get("taf") or {}).get(k)
        body.append("## The airport's own forecast (TAF, times in UTC)\n" + (quote("\n".join(taf["text"].strip().splitlines()[3:])) if taf else "not available"))
        body.append(f"## Airport reports, last {snowfreeze.cfg()['reports_h']} hours (temperature/dew point, wind, water)\n" + report_line((e.get("reports") or {}).get(k, []), tz))
        files[f"{k}.md"] = "\n\n".join(body) + "\n"
    for w in dict.fromkeys(P[k][4] for k in codes):
        files[f"office-{w}.md"] = office_file(w, e, S)
    nat = e.get("national") or {}
    files["national.md"] = "# What the national centers wrote\n\n" + "\n\n".join(f"## {name}, issued {nat[k]['at']}\n{quote(nat[k]['text'][:most])}" if k in nat else f"## {name}\nnot available" for k, (_, name, most) in WHO.items()) + "\n"
    files["page.md"] = front(day, cut, Q, raw, files, e)
    return files, Q


def question(q: dict) -> str:
    what = "chance of 1.0 inch or more of snow" if q["kind"] == "snow" else "chance that freezing rain, freezing drizzle or sleet is reported"
    return f"{what}, {places()[q['place']][1]} (K{q['place']}), {date.fromisoformat(q['date']):%A %d %B}"


def front(day: date, cut: datetime, Q: list[dict], raw: dict, files: dict, e: dict) -> str:
    lost = [FAMS.get(k, k) for k in ("gefs", "ecmwf", "geps", "blend") if not raw.get(k)] + list(e["missing"])
    P = places()
    return "\n".join([
        f"# Snow trial, morning {day}", "",
        f"Frozen at {cut.astimezone(ZoneInfo(snowfreeze.cfg()['cutoff']['tz'])):%-I:%M am} New York time. Nothing here was published later.", "",
        "## The questions", "Each day runs midnight to midnight, local standard time. The code's number stands beside each.", "",
        *[f"- {q['id']}: {question(q)}. The code: {pct(q['start'])}." for q in Q], "",
        "## The files beside this page", "Read them all; several at once is quickest.", "",
        *[f"- {f}: " + ("the national centers' discussions" if f == "national.md" else f"the discussion and winter messages of the Weather Service office {f[7:-3]}, for {', '.join(k for k in P if P[k][4] == f[7:-3] and k + '.md' in files)}"
                        if f.startswith("office-") else f"the numbers at {P[f[:-3]][1]}") for f in files if f != "page.md"], "",
        "## How the code makes its number",
        "Each ensemble's share of members with an inch, one equal vote each. Snow is ten times its water, and none is counted in air clearly too warm for it. "
        "For tomorrow the National Blend's chance has half the say; it is the largest of its four 6-hour chances, so snow spread over a day reads low there.", "",
        "Not available this morning: " + (", ".join(lost) if lost else "nothing; everything was read") + ".", ""])
