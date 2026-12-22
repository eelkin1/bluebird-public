"""Six cards, written once a day by the hourly sweep (config/deskroom.yaml `scorecard.hour_local`, after the
7:12 am scoring run), every number from files code already wrote:

    python -m bb.scoretab [--now UTC]       (prints the payloads)
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config  # noqa: E402


def settings() -> dict:
    return config.load("deskroom")["scorecard"]


def _read(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _pct(p) -> int | None:
    from bb import render
    return None if p is None else render.display_pct(float(p))


def _card(card_id: str, payload: dict, now: datetime, version: str | None, writer: str, days: int = 8) -> dict:
    return cards.validate_card({
        "card_id": card_id, "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(days=days)), "desk_version": version or cards.desk_version(),
        "writer": writer, "model_runs": [], "payload": payload})


def due(now: datetime, root: Path, tz: str | None = None) -> bool:
    from bb import whereabouts
    zone = ZoneInfo(tz or whereabouts.tz(now, root=root))
    return now.astimezone(zone).hour == int(settings()["hour_local"])


def _norm(text) -> str:
    return " ".join("".join(ch if ch.isalnum() else " " for ch in str(text or "").lower()).split())


def _when(s) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def quick_lines(root: Path, lines: list[dict]) -> list[dict]:
    """The quick answer's odds for cases whose ledger has none"""
    have = {ln.get("event") for ln in lines if ln.get("issuer") == "quick_take" and ln.get("status") == "ok"}
    out = []
    for q in sorted((root / "cases").glob("*/question.json")):
        case = q.parent.name
        for f in sorted((q.parent / "data").glob("*.json")):
            r = _read(f) or {}
            if r.get("command") != "bb pull --quick":
                continue
            d = r.get("data") or {}
            made = d.get("pulled_utc") or r.get("retrieved_utc")
            for e in d.get("events") or []:
                key = f"{case}:{e.get('event')}"
                if e.get("p") is not None and made and key not in have:
                    out.append({"kind": "prediction", "issuer": "quick_take", "event": key, "made_utc": made,
                                "status": "ok", "p_raw": float(e["p"]), "basis": e.get("basis")})
    return out


def asks(root: Path) -> list[dict]:
    """Every framed event as {case, event, question, wording, asked_utc, start, end, what, auto}."""
    out = []
    for q in sorted((root / "cases").glob("*/question.json")):
        doc = _read(q) or {}
        case = doc.get("case", q.parent.name)
        if doc.get("night_desk"):
            continue
        for ev in doc.get("events", []):
            pl, th, w = ev.get("place") or {}, ev["threshold"], ev["window"]
            out.append({"case": case, "event": ev["id"], "key": f"{case}:{ev['id']}", "question": doc.get("question"),
                        "wording": ev.get("wording"), "asked_utc": doc.get("asked_utc") or w["start_utc"],
                        "start": _when(w["start_utc"]), "end": _when(w["end_utc"]),
                        "place": pl, "ev": ev, "what": (ev["variable"], ev["statistic"], th["op"], float(th["value"])),
                        "auto": case.startswith("morning-"), "chat": case.startswith("chat-")})
    return out


def same_event(a: dict, b: dict) -> bool:
    """The same thing asked of the same place: one station, or two points within `same_place_km`."""
    if a["what"] != b["what"]:
        return False
    p, q = a["place"], b["place"]
    if p.get("station") and p.get("station") == q.get("station"):
        return True
    if any(x.get(k) is None for x in (p, q) for k in ("lat", "lon")):
        return p == q
    from bb import anyplace
    return anyplace.km(p["lat"], p["lon"], q["lat"], q["lon"]) <= float(settings()["same_place_km"])


