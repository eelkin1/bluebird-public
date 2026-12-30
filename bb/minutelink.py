"""The hourly run's side of the minute alerts (step 4 V2). Code only, once an hour, from the watchdog:

Nothing here runs until config/minuteserver.yaml names a `host`.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

from bb import alert, config, plans, pushtable, pushwords, whereabouts

UTC = timezone.utc
KINDS = ("minute_alert", "minute_warning", "look_up")
KIND = {"warning": "minute_warning", "lookup": "look_up"}
CARD = "now/minute/here"


def cfg() -> dict:
    return config.load("minuteserver")


def _z(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _spot(when: datetime, root: Path) -> dict | None:
    """The place at a moment. At home only the row's own `minute` point will do: a station can be miles away and see other
    storms, so a home base without one is `off` (nothing is sent). A trip uses the trip's own point."""
    c = config.load("whereabouts")
    here = whereabouts.at(when, c, root)
    row = whereabouts.home_base(when, c)
    pt = whereabouts._point(here, row, root)
    name, off = pushwords.place(here["place"]), False
    if here["source"] == "home":
        m = row.get("minute")
        off = not m
        if m:
            name, pt = m["place"], (m["lat"], m["lon"])
    if here["source"] == "manual" and here.get("base"):
        m = next((r["minute"] for r in c["home_bases"] if r["place"] == here["place"] and r.get("minute")), None)
        off = not m                      # by name, so an edited date can't lose it; without a spot nothing is sent
        if m:
            name, pt = m["place"], (m["lat"], m["lon"])
    return {"place": name, "lat": pt[0], "lon": pt[1], "tz": here["tz"], "off": off, "glow": _glow(pt)} if pt else None


def _glow(pt) -> float | None:
    """"""
    try:
        from bb import nightsky
        return nightsky.glow(pt[0], pt[1])
    except Exception:  # noqa: BLE001
        return None


def moves(now: datetime, root: Path, days: int = 10) -> list[datetime]:
    """"""
    out = [t for _, t in whereabouts.switches()]
    try:
        m = whereabouts.manual(now, root=root)
        out += [datetime.fromisoformat(m["until"].replace("Z", "+00:00"))] if m else []
    except Exception:  # noqa: BLE001 - a broken log never stops the alerts
        pass
    try:
        reg = plans.read_registry(root)
    except Exception:  # noqa: BLE001 - a broken registry never stops the alerts: the home timeline stands
        reg = {}
    for p in reg.values():
        if p.get("type") in config.load("whereabouts")["trip_types"] and p.get("status") == "active" and p.get("moves_base") is True:
            out += [datetime.fromisoformat(str(p[k]).replace("Z", "+00:00")) for k in ("start", "end") if p.get(k)]
    return sorted({t + timedelta(seconds=1) for t in out if now < t <= now + timedelta(days=days)})


def where(now: datetime, root: Path, history: list[dict], appstate: dict | None = None) -> dict:
    acfg = config.load("alerts")
    here = _spot(now, root)
    if here is None:
        raise ValueError("no coordinates for where he is")
    nxt, last = [], here
    for t in moves(now, root):
        s = _spot(t, root)
        if s and s != last:
            nxt.append({**s, "from": _z(t)})
            last = s
    others = [h for h in history if h.get("kind") not in KINDS]
    from zoneinfo import ZoneInfo
    return {**here, "daily_limit": pushtable.limit(appstate, acfg, root), "reserve": int((acfg["daily_limit"].get("reserve") or {}).get("n", 0)),
            "others_today": pushtable.spent(others, now, acfg, root),
            "day": now.astimezone(ZoneInfo(here["tz"])).date().isoformat(), "quiet": acfg["quiet_hours"],
            "paused": (root / "ops" / "PAUSE").exists() or bool((appstate or {}).get("pushes_paused"))
            or pushtable.table(acfg)["minute_alert"]["mode"] != "on", "next": nxt[:6]}


def take(rows: list[dict], run: str, root: Path) -> list[str]:
    """Each push the server sent becomes one alert record, written once."""
    d, out = root / config.load("alerts")["state_dir"], []
    d.mkdir(parents=True, exist_ok=True)
    for r in rows:
        if not r.get("send") or r.get("push_failed"):
            continue
        aid = "minute-" + r["at"].replace("-", "").replace(":", "") + "-" + r["what"]
        f = d / f"{aid}.json"
        if f.exists():
            continue
        f.write_text(json.dumps({"alert_id": aid, "kind": KIND.get(r["what"], "minute_alert"), "family": "minute",
                                 "status": "sent", "sent_utc": r["at"], "line": f"{r['title']}. {r['text']}", "run": run,
                                 "channel": "ntfy", "phone_after_s": r.get("phone_after_s")}, indent=1) + "\n")
        out.append(aid)
    return out


