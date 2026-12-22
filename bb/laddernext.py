"""`python -m bb.ladder next`: code runs one evening-ladder refresh (level 4.1 segment 6; rules
B1-B4 of the reliability addendum; Product Document section 19; K-ville addendum 3.5).

    python -m bb.ladder next --run RUN [--taps listed|failed] [--cards written|failed]
                             [--pushed sent|failed] [--now UTC] [--no-commit] [--offline]

Same loop as the afternoon driver (bb/dispatchnext.py): each call does every mechanical step it
can and prints one JSON instruction (`list_taps`, `write_cards`, `push`, `done`).

B2: a refresh that can't get new numbers leaves the card on its last number marked stale, sends the
day's one failure push (bb.alert.kv_fail), and the next slot tries again. State:
ops/runs/ladder/<run>.json; each refresh's result: ops/runs/ladder/<night>/<slot>.json (the next
refresh's trend reads it).
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config, ladder  # noqa: E402
from bb import dispatchnext as dn  # noqa: E402

STATE_DIR = Path("ops/runs/ladder")
FETCH = None        # tests and the rehearsal put a recorded fetch here: (night, now, hhmm, obs_k) -> raw
OBS = None          # and recorded KRDU rows here: (night, now) -> rows
MODELS = None       # and pre-fitted refresh.Models here


def _root() -> Path:
    return config.ROOT


def _state_path(run: str) -> Path:
    return _root() / STATE_DIR / f"{run}.json"


def load(run: str) -> dict:
    p = _state_path(run)
    if p.is_file():
        return json.loads(p.read_text())
    return {"schema": "ladder_state.v1", "name": "ladder", "run": run, "slot": None, "night": None,
            "step": "start", "status": "ok", "reason": None, "partial": [], "notes": [], "log": [],
            "push": "none", "fail_push": "none", "cards": "none", "records": "none", "took_over": None}


def save(st: dict) -> None:
    p = _state_path(st["run"])
    p.parent.mkdir(parents=True, exist_ok=True)
    st["updated_utc"] = cards.utc_text(datetime.now(timezone.utc))
    p.write_text(json.dumps(st, indent=1) + "\n")


def which_slot(now: datetime, cfg: dict | None = None) -> tuple[str, datetime, date] | None:
    """The ladder slot a run starting at `now` belongs to: the scheduled start within
    `early_minutes` before or `late_minutes` after now. None outside every slot."""
    cfg = cfg or ladder.settings()
    early = timedelta(minutes=int(cfg.get("early_minutes", 10)))
    late = timedelta(minutes=int(cfg.get("late_minutes", 40)))
    night = ladder.night_of(now, cfg)
    for d in (night, night - timedelta(days=1)):
        for sid, t in ladder.slots(d, cfg):
            if t - early <= now <= t + late:
                return sid, t, d
    return None


def latest_slot(now: datetime, cfg: dict | None = None) -> tuple[str, datetime, date] | None:
    """The newest ladder slot at or before `now` (dry run outside a slot: replay the last one)."""
    cfg = cfg or ladder.settings()
    night = ladder.night_of(now, cfg)
    past = [(t, sid, d) for d in (night, night - timedelta(days=1), night - timedelta(days=2))
            for sid, t in ladder.slots(d, cfg) if t <= now]
    if not past:
        return None
    t, sid, d = max(past)
    return sid, t, d


def _results_dir(night: str) -> Path:
    return _root() / STATE_DIR / night


def previous(night: str, before_slot: str) -> dict | None:
    """The newest earlier refresh result tonight (for the trend)."""
    d = _results_dir(night)
    best = None
    rows = [json.loads(p.read_text()) for p in d.glob("ld-*.json")] if d.is_dir() else []
    mine = next((r["slot_utc"] for r in rows if r["slot"] == before_slot), None)
    cut = mine or _slot_utc_of(before_slot)
    for r in sorted(rows, key=lambda r: r["slot_utc"]):   # by time: "0134" sorts before "2134" as text
        if r["slot_utc"] < cut and r.get("p_raw") is not None:
            best = r
    return best


def _slot_utc_of(slot: str) -> str:
    """ld-YYYYMMDD-HHMM (local, night date) -> its UTC text; after-midnight slots fall on the next day."""
    _, day, hhmm = slot.split("-")
    night = date(int(day[:4]), int(day[4:6]), int(day[6:]))
    t = datetime.combine(night + timedelta(days=1 if int(hhmm[:2]) < 12 else 0),
                         time(int(hhmm[:2]), int(hhmm[2:])), tzinfo=ladder._tz(ladder.settings()))
    return cards.utc_text(t.astimezone(timezone.utc))


def first_init_check(night: str, before_utc: str) -> dict | None:
    """Tonight's first 9 pm model check (the 9:34 pm refresh's)"""
    d = _results_dir(night)
    rows = [json.loads(p.read_text()) for p in d.glob("ld-*.json")] if d.is_dir() else []
    for r in sorted(rows, key=lambda r: r["slot_utc"]):
        if r["slot_utc"] < before_utc and r.get("init_shadow"):
            return r["init_shadow"] | {"checked_slot_utc": r["init_shadow"].get("checked_slot_utc") or r["slot_utc"]}
    return None


def told_tonight(night: str, cfg_alerts: dict) -> tuple[ladder.Ref | None, int]:
    """"""
    from bb import alert
    recs = [h for h in alert.load_history(_root(), cfg_alerts)
            if h.get("family") == "kville" and h.get("night") == night and h.get("status") in ("sending", "sent")]
    recs.sort(key=lambda h: h.get("sending_utc", ""))
    if not recs:
        return None, 0
    last = recs[-1]
    pct = last.get("pct")
    if pct is None and last.get("numbers"):
        pct = last["numbers"][0]
    crossed = {}
    for h in recs:
        for t, way in h.get("crossed") or []:
            crossed[int(t)] = way
    p_raw = last.get("p_raw")
    if p_raw is None and last.get("kind") == "kville_outlook":     # the outlook: the afternoon's raw number
        from bb import refresh
        p_raw = (refresh.afternoon_line(date.fromisoformat(night), _root()) or {}).get("p_raw")
    return (ladder.Ref(int(pct), crossed, p_raw) if pct is not None else None), len(recs)


# ---- steps --------------------------------------------------------------------------------------

def step_start(st: dict, now: datetime) -> dict | None:
    s = which_slot(now)
    if s is None and st.get("dry_run"):
        s = latest_slot(now)
        if s is not None:    # replay that slot as if it were 3 minutes after its start
            st["replay_now"] = cards.utc_text((s[1] + timedelta(minutes=3)).astimezone(timezone.utc))
            st["notes"].append(f"dry run outside a slot: replaying {s[0]} as of {st['replay_now']}")
    if s is None:
        st.update(status="skipped", step="done")
        st["notes"].append(f"{cards.utc_text(now)} is not a ladder time")
        return None
    st["slot"], st["night"] = s[0], s[2].isoformat()
    st["slot_utc"] = cards.utc_text(s[1].astimezone(timezone.utc))
    st["step"] = "taps"
    return {"do": "list_taps", "out_dir": "out/taps",
            "say": "ArtifactData: action list, url APP, collection taps, out_dir out/taps (repeat with the "
                   "cursor into the same out_dir while it says there are more pages). Then call next "
                   "--taps listed (or --taps failed if the call failed)."}


def step_taps(st: dict, taps: str | None, now: datetime) -> None:
    night = date.fromisoformat(st["night"])
    if taps != "listed":
        # without the taps the ladder can't know the shift or a grace tap: no push tonight from this
        # slot, and the failure push says so (B2)
        dn.fail(st, "taps_failed", "ArtifactData list of taps failed")
        st["step"] = "fail_push"
        return
    code, out = dn._run("appstate", ["--listing-dir", str(dn._out("taps/taps")), "--out", str(dn._out("appstate.json"))])
    dn._log(st, "appstate", code)
    try:
        app = json.loads(dn._out("appstate.json").read_text())
    except (OSError, ValueError):
        dn.fail(st, "taps_failed", f"app state: {dn._last(out)}")
        st["step"] = "fail_push"
        return
    if st.get("dry_run"):     # the dry run walks the whole path on any night; no card, push or commit
        st["notes"].append(f"dry run: shift-night check skipped (real answer: "
                           f"{'shift night' if ladder.is_shift_night(app, night) else 'not a shift night'})")
        st["appstate"] = {"shifts": {**(app.get("shifts") or {}), st["night"]: "night"},   # pretend: a shift night
                          "pushes_paused": False, "grace_nights": []}
        st["rehearsal"] = not ladder.is_shift_night(app, night) and ladder.is_rehearsal_night(night)
        st["step"] = "claim"
        return
    shift = ladder.is_shift_night(app, night)
    if not shift and not ladder.is_rehearsal_night(night):
        st.update(status="skipped", step="done")
        st["notes"].append(f"{st['night']} is not a night-shift night")
        return
    if ladder.grace_tapped(app, night):
        st.update(status="skipped", step="done")
        st["notes"].append("grace tapped for tonight: the ladder has stopped")
        return
    st["appstate"] = {k: app.get(k) for k in ("shifts", "pushes_paused", "grace_nights")}
    if not shift:     # level 4.2 dry-run evening: runs as a shift night, pushes labelled (config rehearsal)
        st["rehearsal"] = True
        st["appstate"]["shifts"] = {**(app.get("shifts") or {}), st["night"]: "night"}
    if not st.get("no_commit"):
        # level 4.2: file tonight's app readings and their context now, not at tomorrow's 4:22 pm run
        # (a failure is a note the nightly dry-run check reads, never a failed refresh or a card
        # partial: the number doesn't depend on it; rehearsals skip it: B10)
        listing = str(dn._out("taps/taps"))
        for argv in (["ingest", "--run", st["run"], "--listing-dir", listing], ["context", "--run", st["run"]]):
            code, out = dn._run("readings", argv)
            dn._log(st, f"readings {argv[0]}", code)
            if code:
                st["notes"].append(f"readings {argv[0]} failed: {dn._last(out)}")
    st["step"] = "claim"


def step_claim(st: dict, now: datetime) -> None:
    from bb import commit, heartbeat
    if st.get("no_commit"):
        st["step"] = "refresh"
        return
    sched = datetime.fromisoformat(st["slot_utc"].replace("Z", "+00:00"))
    slot = heartbeat.Slot(st["slot"], date.fromisoformat(st["night"]), sched, sched + timedelta(days=1),
                          max(0, int((now - sched).total_seconds() // 60)))
    cfg = {"branch": "main", "slot": {"late_minutes": int(ladder.settings().get("late_minutes", 40))}}
    code, msg = heartbeat.claim(st["run"], slot, _root(), commit.make_git(_root()), cfg, now=now)
    dn._log(st, "claim", code)
    if code == heartbeat.NOTHING:
        st.update(status="skipped", step="done")
        st["notes"].append(msg)
        return
    if code:
        dn.fail(st, "claim_failed", msg)
        st["step"] = "fail_card"
        return
    st["step"] = "refresh"


def step_refresh(st: dict, now: datetime) -> None:
    from bb import nightcheck, refresh
    night = date.fromisoformat(st["night"])
    hhmm = datetime.fromisoformat(st["slot_utc"].replace("Z", "+00:00")).astimezone(
        ladder._tz(ladder.settings())).strftime("%H:%M")
    obs_k, shadow = None, None
    late = refresh.model_issuance(night, now) == refresh.LATE
    try:
        if late:
            rows = (OBS or nightcheck.fetch_rows)(night, now)
            obs_k = nightcheck.obs_low(rows, night)
        raw = (FETCH or refresh.fetch)(night, now, hhmm, obs_k)
        models = MODELS or refresh.Models()
        res = refresh.compute(raw, models, night, now, refresh.afternoon_line(night, _root()))
    except Exception as e:  # noqa: BLE001 - any failure here is a refresh that couldn't run (B2)
        dn.fail(st, "refresh_failed", f"{type(e).__name__}: {e}")
        st["step"] = "fail_card"
        return
    if late:   # the shadow never counts, so its failure is a named gap, never a failed refresh (B2)
        shadow = first_init_check(st["night"], st["slot_utc"])
        if shadow is None:
            try:
                e, seen = nightcheck.e_now_at(rows, raw.get("nbm", []), night)
                shadow = None if e is None else nightcheck.corrected(raw["nbm"], night, e) | {
                    "obs_utc": seen, "checked_slot_utc": st["slot_utc"]}
            except Exception as e:  # noqa: BLE001
                st["notes"].append(f"initcheck shadow skipped: {type(e).__name__}: {e}"[:200])
    st["refresh"] = res.as_dict()
    st["init_shadow"] = shadow
    st["partial"] += res.partial
    if res.p_raw is None:
        dn.fail(st, "refresh_failed", "; ".join(res.partial) or "no number")
        st["step"] = "fail_card"
        return
    st["step"] = "decide"


def step_decide(st: dict, now: datetime) -> dict | None:
    from bb import alert, refresh
    night = date.fromisoformat(st["night"])
    acfg = alert.settings()
    ref, n = told_tonight(st["night"], acfg)
    if ref is None:          # nothing pushed tonight: the outlook card's number
        line = refresh.afternoon_line(night, _root()) or {}
        ref = ladder.Ref(int(line.get("p_displayed") or 0), {}, line.get("p_raw"))
    prev = previous(st["night"], st["slot"])
    prev_t = (datetime.fromisoformat(prev["slot_utc"].replace("Z", "+00:00")), prev["p_raw"]) if prev else None
    d = ladder.decide(night=night, now=now, p_raw=st["refresh"]["p_raw"], ref=ref, pushes_tonight=n,
                      appstate=st["appstate"],
                      cdf=ladder.load_cdf(), prev=prev_t, paused=(_root() / "ops" / "PAUSE").exists())
    st["decision"] = asdict(d) | {"ref_pct": ref.pct}
    _write_result(st)
    if st.get("dry_run"):
        ladder_card(st, now)                 # built and validated against the card contract, not written
        st["would_push"] = push_line(d, now, rehearsal=bool(st.get("rehearsal"))) if d.push else None
        st["step"] = "records"
        return None
    st["step"] = "card_written"
    return _card_batch(st, now)


def step_push(st: dict, now: datetime) -> dict | None:
    """After the card: the flip push, if the decision says so (cards before any push)."""
    from bb import alert
    acfg = alert.settings()
    d = ladder.Decision(**{k: v for k, v in st["decision"].items() if k != "ref_pct"})
    d.crossed = [tuple(c) for c in d.crossed]
    if not d.push:
        st["step"] = "records"
        return None
    line = push_line(d, now, rehearsal=bool(st.get("rehearsal")))
    from bb import kvtext, safety
    try:
        safety.check_push(line, kvtext.display(d.pct), config.load("kville")["safety"])
    except safety.Unsafe as e:
        dn.fail(st, "push_check", str(e))
        st["step"] = "fail_push"
        return None
    aid = f"kv-ladder-{st['slot']}"
    rec = {"alert_id": aid, "kind": "kville_ladder", "family": "kville", "night": st["night"], "pct": d.pct,
           "p_raw": st["refresh"]["p_raw"],
           "crossed": d.crossed, "line": line, "reason": d.reason,
           "local_date": now.astimezone(ladder._tz(ladder.settings())).date().isoformat(),
           "run_id": st["run"], "slot": st["slot"], "status": "sending", "sending_utc": cards.utc_text(now),
           "rehearsal": bool(st.get("rehearsal"))}
    path = alert._record_path(_root(), acfg, aid)
    if path.exists():
        st["step"] = "records"
        st["notes"].append(f"{aid} already recorded")
        return None
    cards.write_json(path, rec)
    if not st.get("no_commit") and not alert._commit(_root(), path, f"Alert {aid} sending ({st['run']})", acfg,
                                                     st["run"], st["slot"]):
        path.unlink(missing_ok=True)
        dn.fail(st, "push_check", "the push record could not be saved before sending")
        st["step"] = "fail_push"
        return None
    st["alert"] = aid
    st["step"] = "pushed"
    return dn._push(line)


def push_line(d: ladder.Decision, now: datetime, rehearsal: bool = False) -> str:
    """Code words the flip push (safety: FORECAST: prefix, no banned phrase, only the card's number).
    On a level 4.2 dry-run evening the label from config/ladder.yaml `rehearsal.push_label` follows
    the prefix."""
    cfg = ladder.settings()
    local = now.astimezone(ladder._tz(cfg))
    clock = local.strftime("%-I:%M %p").lower()
    way = "up" if any(w == "up" for _, w in d.crossed) else "down"
    head = "FORECAST:"
    if rehearsal:
        head += " " + str((cfg.get("rehearsal") or {}).get("push_label", "Dry run."))
        t = "Tonight's"
    else:
        t = "tonight's"
    from bb import kvtext
    pct = kvtext.display(d.pct)             # the card's displayed number (kvtext.shown)
    if d.kind == "soon":
        trend = "and rising fast" if way == "up" else "and falling fast"
        return f"{head} {t} grace odds {pct}% if nothing has been announced by {clock}, {trend}."
    return f"{head} {t} grace odds now {pct}% if nothing has been announced by {clock} ({way} since the last update)."


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _clock(t: datetime) -> str:
    return t.astimezone(ladder._tz(ladder.settings())).strftime("%-I:%M %p").lower()


def ladder_card(st: dict, now: datetime) -> dict:
    """`kville/ladder/tonight`: the newest refresh, shown under tonight's card (app/schema.md).
    Every word and number written here by code; °F only at render."""
    from bb import kvtext, readings, units
    night = date.fromisoformat(st["night"])
    slots = ladder.slots(night)
    ids = [sid for sid, _ in slots]
    i = ids.index(st["slot"])
    nxt = slots[i + 1][1] if i + 1 < len(slots) else None
    stale = (nxt.astimezone(timezone.utc) if nxt else ladder.shift_start(night).astimezone(timezone.utc)) \
        + timedelta(minutes=int(ladder.settings().get("late_minutes", 40)))
    payload = {"night": st["night"], "slot": st["slot"],
               "next_update": f"Next update {_clock(nxt)}." if nxt else "Last update tonight."}
    if st.get("rehearsal"):
        payload["rehearsal"] = "Dry run: a rehearsal night before K-ville, not a shift."
    rem = ladder.reading_reminder(night, now)
    if rem:
        payload["reminder"] = rem
    if st["status"] == "failed":
        payload.update(status="failed", text=f"The {_clock(datetime.fromisoformat(st['slot_utc'].replace('Z', '+00:00')))} "
                       "update couldn't run; the number above is the last one Bluebird has.")
    else:
        r, d = st["refresh"], st["decision"]
        model = ("9:45 pm model, with Raleigh's lowest reading since 6 pm" if r["issuance"] == "21:34"
                 else "4:22 pm model on the newest runs")
        if r.get("wn3_run"):
            model += f"; WeatherNext {r['wn3_run']} run"
        # shown the K-ville card's way (display floor, learning-period word cap); the record keeps the raw number
        pct, wd = kvtext.shown(d["pct"], kvtext.learning_nights(readings.read_all(_root() / readings.ROOT)))
        payload.update(status="ok", pct=pct, word=wd,
                       text=f"Update {_clock(now)}: {pct}% if nothing has been announced by now.",
                       model=model, partial=list(st["partial"]))
        from bb import nightdesk
        da = nightdesk.applied(st["night"], r.get("paths") or {}, r.get("p_raw"), _root())
        if da and da["line"]:
            payload["desk"] = da["line"]
        if da and da["why"]:
            payload["why"] = da["why"]
        sh = st.get("init_shadow")
        if sh and sh.get("corrected_low_k") is not None:
            warm = "warmer" if sh["e_now_k"] < 0 else "colder"
            seen = f"{_clock(_utc(sh['obs_utc']))} " if sh.get("obs_utc") else ""
            when = f"Checked at {_clock(_utc(sh['checked_slot_utc']))}: m" if sh.get("checked_slot_utc") else "M"
            payload["initcheck"] = (f"{when}odels at 9 pm were {units.render_delta(abs(sh['e_now_k']), sign=False)} {warm} "
                                    f"than Raleigh's {seen}reading; "
                                    f"corrected overnight low {units.render(sh['corrected_low_k'], 'temperature')}. "
                                    "This correction is still being tested, so it doesn't change tonight's number.")
    return cards.validate_card({
        "card_id": "kville/ladder/tonight", "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(stale), "desk_version": cards.desk_version(), "writer": st["slot"],
        "model_runs": (st.get("refresh") or {}).get("model_runs", []) if st["status"] != "failed" else [],
        "payload": payload})


def _card_batch(st: dict, now: datetime) -> dict:
    b = dn._out("ladder_batch.json")
    b.unlink(missing_ok=True)
    cards.add_to_batch(b, ladder_card(st, now))
    return dn._write(b, "")


def _write_result(st: dict) -> None:
    d = _results_dir(st["night"])
    d.mkdir(parents=True, exist_ok=True)
    rec = {"slot": st["slot"], "slot_utc": st["slot_utc"], "run": st["run"], "night": st["night"],
           **{k: st["refresh"].get(k) for k in ("p_raw", "q_s", "issuance", "variant", "paths", "wn3_run", "shadow_q")},
           "shown_pct": st["decision"]["pct"], "decision": st["decision"], "partial": st["partial"],
           "init_shadow": st.get("init_shadow")}
    from bb import nightdesk
    r = st["refresh"]
    da = nightdesk.applied(st["night"], r.get("paths") or {}, r.get("p_raw"), _root())
    if da:
        rec["desk"] = da
        if not st.get("no_commit"):
            from bb import ledger
            now = datetime.now(timezone.utc)
            try:
                ledger.append([nightdesk.ledger_line(st["night"], st["slot"], cards.utc_text(now), da, r["p_raw"])],
                              st["run"], now, root=_root() / "ledger")
            except Exception as e:      # a ledger refusal never stops the K-ville number
                st["notes"].append(f"desk ledger line not written: {e}")
    (d / f"{st['slot']}.json").write_text(json.dumps(rec, indent=1) + "\n")


def step_pushed(st: dict, pushed: str | None, now: datetime) -> None:
    from bb import alert
    res = pushed if pushed in ("sent", "failed") else "failed"
    aid = st.get("fail_alert") if st["step"] == "fail_pushed" else st.get("alert")
    if aid:
        code, _ = alert.done(st["run"], aid, res, now, _root(), do_commit=not st.get("no_commit"))
        dn._log(st, f"alert done {aid}", code)
    if st["step"] == "fail_pushed":
        st["fail_push"] = res
    else:
        st["push"] = res
    st["step"] = "records"


def step_records(st: dict) -> None:
    if not st.get("no_commit"):
        dn._run("usage", ["snapshot"])
    st["step"] = "done"
    if st.get("cards") == "written" or st.get("status") == "failed":
        dn.archive_batches(st, ["ladder_batch.json"])
    save(st)
    code = dn._commit(st, f"Ladder refresh {st['run']} ({st['slot']})",
                      ["ops/runs", "alerts/", "data/kville/readings/", "data/kville/readings_context/", "ledger/"])
    st["records"] = "not committed (rehearsal)" if st.get("no_commit") else ("pushed" if code == 0 else "failed")


def closing(st: dict) -> str:
    slot = st.get("slot") or "no slot"
    if st.get("dry_run") and st["status"] != "skipped":
        r, dec = st.get("refresh") or {}, st.get("decision") or {}
        if st["status"] == "failed":
            return f"DRY RUN {slot} ({st.get('night')}) FAILED ({st['reason']}): {st['notes'][-1] if st['notes'] else ''}"
        return (f"DRY RUN {slot} ({st['night']}) ok · {dec.get('pct', '-')}% · model {r.get('issuance')} {r.get('variant')}"
                f" · WeatherNext {r.get('wn3_run') or 'none'} · S12 {(r.get('shadow_q') or {}).get('s12')}"
                f" S18 {(r.get('shadow_q') or {}).get('s18')}"
                + (" · PARTIAL: " + "; ".join(st["partial"]) if st["partial"] else "")
                + f" · would push: {st.get('would_push') or 'nothing'}"
                + " · nothing written to the app, no push, nothing committed")
    if st["status"] == "skipped":
        return f"{slot}: nothing to do ({st['notes'][-1] if st['notes'] else 'skipped'})"
    head = f"{slot} {'FAILED (' + st['reason'] + ')' if st['status'] == 'failed' else 'ok'}"
    if st.get("rehearsal"):
        head += " · dry-run night"
    if st["partial"] and st["status"] != "failed":
        head += " · PARTIAL: " + "; ".join(st["partial"])
    dec = st.get("decision") or {}
    line = f"{head} · tonight {dec.get('pct', '-')}% · push: {st['push']} · records: {st['records']}"
    if st["status"] == "failed":
        line += f" · failure push: {st['fail_push']}"
        if st["notes"]:
            line += f"\nWhy: {st['notes'][-1]}"
    return line


def next_instruction(run: str, *, taps: str | None = None, cards_result: str | None = None,
                     pushed: str | None = None, now: datetime | None = None, no_commit: bool = False,
                     dry_run: bool = False) -> dict:
    st = load(run)
    if now is None and st.get("now"):
        now = cards.parse_utc(st["now"], "now")
    elif now is not None:
        st["now"] = cards.utc_text(now)
    clock = now or datetime.now(timezone.utc)
    if st.get("replay_now"):
        clock = cards.parse_utc(st["replay_now"], "replay_now")
    st["dry_run"] = st.get("dry_run") or dry_run
    st["no_commit"] = st.get("no_commit") or no_commit or st["dry_run"]
    for _ in range(30):
        s = st["step"]
        ins = None
        if st["dry_run"] and s in ("fail_card", "fail_push"):     # a dry run never writes or pushes
            st["step"] = s = "records"
        if s == "start":
            ins = step_start(st, clock)
        elif s == "taps":
            step_taps(st, taps, clock)
        elif s == "claim":
            step_claim(st, clock)
        elif s == "refresh":
            step_refresh(st, clock)
        elif s == "decide":
            ins = step_decide(st, clock)
        elif s == "card_written":
            st["cards"] = "written" if cards_result == "written" else "failed"
            cards_result = None
            if st["cards"] == "failed":
                st["partial"].append("the update card could not be written to the app")
            ins = step_push(st, clock)
        elif s == "fail_card":
            st["step"] = "fail_card_written"
            ins = _card_batch(st, clock)
        elif s == "fail_card_written":
            st["cards"] = "written" if cards_result == "written" else "failed"
            cards_result = None
            st["step"] = "fail_push"
        elif s in ("pushed", "fail_pushed"):
            step_pushed(st, pushed, clock)
            pushed = None
        elif s == "fail_push":
            ins = dn.step_fail_push(st, clock)
        elif s == "records":
            step_records(st)
        elif s == "done":
            ins = {"do": "done", "closing": closing(st), "say": "The run is over. Reply with `closing` exactly."}
        else:
            dn.fail(st, "other", f"unknown step {s}")
            st["step"] = "fail_push"
        if ins is not None:
            st["last"] = ins["do"]
            save(st)
            return ins
    raise RuntimeError("ladder driver looped without an instruction")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.ladder next")
    ap.add_argument("--run", required=True)
    ap.add_argument("--taps", choices=["listed", "failed"])
    ap.add_argument("--cards", choices=["written", "failed"])
    ap.add_argument("--pushed", choices=["sent", "failed"])
    ap.add_argument("--now", default=None)
    ap.add_argument("--no-commit", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="whole path on the last slot; no card, push or commit")
    a = ap.parse_args(argv)
    if not dn.RUN_RE.match(a.run):
        print(json.dumps({"ok": False, "error": f"run id {a.run!r} is not aYYYYMMDDTHHMMSSZ"}))
        return 1
    now = cards.parse_utc(a.now, "--now") if a.now else None
    print(json.dumps(next_instruction(a.run, taps=a.taps, cards_result=a.cards, pushed=a.pushed, now=now,
                                      no_commit=a.no_commit, dry_run=a.dry_run), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