def same_question(rows: list[dict]) -> list[list[dict]]:
    """Asks of the same event (place, line, end of window, and start within `same_question_h` or both "from now"), oldest first."""
    h, soon = (timedelta(hours=float(settings()[k])) for k in ("same_question_h", "from_now_h"))

    def from_now(r):
        return abs(r["start"] - _when(r["asked_utc"])) <= soon
    groups: list[list[dict]] = []
    for r in sorted(rows, key=lambda r: (r["asked_utc"], r["key"])):
        g = next((g for g in groups if same_event(g[0], r) and g[0]["end"] == r["end"]
                  and g[0]["auto"] == r["auto"] and (abs(g[0]["start"] - r["start"]) <= h or (from_now(g[0]) and from_now(r)))), None)
        if g is None:
            groups.append([r])
        else:
            g.append(r)
    return groups


def measured(o: dict) -> str | None:
    """What was measured, in display units: "Lowest temperature 36°F"."""
    from bb import units
    v, k = o.get("value"), o.get("event_kind")
    words = {"temp_min": ("Lowest temperature", "temperature", None), "temp_max": ("Highest temperature", "temperature", None),
             "gust_max": ("Strongest gust", "speed", None), "wind_max": ("Strongest wind", "speed", None),
             "precip_total": ("Rain", "length", 2), "snow_total": ("Snow", "length", 1)}
    if v is None or k not in words or "no gust reported" in str(o.get("reason") or ""):
        return None
    name, kind, dec = words[k]
    return f"{name} {units.render(float(v), kind, dec)}"


def reason_words(reason) -> str:
    for r in settings()["reason_words"]:
        if r["has"] in str(reason or ""):
            return r["say"]
    return "The official record couldn't settle it."


def _said(scored: list[dict], order: list[str]) -> dict | None:
    """"""
    for issuer in ("desk_team", "quick_take"):
        at = {r["checkpoint"]: r for r in scored if r["issuer"] == issuer}
        cp = next((x for x in order if x in at), None)
        if cp:
            return {**at[cp], "by": "team" if issuer == "desk_team" else "quick"}
    return None


def _official(a: dict, said: dict, saved: list[dict]) -> dict:
    """What the Weather Service's forecast said when this number was made, and who was right (bb.officialcall)."""
    from bb import officialcall
    got = officialcall.for_event(saved, a["ev"], _when(said["made_utc"]))
    return {"official": None if got is None else {"words": got["words"], "yes": got["yes"], "right": got["yes"] == bool(said["y"] >= 0.5),
                                                  "made_utc": got["made_utc"]},
            "against_official": officialcall.verdict(said["p"], got, bool(said["y"] >= 0.5))}


def _row(a: dict, said: dict, scored: list[dict], outcome: dict, basis, saved: list[dict] = ()) -> dict:
    y, cp = said["y"], said["checkpoint"]
    at = {r["issuer"]: r for r in scored if r["checkpoint"] == cp}
    base = at.get("desk_baseline") if said["by"] == "team" else None
    bt = (said["p"] - y) ** 2
    verdict = None
    if base is not None:
        bb_ = (base["p"] - y) ** 2
        verdict = "same as the computer models" if abs(bt - bb_) < 1e-9 else (
            "closer than the computer models" if bt < bb_ else "further than the computer models")
    names = config.load("deskroom")["guidance_names"]
    guide = []
    for k, v in sorted(at.items()):
        sysname = k.split(":", 1)[1].replace("@desk", "") if k.startswith("guidance:") and k.endswith("@desk") else None
        if sysname and sysname != "baseline":       # the baseline already has its own column
            guide.append({"system": sysname, "name": names.get(sysname, sysname), "pct": _pct(v["p"])})
    quick = said["by"] == "quick"
    return {"case": a["case"], "event": a["event"], "question": a["question"], "wording": a["wording"],
            "date": said.get("date"), "checkpoint": cp, "lead_h": said.get("lead_h"),
            "team_pct": None if quick else _pct(said["p"]), "quick_pct": _pct(said["p"]) if quick else None,
            "quick_basis": basis if quick else None, "baseline_pct": None if base is None else _pct(base["p"]),
            "guidance": guide, "happened": bool(y >= 0.5), "measured": measured(outcome), "near_miss": bool(said.get("near")),
            "brier_team": None if quick else round(bt, 4), "verdict": verdict, "auto": a["auto"], "chat": a["chat"],
            **_official(a, said, saved)}