def silent(health: dict, now: datetime, c: dict) -> str | None:
    """Why the server isn't doing its job, in plain words; None when it is."""
    def old(k: str) -> float:
        t = health.get(k)
        return 1e9 if not t else (now - datetime.fromisoformat(t.replace("Z", "+00:00"))).total_seconds() / 60
    if old("at") > c["silent_min"]:
        return "the minute-alert server has stopped"
    if old("warnings_at") > c["silent_min"]:
        return "the minute-alert server can't read the Weather Service's warnings"
    if health.get("radar_here", True) and old("scan") > c["silent_min"]:
        return "the national radar feed is late, so rain and snow alerts are waiting"
    for name, what in (("push", "send to your phone"), ("lightning", "read the lightning feed"), ("radar", "read the radar"),
                       ("hrrr", "read the short-range model, so ice may be called rain or snow")):
        e = (health.get("errors") or {}).get(name)
        if e and (now - datetime.fromisoformat(str(e.get("since") or e["at"]).replace("Z", "+00:00"))).total_seconds() / 60 > c["silent_min"]:
            return f"the minute-alert server can't {what}"
    if health.get("rolled_back"):
        return f"the minute-alert server undid its last code update ({health['rolled_back']})"
    return None


def notices(now: datetime, health: dict, problem: str | None, c: dict) -> list[dict]:
    """What the app should say before something stops: [{id, title, why}]. The buzzes themselves are `silent`'s business."""
    out, g = [], c["google_trial"]
    until = health.get("cert_until")            # missing until the server's next update: nothing to say
    left = (datetime.fromisoformat(until.replace("Z", "+00:00")) - now).total_seconds() / 86400 if until else None
    if left is not None and left < float(c["cert_warn_days"]):
        out.append({"id": "minute-cert", "title": "The alert server's web certificate isn't renewing",
                    "why": f"It {'runs out in ' + str(int(left)) + ' day(s)' if left >= 1 else 'is about to run out'}. Alerts would still buzz your phone, but its "
                           "alerts page and the app's 2-hour strip would stop. Tell Claude in the Bluebird project and it will fix it."})
    for name, what in (("northern lights", "northern lights"), ("meteor showers", "meteor showers"), ("look up", "northern lights and meteor showers")):
        e = (health.get("errors") or {}).get(name)
        if e and now - datetime.fromisoformat(str(e.get("since") or e["at"]).replace("Z", "+00:00")) > timedelta(hours=c["look_up_down_h"]):
            out.append({"id": "look-up", "title": f"Alerts for {what} are down", "why": "The feed behind them has failed for a day. Rain and storm alerts still work. "
                        "Tell Claude in the Bluebird project if it stays."})
            break
    from zoneinfo import ZoneInfo
    today = now.astimezone(ZoneInfo("America/New_York")).date()
    if not g["switched"] and g["notice_from"] <= today and (today <= g["ends"] or problem):
        end = f"{g['ends']:%B} {g['ends'].day}"
        out.append({"id": "google-trial", "title": f"Keep your alerts: switch Google Cloud to paid by {end}",
                    "why": f"The free trial ends about {end}, and the alert server {'stops' if today <= g['ends'] else 'has stopped'} with it. After that it costs about $4 a month. "
                           "1. Open console.cloud.google.com/welcome and sign in with the Google account you made the server with. "
                           "2. Click Activate at the top of the page. If there is no such button, open Billing, then Overview, and click Upgrade. "
                           "3. Confirm. 4. Tell Claude in the Bluebird project that it's done, and this notice goes away."})
    return out


