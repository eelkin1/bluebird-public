"""The hourly watchdog calls `update`: once the trip has ended it fetches the reports and writes
`<out_dir>/<plan_id>.json`, re-fetching each hour until every report is in or `give_up_after` passes; a finished
receipt is never rewritten. bb.wants puts it on the trip's Past plans card (`receipt`). 
    python -m bb.receipt update [--now UTC] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from bb import config, net, units

NEAR_DEG = 0.05          # an event "at the trip's place" is within this many degrees of the plan's point
COVER = 0.8              # ... and its window covers at least this share of the trip (snow events only)


def cfg() -> dict:
    return config.load("receipts")


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def path_for(pid: str, root: Path | None = None) -> Path:
    return (root or config.ROOT) / cfg()["out_dir"] / f"{pid}.json"


def read(pid: str, root: Path | None = None) -> dict | None:
    p = path_for(pid, root)
    try:
        return json.loads(p.read_text()) if p.is_file() else None
    except ValueError:
        return None


# ----- what happened ------------------------------------------------------------------------------
def acis_url(sid: str, d0: date, d1: date) -> str:
    params = json.dumps({"sid": sid, "sdate": d0.isoformat(), "edate": d1.isoformat(), "elems": "snow"},
                        separators=(",", ":"))
    return config.load("outcomes")["acis_url"] + "?" + urlencode({"params": params})


def parse_reports(text: str) -> dict[str, dict]:
    """ACIS daily snowfall -> {date: {"snow_m": float|None, "trace": bool}}; missing days are absent."""
    out = {}
    for d, v in json.loads(text).get("data", []):
        v = str(v).strip()
        if v in ("M", "", "S"):
            continue
        if v == "T":
            out[d] = {"snow_m": 0.0, "trace": True}
        else:
            out[d] = {"snow_m": round(units.to_si(float(v.rstrip("AS")), "in", "length"), 5), "trace": False}
    return out


# ----- what we said -------------------------------------------------------------------------------
def said(plan: dict, root: Path) -> list[dict]:
    """Each desk briefing's published (desk_team) numbers for events at the plan's place that overlap the plan."""
    from bb import ledger
    lat, lon = float(plan["place"]["lat"]), float(plan["place"]["lon"])
    p0, p1 = _t(plan["start"]), _t(plan["end"])
    events: dict[str, dict] = {}
    for qf in sorted((root / "cases").glob("*/question.json")):
        try:
            q = json.loads(qf.read_text())
        except ValueError:
            continue
        for e in q.get("events", []):
            pl, w = e.get("place") or {}, e.get("window") or {}
            try:
                near = abs(float(pl["lat"]) - lat) <= NEAR_DEG and abs(float(pl["lon"]) - lon) <= NEAR_DEG
                overlap = _t(w["start_utc"]) < p1 and _t(w["end_utc"]) > p0
            except (KeyError, TypeError, ValueError):
                continue
            if near and overlap and str(e.get("variable", "")).startswith("snow"):
                cover = (min(_t(w["end_utc"]), p1) - max(_t(w["start_utc"]), p0)) / (p1 - p0)
                if cover >= COVER:          # the whole trip, not one day of it
                    events[f"{q['case']}:{e['id']}"] = e
    by_run: dict[str, dict] = {}
    for ln in ledger.read(root / "ledger"):
        if ln.get("kind") != "prediction" or ln.get("issuer") != "desk_team" or ln.get("status") != "ok":
            continue
        e = events.get(ln.get("event"))
        if e is None or _t(ln["made_utc"]) >= p1:
            continue
        r = by_run.setdefault(ln["run_id"], {"made_utc": ln["made_utc"], "items": []})
        th = e["threshold"]
        r["items"].append({"event": ln["event"], "variable": e.get("variable"), "op": th.get("op"),
                           "threshold_si": units.to_si(float(th["value"]), th.get("units") or "m", "length"),
                           "pct": int(ln["p_displayed"])})
    return sorted(by_run.values(), key=lambda r: r["made_utc"])


def _amount(m: float | None, trace: bool = False) -> str:
    if trace:
        return "a trace"
    if m is None:
        return "not reported"
    x = units.from_si(m, "length", "inch")
    return f"{x:.1f} in"


def _line_words(it: dict) -> str:
    v = it.get("variable") or ""
    if v.startswith("snow") and it["op"] in (">=", ">"):
        x = units.from_si(it["threshold_si"], "length", "inch")
        return "any snow" if x < 0.15 else f"{x:.0f} in or more" if abs(x - round(x)) < 0.05 else f"{x:.1f} in or more"
    return it["event"].split(":")[-1]


def _when(t: str, tz: str) -> str:
    x = _t(t).astimezone(ZoneInfo(tz))
    return f"{x:%a} {x.day} {x:%b}, {x.strftime('%I').lstrip('0')}:{x:%M} {x.strftime('%p').lower()}"


def compose(rc: dict, plan: dict, said_rows: list[dict], reports: dict[str, dict], complete: bool,
            now: datetime) -> dict:
    """The receipt record: code's words and numbers only."""
    tz = rc.get("tz", "America/New_York")
    zone = "ET" if tz == "America/New_York" else tz.split("/")[-1]
    place = plan["place"]["name"].split(",")[0]
    lines = []
    start = _t(plan["start"])
    by_line: dict[float, list[tuple[str, int]]] = {}
    for r in said_rows:
        for i in r["items"]:
            by_line.setdefault(round(i["threshold_si"], 5), []).append((r["made_utc"], i["pct"]))
    for thr, pts in sorted(by_line.items()):
        steps = [pts[0]] + [b for a, b in zip(pts, pts[1:]) if b[1] != a[1]]
        last = max((x for x in pts if _t(x[0]) < start), default=None, key=lambda x: x[0])
        words = []
        for k, (t, pct) in enumerate(steps):
            day = _t(t).astimezone(ZoneInfo(tz))
            words.append(f"{pct}% {day:%a} {day.day} {day:%b}" if k == 0 or k == len(steps) - 1 else f"{pct}% {day:%a}")
        tail = f" (last word before the trip: {last[1]}%, {_when(last[0], tz)} {zone})" if last else ""
        lines.append(f"We said, for {_line_words({'variable': 'snow', 'op': '>=', 'threshold_si': thr})}: "
                     + ", then ".join(words) + tail + ".")
    if not said_rows:
        lines.append("No desk briefing was asked for this trip, so there is nothing to grade.")
    days = []
    total, missing = 0.0, []
    for d in rc["reports"]:
        dd = date.fromisoformat(d)
        rep = reports.get(d)
        if rep is None:
            missing.append(f"{dd:%a}")
            days.append(f"{dd:%a} not reported")
        else:
            total += rep["snow_m"] or 0.0
            days.append(f"{dd:%a} {_amount(rep['snow_m'], rep['trace'])}")
    inner = sum((reports.get(d) or {}).get("snow_m") or 0.0 for d in rc.get("inner_reports") or [])
    any_trace = any((reports.get(d) or {}).get("trace") for d in rc["reports"])
    tot = (f"{_amount(total)} of snow in total" if total > 0 else "only a trace of snow" if any_trace
           else "no snow")
    lines.append(f"What happened: {tot}, at {rc['station_words']}. "
                 f"Its 7 am reports: {'; '.join(days)}. They cover {rc['covers']}.")
    verdicts = []
    for t_si in sorted(by_line):
        words = _line_words({"variable": "snow", "op": ">=", "threshold_si": t_si})
        thr = t_si - 1e-9
        if inner > 0 and inner >= thr:                    # reports wholly inside the trip already reach it
            verdicts.append(f"{words}: yes")
        elif missing:
            verdicts.append(f"{words}: not known ({', '.join(missing)} not reported)")
        elif not (total > 0 and total >= thr):            # even the wider span falls short
            verdicts.append(f"{words}: no")
        else:
            verdicts.append(f"{words}: can't tell (the snow came at the edges of the trip)")
    if verdicts:
        lines.append("So: " + "; ".join(verdicts) + ".")
    return {"schema": "receipt.v1", "plan_id": plan["id"], "title": f"How {place} turned out",
            "lines": lines, "said": said_rows, "reports": reports, "station": rc["station"],
            "total_snow_m": round(total, 5), "inner_snow_m": round(inner, 5), "missing": missing, "complete": complete,
            "written_utc": _utc(now)}