def record(root: Path, now: datetime) -> dict:
    """"""
    from bb import cards as _c, ledger, officialcall, scoring
    c, saved = settings(), officialcall.saved(root)
    order = list(c["checkpoints"])
    lines = ledger.read(root / "ledger")
    quick = quick_lines(root, lines)
    lines = lines + quick + scoring.guidance_lines(root / "ledger")
    basis = {q["event"]: q["basis"] for q in quick}
    outs = {ln["event"]: ln for ln in lines if ln.get("kind") == "outcome_event"}
    all_asks = asks(root)
    by_key: dict[str, list[dict]] = {}
    for ln in lines:                                    # one case at a time: every ask keeps its own number
        if ln.get("event"):
            by_key.setdefault(str(ln["event"]), []).append(ln)
    scored: dict[str, list[dict]] = {}
    for a in all_asks:
        for r in scoring.items(by_key.get(a["key"], []), root / "cases")[0]:
            if r["family"] == "desk":
                scored.setdefault(r["event"], []).append(r)
    follow, loose = follow_ups(root, all_asks)

    def counts_pct(a):
        """The answer that will count, by the scoring rule: the newest before the window, else the first after it opened."""
        for iss in ("desk_team", "quick_take"):
            ps = [ln for ln in by_key.get(a["key"], []) if ln.get("issuer") == iss and ln.get("status") == "ok"]
            if ps:
                return _pct((scoring.in_force(ps, a["start"]) or min(ps, key=lambda ln: _when(ln["made_utc"])))["p_raw"])
        return None

    cases, waiting, unscored, auto_unscored = [], [], [], 0
    for g in same_question(all_asks):
        said = {a["key"]: _said(scored.get(a["key"], []), order) for a in g}
        gave = [a for a in g if said[a["key"]]]
        last = g[-1]
        head = {"case": last["case"], "event": last["event"], "question": last["question"], "wording": last["wording"]}
        extra = {"times_asked": len(g), "follow_ups": [t for a in g for t in follow.get(a["case"], [])]}
        if gave:
            # the forecast in force: the newest of them made before the window (else the first after it opened)
            best = min(gave, key=lambda a: (order.index(said[a["key"]]["checkpoint"]),
                                            -_when(said[a["key"]]["made_utc"]).timestamp()))
            row = _row(best, said[best["key"]], scored[best["key"]], outs.get(best["key"], {}), basis.get(best["key"]), saved)
            row.update(extra, earlier=[{"case": a["case"], "asked_utc": _c.utc_text(_when(a["asked_utc"])),
                                        "pct": _pct(said[a["key"]]["p"]) if said[a["key"]] else counts_pct(a)}
                                       for a in g if a is not best],
                       still_open=[b["wording"] for b in all_asks if b["case"] == best["case"]
                                   and same_event(b, best) and b["end"] > now and b["event"] != best["event"]])
            cases.append(row)
            continue
        found = [outs[a["key"]] for a in g if a["key"] in outs]
        pct = next((p for p in (counts_pct(a) for a in reversed(g)) if p is not None), None)
        ends = _c.utc_text(last["end"])
        if last["end"] > now or not found:
            if not last["auto"]:
                waiting.append({**head, **extra, "ends_utc": ends, "over": last["end"] <= now, "pct": pct})
            continue
        if last["auto"]:
            auto_unscored += 1
            continue
        ok = next((o for o in found if o.get("status") == "verified"), None)
        why = ("Bluebird gave no odds for it, so there is nothing to score." if pct is None
               else reason_words(found[-1].get("reason")) if ok is None
               else "Its odds came too late, after the time window was well under way.")
        unscored.append({**head, **extra, "ends_utc": ends, "pct": pct, "why": why,
                         "happened": None if ok is None else bool(ok["hit"]), "measured": None if ok is None else measured(ok)})
    unscored += loose
    n = int(c["cases_max"])
    cases.sort(key=lambda r: (r["date"] or "", r["case"]), reverse=True)
    waiting.sort(key=lambda r: (r["ends_utc"], r["case"], r["event"]))
    unscored.sort(key=lambda r: (r["ends_utc"], r["case"] or ""), reverse=True)
    return {"cases": [r for r in cases if not r["auto"]][:n] + [r for r in cases if r["auto"]][:n],
            "waiting": waiting[:n], "unscored": unscored[:n], "auto_unscored": auto_unscored}