def strip_line(s: dict, tz: str) -> str:
    """The strip in one sentence, every number from the server's odds."""
    from bb.minute import words
    at = datetime.fromisoformat(s["at"].replace("Z", "+00:00"))
    p = {int(k): v for k, v in (s.get("p_stop") or s.get("p_start") or {}).items()}
    h1, h2 = (words.clock(at + timedelta(hours=h), tz) for h in (1, 2))
    kind = str(s.get("kind") or "rain").capitalize()
    if 60 not in p:                     # neither dry nor wet for long enough to have odds: say what is happening
        return {"starting": f"{kind} is just starting.", "stopping": f"{kind} is just stopping."}.get(s.get("phase"), f"{kind} on and off right now.")
    if s.get("p_stop"):
        return f"{kind} now. {words.pct(p[60])} chance it ends by {h1}."
    drawn = [(m["min"], m["p"]) for m in s.get("minutes") or []] if not s.get("p_stop") else []
    p = {h: max([v, *(x for t, x in drawn if t <= h)]) for h, v in p.items()}
    if p.get(120, p[60]) < 0.2:
        return f"Most likely dry until {h2}."
    two = f"{words.pct(p[120])} by {h2}" if p.get(120, 0) >= 0.5 else f"still less likely than not by {h2}"
    return f"{words.pct(p[60])} chance of {kind.lower()} by {h1}, {two}."


def strip_card(s: dict | None, tz: str, now: datetime, run: str) -> dict | None:
    """"""
    from bb import cards
    if not s or not s.get("seen") or not s.get("minutes"):
        return None
    at = datetime.fromisoformat(s["at"].replace("Z", "+00:00"))
    if not timedelta(minutes=-5) <= now - at <= timedelta(minutes=cfg()["silent_min"]):
        return None
    return cards.validate_card({
        "card_id": CARD, "version": cards.CONTRACT_VERSION, "issued_utc": _z(now), "stale_after_utc": _z(at + timedelta(hours=2)),
        "desk_version": cards.desk_version(), "writer": run, "model_runs": [],
        "payload": {"place": s["place"], "at_utc": _z(at), "kind": s.get("kind"), "line": strip_line(s, tz),
                    "minutes": [[m["min"], m["p"]] for m in s["minutes"]]}})


def sky_card(look: dict, run: str, now: datetime) -> dict | None:
    """The app's stored look at one sky (card now/sky/<spot>): the newest scan and the model's hours. The last hour and the
    daylight picture's fine detail come only live; they would double what the page loads. A place the satellites don't see gets
    a card that says so, or the page would promise a look that never comes."""
    from bb import cards, land
    if not look.get("near") and not look.get("none"):
        return None
    if now - datetime.fromisoformat(look["at"].replace("Z", "+00:00")) > timedelta(minutes=cfg()["sky"]["fresh_min"]):
        return None
    keep = {k: v for k, v in look.items() if k not in ("photo", "loop")}
    if keep.get("model"):
        keep["model"] = {**keep["model"], "frames": [{k: v for k, v in f.items() if k != "far"} for f in keep["model"]["frames"]]}
    runs = [{"model": "hrrr", "cycle_utc": look["model"]["run"]}] if look.get("model") else []
    return cards.validate_card({
        "card_id": "now/sky/" + land.doc_id(look["lat"], look["lon"])[5:], "version": cards.CONTRACT_VERSION, "issued_utc": _z(now),
        "stale_after_utc": _z(now + timedelta(minutes=90)), "desk_version": cards.desk_version(), "writer": run, "model_runs": runs,
        "payload": {"place": look["place"], "lat": look["lat"], "lon": look["lon"], "tz": look["tz"], "at": look["at"], "line": look["words"]["line"], "look": keep}})


def depth(look: dict, get_range=None) -> tuple[dict, str | None]:
    """The look with the cloud under its tops, worked out here when the server sent none, and what went wrong. The model's hour is
    the one nearest half an hour from now, so the look serves until the next run."""
    if not look.get("near") or look.get("under"):
        return look, None
    from bb.minute import skydoc, skyunder
    from bb.minute.service import _get_range
    c, prof, why = config.load("minute"), None, None
    try:
        at = datetime.fromisoformat(look["at"].replace("Z", "+00:00"))
        for late in (0, 60):
            try:
                prof = skyunder.fetch(look, at + timedelta(minutes=30), c["sky"], get_range or _get_range, c["hrrr"]["ready_min"] + 30 + late)
                break
            except (OSError, LookupError) as e:
                why = f"cloud under the tops: {type(e).__name__}"
        return skydoc.deepen(look, prof, c["sky"]), None if prof else why
    except Exception as e:  # noqa: BLE001 - the look itself is worth more than its depth
        return look, f"cloud under the tops: {type(e).__name__}"