def update(now: datetime, root: Path | None = None, get=None, dry_run: bool = False) -> list[str]:
    """Write or refresh every configured receipt whose trip has ended. Returns what changed (plan ids)."""
    from bb import plans, tripreceipt
    root = root or config.ROOT
    reg = plans.read_registry(root)
    changed = []
    for rc in cfg().get("receipts") or []:
        plan = reg.get(rc["plan"])
        if not plan or _t(plan["end"]) > now:
            continue
        old = read(rc["plan"], root)
        if old and old.get("complete"):
            continue
        d0, d1 = date.fromisoformat(rc["reports"][0]), date.fromisoformat(rc["reports"][-1])
        fetch = get or (lambda url: net.default().get(url, cache=False))
        try:
            reports = parse_reports(fetch(acis_url(rc["station"], d0, d1)).decode("utf-8", "replace"))
        except (OSError, ValueError, KeyError) as e:       # asked again next hour; the other trips' receipts still go ahead
            print(f"bb.receipt: {rc['plan']}: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        reports = {d: v for d, v in reports.items() if d in rc["reports"]}
        give_up = now.astimezone(ZoneInfo(rc.get("tz", "America/New_York"))).date() > date.fromisoformat(rc["give_up_after"])
        complete = all(d in reports for d in rc["reports"]) or give_up
        rec = tripreceipt.beside(compose(rc, plan, said(plan, root), reports, complete, now), plan, root)
        if old and {k: old.get(k) for k in ("lines", "complete")} == {k: rec[k] for k in ("lines", "complete")}:
            continue
        if not dry_run:
            p = path_for(rc["plan"], root)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(rec, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        changed.append(rc["plan"])
    return changed + (tripreceipt.update(now, root, dry_run=dry_run) if get is None else [])


def card_part(pid: str, root: Path | None = None) -> dict | None:
    """What bb.wants puts on the trip's card: {title, lines, complete, written_utc} or None."""
    r = read(pid, root)
    if not r:
        return None
    return {k: r.get(k) for k in ("title", "lines", "complete", "written_utc", "rows")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.receipt")
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("update")
    u.add_argument("--now")
    u.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    now = _t(a.now) if a.now else datetime.now(timezone.utc)
    try:
        ch = update(now, dry_run=a.dry_run)
    except (OSError, ValueError, KeyError) as e:
        print(f"bb.receipt: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(json.dumps({"changed": ch}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