def follow_ups(root: Path, all_asks: list[dict]) -> tuple[dict[str, list[str]], list[dict]]:
    """"""
    framed = {_norm(a["question"]) for a in all_asks}
    cases = {a["case"] for a in all_asks}
    by_case: dict[str, list[str]] = {}
    loose = []
    for f in sorted((root / "requests").glob("*/*.json")):
        r = _read(f) or {}
        text = str(r.get("text") or "").strip()
        fc = r.get("forecast") or {}
        if fc.get("case") in cases:                     # a chat question saved as its own forecast (bb.chatcast)
            continue
        if not text or r.get("action", "ask") != "ask" or r.get("case") or text.lower().startswith("live test of"):
            continue
        links = [x.get("id") for x in r.get("links") or [] if x.get("tab") == "briefings"]
        case = (r.get("target") or {}).get("case") or next((x for x in links if x), None)
        if case in cases:
            by_case.setdefault(case, []).append(text)
        elif _norm(text) not in framed and r.get("status") in ("done", "failed"):
            loose.append({"case": None, "event": None, "question": text, "wording": None, "times_asked": 1, "follow_ups": [],
                          "ends_utc": r.get("sent_utc") or r.get("received_utc"), "pct": None, "happened": None,
                          "measured": None, "why": str(fc.get("why") or "")
                          or "This was answered in the chat before chat answers were saved as forecasts, so there is nothing to check."})
    return by_case, loose


def cases_card(now: datetime, root: Path, version: str | None = None, writer: str = "scoretab") -> dict:
    rec = record(root, now)
    rows = [r for r in rec["cases"] if not r["auto"]]
    past = [r for r in rows if r["quick_basis"] == "history"]
    rows = [r for r in rows if r["quick_basis"] != "history"]
    n = len(rows)
    count = {k: sum(1 for r in rows if (r["verdict"] or "").startswith(k)) for k in ("closer", "further", "same")}
    quick = sum(1 for r in rows if r["quick_pct"] is not None)
    line = "None of your questions has been scored yet."
    if n:
        asked = len({r["case"] for r in rows})         # one question can have two parts (any rain, half an inch)
        line = (f"{n} scored forecast{'s' if n != 1 else ''} from {asked} question{'s' if asked != 1 else ''} you asked: the forecasters were closer than the computer models on "
                f"{count['closer']}, further on {count['further']}, the same on {count['same']}.")
        if quick:
            line += f" {quick} had only a quick answer, so there is no team to compare."
    if past:
        line += f" {len(past)} more {'was' if len(past) == 1 else 'were'} answered from past years only and {'is' if len(past) == 1 else 'are'} not counted."
    return _card("scorecard/cases/latest", {**{k: v for k, v in rec.items()}, "line": line,
                                            "note": "Each question is scored once, with the last forecast made before its time "
                                                    "window (or the first one after it opened)."},
                 now, version, writer)


# ----- archive skill -----------------------------------------------------------------------------
def archive_card(now: datetime, root: Path, version: str | None = None, writer: str = "scoretab") -> dict | None:
    from bb import scorecard
    s = _read(root / "reports" / "scorecard" / "season.json")
    if not s:
        return None
    live = scorecard.live_summary(root / "reports" / "scorecard" / "live.json")
    doc = scorecard.card(s["archive"], live, now)
    return _card(doc["card_id"], doc["payload"], now, version, writer)