def left(got: list[dict], now: datetime, run: str, root: Path) -> list[dict]:
    """The page loads every card when it opens, so the sky of a place not looked at for a day is emptied. The list of stored
    ones is kept in the server's records (sky.json: card id -> last stored)."""
    from bb import cards
    f = root / cfg()["out_dir"] / "sky.json"
    had = json.loads(f.read_text()) if f.exists() else {}
    old = [k for k, t in had.items() if k not in {c["card_id"] for c in got} and t < _z(now - timedelta(hours=24))]
    new = {k: t for k, t in had.items() if k not in old} | {c["card_id"]: _z(now) for c in got if had.get(c["card_id"], "") < _z(now - timedelta(hours=6))}
    if new != had:                          # four times a day at most: a record that changes hourly is noise
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(new, indent=1, sort_keys=True) + "\n")
    return [cards.validate_card({"card_id": k, "version": cards.CONTRACT_VERSION, "issued_utc": _z(now), "stale_after_utc": _z(now + timedelta(minutes=1)), "desk_version": cards.desk_version(),
                                 "writer": run, "model_runs": [], "payload": {"gone": True}}) for k in old]


def skies(now: datetime, run: str, root: Path | None = None, call=None, get_range=None) -> tuple[list[dict], list[str]]:
    """The live sky's cards for this hour, and what went wrong"""
    from bb import plans as P
    root, c, out, bad = root or config.ROOT, cfg(), [], []
    if call is None:
        from bb import minuteserver
        call = partial(minuteserver.call, timeout=c["sky"]["wait_s"])       # a drawing never holds the hour up
    asks = [{}]
    try:
        soon = [p for p in P.upcoming(now, root) if P._parse_utc(p["start"]) <= now + timedelta(hours=c["sky"]["plan_ahead_h"])]
        spots = [x for p in soon for x in [p.get("to") or p.get("place") or {}] if x.get("lat") is not None]
        asks += [{"lat": x["lat"], "lon": x["lon"], "tz": x.get("tz") or "America/New_York", "place": str(x.get("name") or "")[:60]} for x in spots[:c["sky"]["plans"]]]
    except Exception as e:  # noqa: BLE001
        bad.append(f"plans: {type(e).__name__}")
    for a in asks:
        try:
            look, why = depth(call(c["host"], "/minute/sky", json.dumps(a).encode()), get_range)
            bad += [why] if why else []
            card = sky_card(look, run, now)
            if card and card["card_id"] not in {x["card_id"] for x in out}:
                out.append(card)
        except Exception as e:  # noqa: BLE001 - a drawing never breaks the hourly run
            bad.append(f"{type(e).__name__}: {str(e)[:80]}")
    try:
        out += left(out, now, run, root)
    except Exception as e:  # noqa: BLE001
        bad.append(f"old looks: {type(e).__name__}")
    return out, bad


def sync(now: datetime, run: str, root: Path | None = None, call=None, appstate: dict | None = None) -> dict | None:
    """One hourly exchange. None when there is no server yet. A failure is returned, never raised."""
    root, c = root or config.ROOT, cfg()
    if not c.get("host"):
        return None
    if call is None:
        from bb.minuteserver import call
    try:
        hist = alert.load_history(root, config.load("alerts"))
        rep = call(c["host"], "/minute/report")
        new = take(rep.get("sent") or [], run, root)
        here = where(now, root, hist, appstate)
        call(c["host"], "/minute/where", json.dumps(here).encode())
    except Exception as e:  # noqa: BLE001 - the minute alerts never break the hourly run
        why = "the minute-alert server didn't answer"
        return {"result": f"failed: {type(e).__name__}: {str(e)[:120]}", "problem": why, "notices": notices(now, {}, why, c)}
    out = {"result": f"{len(new)} new alert(s)", "written": bool(new), "alerts": new, "problem": silent(rep.get("health") or {}, now, c)}
    out["notices"] = notices(now, rep.get("health") or {}, out["problem"], c)
    try:
        s = rep.get("strip")                  # just moved: the server's look is still of the old place until the next exchange
        out["card"] = strip_card(s, here["tz"], now, run) if s and s.get("place") == here["place"] else None
    except Exception as e:  # noqa: BLE001 - a bad strip never costs the exchange its record
        out["result"] += f", strip failed: {type(e).__name__}"
    f = root / c["out_dir"] / f"{now:%Y-%m-%d}.json"
    day = {"day": f"{now:%Y-%m-%d}", "scores": rep.get("scores"), "release": (rep.get("health") or {}).get("release"),
           "held": [r for r in rep.get("sent") or [] if not r.get("send") and r["at"][:10] == f"{now:%Y-%m-%d}"]}
    old = json.loads(f.read_text()) if f.exists() else None
    if old is None or new or now.hour in (3, 15):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(day, indent=1) + "\n")
        out["written"] = True
    return out
