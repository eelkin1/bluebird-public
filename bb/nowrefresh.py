"""The 7:12 am run screens the next 10 days once a day (bb.watch, the replay's fixed runs: NBM core 06Z, qmd
00Z, GEFS 00Z) and is the only run that opens, closes or pushes a case. This refresh re-runs the same screen
on the newest runs out now (NBM core every hour, qmd 00/12Z, GEFS every 6 h, WeatherNext and WPC as cached
or posted) and rewrites the Now tab's Standing Watch and WeatherNext cards with the new numbers and an
"updated" line. What it never does:

- push, or count as a screen: the screen gets no previous screen on its footing, so no Heads-up or model
  shift comes from a refresh (the two-screens rule is a two-mornings rule, section 18);
- close a morning case: one whose odds fell below its line stays on the Now tab, saying so, until the
  next 7:12 am check. A wire that rises over its line between checks shows as a new Watching card, and that
  card goes again if it falls back before the check (the check never knew it, so nothing else would remove it);
- write the ledger or the scores (scored issuances stay the 7:12 am ones).

Inputs that haven't changed cost nothing: GEFS (31 members) is fetched only when a newer run is out, and
when no card changed there is no record, no batch and no commit.

    python -m bb.nowrefresh run --run RUN [--at UTC] [--batch out/now_batch.json] [--root DIR]

Prints one JSON line: {changed, batch, record, runs, skipped?}. Records: watch/refresh/<run>.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config, watch, watchcards  # noqa: E402

TZ = ZoneInfo("America/New_York")


def rcfg() -> dict:
    return config.load("tripwires")["watch"]["refresh"]


def out_dir(root: Path | None = None) -> Path:
    return (root or config.ROOT) / rcfg()["out_dir"]


def last_refresh(root: Path | None = None) -> dict | None:
    d = out_dir(root)
    names = sorted(d.glob("*.json")) if d.exists() else []
    return json.loads(names[-1].read_text()) if names else None


def morning_busy(now: datetime, root: Path | None = None) -> bool:
    """Today's 7:12 am run has claimed its slot recently and isn't done: it is writing these cards."""
    d = (root or config.ROOT) / "ops" / "runs" / "dispatch"
    day = now.astimezone(TZ).strftime("%Y%m%d")
    for p in sorted(d.glob("m*.json")) if d.exists() else []:
        try:
            st = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if st.get("slot") != f"dm-{day}" or st.get("step") == "done":
            continue
        t = cards.parse_utc(st.get("updated_utc") or "", "updated_utc") if st.get("updated_utc") else None
        if t and now - t <= timedelta(minutes=int(rcfg()["morning_busy_minutes"])):
            return True
    return False


def _range(first: str, last: str) -> list[str]:
    a, b = date.fromisoformat(first), date.fromisoformat(last)
    return [(a + timedelta(days=i)).isoformat() for i in range((b - a).days + 1)]


def carry(rec: dict, morning: dict | None, today: date) -> None:
    """The morning's decisions stand between checks: a Heads-up stays a Heads-up, an official or shift line
    stays, and an open case that fell below its line stays open, with its current odds, until 7:12 am."""
    mc = {c["id"]: c for c in (morning or {}).get("cards", []) if c.get("level") in ("watching", "heads_up")}
    ids = set()
    for c in rec["cards"]:
        ids.add(c["id"])
        m = mc.get(c["id"])
        if not m:
            c["new_since_check"] = True
            continue
        if m["level"] == "heads_up":
            c["level"] = "heads_up"
        for k in ("shift", "official"):
            if k in m and k not in c:
                c[k] = dict(m[k], at_check=True) if k == "shift" else m[k]
    wires = {(w["place"], w["group"], w["date"]): w for w in rec.get("wires", [])}
    screened = {p["id"] for p in rec.get("places", [])}
    for cid, m in sorted(mc.items()):
        if cid in ids or m["last"] < today.isoformat():
            continue
        if m["place"] not in screened:
            rec.setdefault("left", []).append(m)
            continue
        ps = [wires[(m["place"], m["group"], d)] for d in _range(m["first"], m["last"])
              if (m["place"], m["group"], d) in wires]
        top = max(ps, key=lambda w: w["p"]) if ps else None
        c = dict(m, p_max=top["p"] if top else None, below_line=True)
        for k in ("airport", "airport_words", "town", "storm"):       # said while it holds; then the case would be on the screen itself
            c.pop(k, None)
        if top and top.get("partial"):
            c["rest_of_day"] = True
        if c.get("shift"):
            c["shift"] = dict(c["shift"], at_check=True)
        rec["cards"].append(c)


# a gap in one of these can't hide a case: they only feed the trip lines, the scorecard and WeatherNext's own card
SAFE_GAPS = ("trip ", "blend ", "wn3 ", "tide ", "rain ", "town wind")


def drop(rec: dict, morning: dict | None, now: datetime, root: Path) -> None:
    """Cases a refresh opened since a morning check that no check adopted and that are off the screen now"""
    if any(not str(g).startswith(SAFE_GAPS) for g in rec.get("gaps", [])):
        return
    first = f"{now.astimezone(timezone.utc) - timedelta(days=int(rcfg()['drop_days'])):%Y%m%d}"
    d = out_dir(root)
    mine: dict[str, dict] = {}
    for p in sorted(d.glob("*.json")) if d.exists() else []:
        if p.stem[1:9] < first:
            continue
        try:
            old = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        for c in old.get("cards", []):
            if c.get("new_since_check"):
                mine[c["id"]] = c
            else:
                mine.pop(c["id"], None)
        for cid in old.get("dropped", []):
            mine.pop(cid, None)
    keep = {c["id"] for c in rec["cards"] + (morning or {}).get("cards", []) + rec.get("left", [])}
    today = now.astimezone(TZ).date().isoformat()
    gone = [c for cid, c in sorted(mine.items()) if cid not in keep and c["last"] >= today]
    if gone:
        rec["dropped"] = [c["id"] for c in gone]
        rec["left"] = rec.get("left", []) + gone


def _cycles(rec: dict) -> dict:
    """The runs behind the numbers, for the "updated" line and the record."""
    runs: dict[str, str] = {}
    for k, v in rec.get("odds_cycles", []):
        runs.setdefault(k, v)
    for pid, w in (rec.get("wn3") or {}).items():
        if isinstance(w, dict) and w.get("init_utc"):
            runs.setdefault("wn3", w["init_utc"])
    return runs


def updated_text(now: datetime, runs: dict) -> str:
    t = now.astimezone(TZ)
    bits = []
    for key, label in (("nbm_core", "NBM"), ("nbm_qmd", "NBM 10-day"), ("gefs", "GEFS"), ("wn3", "WeatherNext")):
        v = runs.get(key)
        if v:
            bits.append(f"{label} {v[-3:-1]}Z")
    return f"Updated {t:%-I:%M %p} ET".replace("AM", "am").replace("PM", "pm") + \
        (f" ({', '.join(bits)})" if bits else "") + ". Cases open and close at the 7:12 am check." + \
        (" Today's gust has no number until the morning check (only whole windows count)." if t.hour >= 7 else "")


def fingerprint(batch_cards: list[dict]) -> str:
    """"""
    rows = sorted((c["card_id"], {k: v for k, v in c["payload"].items() if k != "updated"}) for c in batch_cards)
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:16]


def compute(now: datetime, run: str, src: watch.Sources, root: Path | None = None,
            morning: dict | None = None) -> dict:
    today = now.astimezone(TZ).date()
    morning = morning if morning is not None else watch.latest(root)
    stub = dict(morning or {}, local_date=None, wires=[], flags=[])   # case ids only: no Heads-up, no shift
    rec = watch.screen(now, run, src, root, prev=stub)
    rec["kind"] = "now_refresh"
    rec["morning"] = (morning or {}).get("run")
    rec["jumps"] = []
    carry(rec, morning, today)
    watch.rain_storms(rec["cards"], rec.get("places") or [], src, rec["gaps"], today)      # the cases carried from the morning
    watch.save_pull(rec, src)
    return rec


def _odds_cycles(rows: list[dict]) -> list[tuple[str, str]]:
    out = []
    for r in rows:
        c = str(r.get("cycle") or "")
        parts = c.split()
        if parts[:1] == ["core"] and len(parts) >= 4:
            out += [("nbm_core", parts[1]), ("nbm_qmd", parts[3])]
        elif parts[:1] == ["gefs"] and len(parts) >= 2:
            out.append(("gefs", parts[1]))
    return out


def build_cards(rec: dict, now: datetime, slot: str, root: Path | None = None) -> list[dict]:
    upd = updated_text(now, _cycles(rec))
    out = watchcards.build(rec, None, slot, now, refresh={"updated": upd})
    try:
        out += watchcards.spot_cards(rec, slot, now, upd, root)
    except Exception:  # noqa: BLE001 - a place's card must never stop the refresh
        pass
    try:
        from bb import modelcards
        out += modelcards.build(rec.get("places") or [], now, slot, root)
    except Exception:  # noqa: BLE001 - a by-model card must never stop the refresh
        pass
    try:            # step 4 V4: each case's chance over time (the hours charts are written by file: bb.watchdog step_charts)
        from bb import pictures
        pictures.attach(out, rec, now, root)
    except Exception:  # noqa: BLE001 - a picture must never stop the refresh
        pass
    return out


def _note_runs(root: Path, now: datetime, runs: dict) -> None:
    """Scratch for this session only (out/ isn't committed): the runs this refresh used, every hour."""
    try:
        p = root / "out" / "now_runs.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"at_utc": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "runs": runs}))
    except OSError:
        pass


def run(now: datetime, run_id: str, root: Path | None = None, batch: Path | None = None,
        src: watch.Sources | None = None) -> dict:
    root = root or config.ROOT
    if morning_busy(now, root):
        return {"changed": False, "skipped": "the 7:12 am run is writing the Now tab", "batch": None, "record": None}
    from bb import tripgefs
    prev = last_refresh(root)
    if src is None:
        src = watch.live_sources(refresh_at=now, keep=watch.ens_keep(now, root))
        live_gefs = src.gefs

        def gefs(d: date, pts: dict) -> list[dict]:
            from bb import net
            s = net.default()

            def exists(u: str) -> bool:
                try:
                    s.get(u, None, cache=False)
                    return True
                except OSError:
                    return False
            r = tripgefs.refresh_run(now, exists)
            old = (prev or {}).get("gefs") or {}
            key = r.strftime("%Y%m%dT%HZ") if r else None
            if key and old.get("run") == key and old.get("pts") == sorted(pts) and old.get("date") == d.isoformat():
                return old["rows"]
            return live_gefs(d, pts)
        src.gefs = gefs
    nbm_rows: list[dict] = []
    gefs_rows: list[dict] = []
    src = watch.with_last_good(src, now, root)
    nbm0, gefs0 = src.nbm, src.gefs

    def nbm(d: date, pts: dict) -> list[dict]:
        nbm_rows[:] = nbm0(d, pts)
        return nbm_rows

    def gefs2(d: date, pts: dict) -> list[dict]:
        gefs_rows[:] = gefs0(d, pts)
        return gefs_rows
    src.nbm, src.gefs = nbm, gefs2
    rec = compute(now, run_id, src, root)
    drop(rec, watch.latest(root), now, root)
    rec["odds_cycles"] = _odds_cycles(nbm_rows[:1]) + _odds_cycles(gefs_rows[:1])
    runs = _cycles(rec)
    _note_runs(root, now, runs)   # bb.datastatus reads this in the same session (the sweep's ops/data/status card)
    today = now.astimezone(TZ).date()
    slot = f"nr-{today:%Y%m%d}"
    built = build_cards(rec, now, slot, root)
    fp = fingerprint(built)
    rec["fingerprint"] = fp
    rec["runs"] = runs
    if gefs_rows and runs.get("gefs"):
        rec["gefs"] = {"run": runs["gefs"], "pts": sorted({r["place"] for r in gefs_rows if r.get("place")}),
                       "date": today.isoformat(), "rows": gefs_rows}
    keepalive = False
    if prev and prev.get("fingerprint") == fp and not rec.get("ens_pull"):    # a new pull is always kept
        t = cards.parse_utc(prev["at_utc"], "at_utc") if prev.get("at_utc") else None
        if t and now - t < timedelta(hours=float(rcfg()["keepalive_h"])):
            return {"changed": False, "batch": None, "record": None, "runs": runs}
        keepalive = True
        rec = {k: rec[k] for k in ("schema", "kind", "run", "at_utc", "local_date", "morning", "fingerprint", "runs",
                                   "gefs", "last_good") if k in rec}
        rec["keepalive"] = True
    d = out_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{run_id}.json"
    path.write_text(json.dumps(rec, sort_keys=True, default=str, separators=(",", ":")) + "\n")   # compact: hourly
    out = {"changed": not keepalive, "record": str(path.relative_to(root)), "runs": runs, "batch": None}
    if not keepalive:
        out["answers"] = watch.write_answers(rec, root)     # step 3 3.1: the trips' answer records
    if batch is not None and not keepalive:
        batch.parent.mkdir(parents=True, exist_ok=True)
        batch.unlink(missing_ok=True)
        for c in built[: cards.MAX_WRITES]:
            cards.add_to_batch(batch, c)
        out["batch"] = str(batch.relative_to(root)) if batch.is_relative_to(root) else str(batch)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.nowrefresh", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--run", required=True)
    r.add_argument("--at")
    r.add_argument("--batch", default="out/now_batch.json")
    r.add_argument("--root")
    a = ap.parse_args(argv)
    root = Path(a.root) if a.root else config.ROOT
    now = cards.parse_utc(a.at, "--at") if a.at else datetime.now(timezone.utc).replace(microsecond=0)
    print(json.dumps(run(now, a.run, root, root / a.batch)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