# ----- K-ville reliability -----------------------------------------------------------------------
def kville_backtest(root: Path) -> list[tuple[float, float]]:
    c = settings()
    iss, cp = str(c["kville_issuance"]), str(c["kville_checkpoint"])
    preds: dict[str, dict[str, float]] = {}
    with open(root / "data" / "backtest" / "fit" / "predictions.csv") as f:
        for r in csv.DictReader(f):
            if r["issuance"] == iss and r["checkpoint"] == cp and r["variant"] in ("A", "B"):
                preds.setdefault(r["night"], {})[r["variant"]] = float(r["p"])
    out = []
    with open(root / "data" / "backtest" / "nights.csv") as f:
        for r in csv.DictReader(f):
            p = preds.get(r["night"]) or {}
            y = r.get(f"y_krdu_{cp}")
            if r.get("usable") != "True" or not p or y in (None, ""):
                continue
            out.append((p.get("B", p.get("A")), float(y)))
    return out


def bins(pairs: list[tuple[float, float]], edges: list[float]) -> list[dict]:
    few = int(settings()["few_nights"])
    out = []
    for i in range(len(edges) - 1):
        lo, hi = edges[i], edges[i + 1]
        last = i == len(edges) - 2
        sel = [(p, y) for p, y in pairs if lo <= p < hi or (last and p == hi)]
        if not sel:
            out.append({"from_pct": round(100 * lo), "to_pct": round(100 * hi), "nights": 0,
                        "said_pct": None, "happened_pct": None, "happened": 0, "few_nights": True})
            continue
        said = sum(p for p, _ in sel) / len(sel)
        hap = sum(y for _, y in sel)
        out.append({"from_pct": round(100 * lo), "to_pct": round(100 * hi), "nights": len(sel),
                    "said_pct": round(100 * said), "happened_pct": round(100 * hap / len(sel)),
                    "happened": round(hap, 1), "few_nights": len(sel) < few})
    return out


def kville_card(now: datetime, root: Path, version: str | None = None, writer: str = "scoretab") -> dict | None:
    from bb import ledger, scoring
    edges = [float(x) for x in settings()["kville_bins"]]
    try:
        bt = kville_backtest(root)
    except OSError:
        return None
    live = [(r["p"], r["y"]) for r in scoring.kville_items(ledger.read(root / "ledger"))
            if r["issuer"] == "bb_baseline" and r["checkpoint"] == "afternoon"]
    payload = {"title": "K-ville: when we said X%, how often it froze",
               "backtest": {"nights": len(bt), "bins": bins(bt, edges),
                            "what": "2021-26 winters, 8 Jan to 18 Feb, the 4:22 pm odds against the airport (KRDU) "
                                    "reading at shift start; each winter forecast by a model fitted on the others. "
                                    "A 32 °F night counts as 0.9 of a freeze."},
               "live": {"nights": len(live), "bins": bins(live, edges) if live else [],
                        "what": "This season's 4:30 pm number against the grace call."},
               "note": "A well-calibrated forecast sits on the diagonal: said 30%, froze about 30%."}
    return _card("scorecard/kville/reliability", payload, now, version, writer, days=30)


# ----- seat report -------------------------------------------------------------------------------
def seat_report(root: Path) -> list[dict]:
    names = config.load("deskroom")["seat_names"]
    seats: dict[str, dict] = {}
    for d in sorted((root / "cases").glob("*/runs/d*")):
        staff = _read(d / "staff.json") or {}
        acc = _read(d / "accept.json") or {}
        for s in staff.get("seats", []):
            r = seats.setdefault(s["seat"], {"seat": s["seat"], "name": names.get(s["seat"], s["seat"]),
                                            "runs": 0, "moves": 0, "kept": 0, "overruled": 0, "stands": 0,
                                            "challenged": 0, "models": {}})
            r["runs"] += 1
            r["models"][s.get("model") or "default"] = r["models"].get(s.get("model") or "default", 0) + 1
        for m in acc.get("moves", []):
            r = seats.get(m.get("seat"))
            if r is None:
                continue
            r["moves"] += 1
            r["kept" if m.get("accepted") else "overruled"] += 1
            v = str(m.get("red_team") or "")
            if v:
                r["stands" if v == "stands" else "challenged"] += 1
    live = _read(root / "reports" / "scorecard" / "live.json") or {}
    rec = {}
    for row in live.get("binary", []):
        iss = str(row.get("issuer") or "")
        if iss.startswith("judgment:") and row.get("checkpoint") == "start":
            rec[iss.split(":", 1)[1]] = row
    out = []
    for name, r in sorted(seats.items(), key=lambda kv: -kv[1]["runs"]):
        j = rec.get(name) or {}
        r["gut_record"] = (j.get("collecting") or
                           (f"{j['n_cases']} cases, Brier {j['brier']:.3f}" if "brier" in j else "no scored cases yet"))
        r["models"] = [{"model": k, "runs": v} for k, v in sorted(r["models"].items())]
        out.append(r)
    return out


