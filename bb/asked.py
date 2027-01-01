""""""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from bb import config

LINE = ("variable", "statistic", "threshold")
MAX_EVENTS = 4                              # schemas/question.json


def _t(s: str) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def _load(f: Path) -> dict:
    try:
        d = json.loads(f.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def general(text: str) -> bool:
    """The question names no weather of its own: "give me a full briefing on it", "how's the weather there?"."""
    return not re.search(config.load("asked")["kinds"], str(text or ""), re.I)


def _all(root: Path, now: datetime) -> list[tuple[str, str, dict]]:
    """"""
    from bb import chatcast
    since, out = now - timedelta(days=float(config.load("asked")["days"])), []

    def keep(at, text, ev) -> None:
        try:
            if since <= _t(at) <= now + timedelta(minutes=5):
                out.append((str(at), str(text or ""), ev))
        except (TypeError, ValueError):
            pass
    saved = set()
    for f in (root / "cases").glob(f"{chatcast.PREFIX}*/question.json"):
        q = _load(f)
        saved.add(f.parent.name)
        for ev in q.get("events") or []:
            keep(q.get("asked_utc"), q.get("question"), ev)
    months = {f"{t:%Y-%m}" for t in (since, now)}
    for f in (f for m in months for f in (root / "requests" / m).glob("q-*.json")):
        r = _load(f)
        lines = (r.get("chat_in") or {}).get("forecast") or []
        if not lines or chatcast.case_id(str(r.get("id"))) in saved:
            continue
        at = r.get("sent_utc") or r.get("received_utc")
        for x in lines:
            try:
                said = str(x.get("said") or r.get("text") or "")
                keep(at, said, chatcast.event({k: v for k, v in x.items() if k != "said"}, 1, _t(at)))
            except (AttributeError, TypeError, ValueError, KeyError):
                continue
    return sorted(out, key=lambda x: x[0], reverse=True)


def _same(a: dict, b: dict) -> bool:
    return all(a.get(k) == b.get(k) for k in LINE[:2]) and (a.get("threshold") or {}).get("op") == (b.get("threshold") or {}).get("op") \
        and abs(float(a["threshold"]["value"]) - float(b["threshold"]["value"])) < 1e-4


def _near(a: dict, b: dict, km: float) -> bool:
    from bb import answers
    p, q = a.get("place") or {}, b.get("place") or {}
    return None not in (p.get("lat"), p.get("lon"), q.get("lat"), q.get("lon")) and answers._km(p["lat"], p["lon"], q["lat"], q["lon"]) <= km


def lines(events: list[dict], now: datetime, root: Path | None = None) -> list[tuple[str, dict]]:
    """"""
    c, out = config.load("asked"), []
    if not events:
        return out
    try:
        s, e = min(_t(x["window"]["start_utc"]) for x in events), max(_t(x["window"]["end_utc"]) for x in events)
    except (KeyError, TypeError, ValueError):
        return out
    for _, text, ev in _all(root or config.ROOT, now):
        try:
            a, b = _t(ev["window"]["start_utc"]), _t(ev["window"]["end_utc"])
            fits = b > now and a < e and s < b and any(_near(ev, x, float(c["km"])) for x in events)
            if fits and not any(_same(ev, x) for _, x in out):
                out.append((text, ev))
        except (KeyError, TypeError, ValueError):
            continue
    return out[: int(c["max_lines"])]


def include(q: dict, now: datetime, root: Path | None = None) -> list[dict]:
    """"""
    evs = q.get("events") or []
    got = lines(evs, now, root)
    if not got:
        return []
    lead = general(q.get("question"))
    mine, rest = [], list(evs)
    for _, ev in got:
        same = next((x for x in rest if _same(x, ev) and _near(x, ev, float(config.load("asked")["km"]))), None)
        if same is not None:
            rest.remove(same)
        elif lead:
            rest = [x for x in rest if not ((x.get("variable"), x.get("statistic")) == (ev.get("variable"), ev.get("statistic"))
                                            and _near(x, ev, float(config.load("asked")["km"])))]
        mine.append(dict(same or ev, asked=True))
    if lead:
        out = (mine + rest)[:MAX_EVENTS]
    else:
        out = (rest[: MAX_EVENTS - len(mine)] or rest[:1]) + mine
    q["events"] = [dict(ev, id=f"E{i + 1}") for i, ev in enumerate(out[:MAX_EVENTS])]
    if lead and got[0][0] and not str(q.get("case")).startswith("morning-") and len(str(q.get("question") or "")) < len(got[0][0]):
        q["question"] = got[0][0][:1000]
    return [{"asked": text, "wording": ev["wording"], "leads": lead} for text, ev in got]


def rank(evs: list[dict], rec: dict | None) -> list[dict]:
    """A general briefing's events, likeliest first by the Standing Watch's own numbers for that place and those days"""
    c = config.load("asked")
    scored: list[tuple[bool, float, dict]] = []
    for ev in evs:
        p, out_now = _screen_p(ev, rec or {}), _official(ev, rec or {})
        if not out_now and p is not None and p < float(c["drop_below"]) and ev["variable"] in ("snow_depth_new", "ice_accretion"):
            continue
        scored.append((out_now, float(c["unknown_rank"]) if p is None else p, ev))
    out = [ev for *_, ev in sorted(scored, key=lambda x: (not x[0], -x[1]))] or evs[:1]
    return [dict(ev, id=f"E{i + 1}") for i, ev in enumerate(out)]


def wanted_first(ranked: list[dict], evs: list[dict], want: dict | None) -> list[dict]:
    """"""
    from bb import planpush
    mine = {planpush.GROUP_VAR[g][0] for g in (want or {}).get("groups") or [] if g in planpush.GROUP_VAR}
    lead = [e for e in evs if e["variable"] in mine]
    out = lead + [e for e in ranked if e["variable"] not in mine]
    return [dict(ev, id=f"E{i + 1}") for i, ev in enumerate(out)]


def _here(ev: dict, rec: dict) -> tuple[set, str, str]:
    """(the watch's places at the event, its first and last local day)."""
    from zoneinfo import ZoneInfo
    km = float(config.load("near")["same_town_km"])
    z = ZoneInfo(ev["window"].get("tz") or "America/New_York")
    return ({p["id"] for p in rec.get("places") or [] if _near(ev, {"place": p}, km)}, _t(ev["window"]["start_utc"]).astimezone(z).date().isoformat(),
            (_t(ev["window"]["end_utc"]) - timedelta(minutes=1)).astimezone(z).date().isoformat())


def _official(ev: dict, rec: dict) -> bool:
    """A watch, warning or advisory for this kind of weather is out at the event's place on its days."""
    from bb import planpush
    ids, a, b = _here(ev, rec)
    groups = {g for g, (var, _) in planpush.GROUP_VAR.items() if var == ev["variable"]}
    return any(c.get("official") and c["place"] in ids and c["group"] in groups and c["first"] <= b and c["last"] >= a for c in rec.get("cards") or [])


def _screen_p(ev: dict, rec: dict) -> float | None:
    """The watch's largest chance of this very line at the event's place over its days; None when it has none."""
    from bb import planpush
    ids, a, b = _here(ev, rec)
    groups = [g for g, (var, _) in planpush.GROUP_VAR.items() if var == ev["variable"]
              and abs((planpush.group_line(g) or -9) - ev["threshold"]["value"]) < 1e-3]
    if groups and ev["variable"] == planpush.SNOW:
        k = "snow_lo" if groups[0] == "snow" else "snow_hi"
        ps = [r[k] for r in rec.get("trip_days") or [] if r.get("place") in ids and r.get(k) is not None and a <= str(r.get("date")) <= b]
        if ps:
            return max(ps)
    ps = [w["p"] for w in rec.get("wires") or [] if w.get("place") in ids and w.get("group") in groups and w.get("p") is not None
          and a <= str(w.get("date")) <= b]
    if not ps and ev["variable"] == "ice_accretion":    # any ice at all has no number there; a flat zero for 0.1 in says it is too warm
        hi = [w["p"] for w in rec.get("wires") or [] if w.get("place") in ids and w.get("group") == "ice_hi" and w.get("p") is not None
              and a <= str(w.get("date")) <= b]
        return 0.0 if hi and max(hi) <= 0 else None
    return max(ps) if ps else None