def seats_card(now: datetime, root: Path, version: str | None = None, writer: str = "scoretab") -> dict:
    return _card("scorecard/seats/report", {
        "title": "How each forecaster has done", "seats": seat_report(root),
        "note": "Kept and overruled are the Chief's decisions on each move; stands and challenged are the Red "
                "Team's verdicts. A forecaster's own-estimate record shows from 50 separate cases."}, now, version, writer)


# ----- weekly use --------------------------------------------------------------------------------
def _millions(x: float) -> str:
    m = x / 1e6
    return f"{m:.0f} million" if m >= 10 else f"{m:.1f} million" if m >= 0.1 else "under 0.1 million"


def usage_line(week: dict, ceiling: float | None, warn_at: float) -> tuple[str, float | None]:
    """"""
    parts = ", ".join(f"{g['label']} {_millions(g['tokens'])}" for g in week["groups"] if g["tokens"] > 0)
    line = (f"In the last 7 days Bluebird used {_millions(week['total'])} units of use (weighted tokens, "
            f"{week['sessions']} runs)" + (f": {parts}." if parts else "."))
    share = None
    if ceiling:
        share = week["total"] / float(ceiling)
        line += f" One weekly ceiling for everything, K-ville included: {_millions(ceiling)} ({share:.0%} used)."
        if share >= warn_at:
            line = ("Over the weekly ceiling. " if share >= 1 else "Near the weekly ceiling. ") + line
            if any(g["group"] == "unlabelled" and g["tokens"] > 0 for g in week["groups"]):
                line += " This includes runs from before 21 Dec's slim-down."
    else:
        line += " No weekly ceiling is set yet."
    return line, share


def usage_card(now: datetime, root: Path, version: str | None = None, writer: str = "scoretab") -> dict:
    from bb import budget
    cfg = budget._cfg()
    week = budget.week_by_group(now, cfg)
    k = cfg.get("weighted_tokens_per_weekly_pct")
    pct = round(week["total"] / float(k), 1) if k else None
    ucfg = config.load("usage")
    ceiling = ucfg.get("weekly_ceiling_weighted_tokens")
    line, share = usage_line(week, ceiling, float(ucfg.get("warn_at_share", 0.8)))
    return _card("scorecard/usage/week", {"weighted_tokens": week["total"], "sessions": week["sessions"],
                                          "weekly_pct": pct, "groups": week["groups"], "ceiling": ceiling,
                                          "ceiling_share": None if share is None else round(share, 3),
                                          "budget_pct": budget.ceiling_pct(now, cfg), "line": line},
                 now, version, writer, days=2)


def all_cards(now: datetime, root: Path | None = None, version: str | None = None, writer: str = "scoretab") -> list[dict]:
    """Every Scorecard card; one that fails is left out (the others still go)."""
    from bb import proof
    root = root or config.ROOT
    out = []
    for fn in (proof.card, cases_card, archive_card, kville_card, seats_card, usage_card):
        try:
            c = fn(now, root, version, writer)
        except Exception:  # noqa: BLE001
            c = None
        if c:
            out.append(c)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.scoretab", description=__doc__.splitlines()[0])
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    now = (datetime.strptime(a.now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if a.now
           else datetime.now(timezone.utc))
    for c in all_cards(now):
        print(json.dumps({"card_id": c["card_id"], "payload": c["payload"]}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
