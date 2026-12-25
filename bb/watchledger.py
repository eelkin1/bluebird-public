"""The Standing Watch's numbers into the ledger (level 5.3 segment 2, JC-181).

Replan addendum 5.3: "The Scorekeeper scores every number the desk issues ... Standing Watch cases
and fizzles ... WeatherNext is scored as its own issuer." Review 4.5 S9: WPC's snow odds are kept
as shown so they can be scored beside NBM and GEFS.

    python -m bb.watchledger --run RUN --screen watch/runs/mX.json [--root ledger] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from bb import cards, config, ledger, watch

GROUP_TRUTH = {"ice_hi": "ice"}         # ice_hi shares the freezing-rain truth proxy (JC-37)


def _lead(rec: dict, day: str) -> int:
    return (date.fromisoformat(day) - date.fromisoformat(rec["local_date"])).days


def lines(rec: dict) -> list[dict]:
    made = rec["at_utc"]
    out = []
    listed = config.load("places")["places"]
    at = {q["id"]: {k: q[k] for k in ("name", "lat", "lon", "snow_station") if q.get(k) is not None}
          for q in rec.get("places", []) if isinstance(q, dict) and q.get("id") not in listed and q.get("lat") is not None}

    def pred(issuer, event, frame, p=None, **extra):
        if frame.get("place") in at:
            frame = {**frame, "at": at[frame["place"]]}
        ln = {"kind": "prediction", "issuer": issuer, "event": event, "made_utc": made,
              "screen_run": rec["run"], "frame": frame, **extra}
        if p is None and "quantiles" not in extra and "said" not in extra:
            return {**ln, "status": "gap"}
        return {**ln, "status": "ok", **({} if p is None else {"p_raw": round(float(p), 4)})}

    old = {k["source"] for k in rec.get("kept") or []}       # an earlier reading shown again is no new forecast by that model
    twice = {q["id"] for q in rec.get("places", []) if isinstance(q, dict) and q.get("covered_by")}   # scored at its home base
    words = watch.wind_words(rec)
    unseen = rec.get("station_wires", [])
    for w in rec.get("wires", []) + rec.get("shown", []) + unseen:
        if w["place"] in twice:
            continue
        g = w["group"]
        frame = {"type": "screen_day", "place": w["place"], "date": w["date"], "group": GROUP_TRUTH.get(g, g)}
        ev = f"watch:{w['place']}:{w['date']}:{g}"
        lead = _lead(rec, w["date"])
        if g != "wind" or (w["place"], w["date"]) not in words:
            out.append(pred("watch_screen", ev, frame, w.get("p"), lead_days=lead, line=w.get("line"),
                            source=w.get("source"), tuned=w.get("line") is not None, **({"on_screen": False} if w in unseen else {})))
        if w.get("nbm_p") is not None and "nbm" not in old:
            out.append(pred("nbm", ev, frame, w["nbm_p"], lead_days=lead))
        if w.get("source") == "gefs" and w.get("p") is not None and "gefs" not in old:
            out.append(pred("gefs", ev, frame, w["p"], lead_days=lead))
    in_town = watch.towns(rec) - twice

    def windy(place: str, d: str) -> tuple:
        return f"watch:{place}:{d}:wind", {"type": "screen_day", "place": place, "date": d, "group": "wind"}
    near = {q["id"] for q in rec.get("places", []) if q["id"] in in_town and watch.wind_airports(q)}
    asked = {(p, d) for p, ds in (rec.get("nws_gusts") or {}).items() for d in ds} | set(words)
    for place, d in sorted(k for k in asked if k[0] in in_town):
        said = (place, d) in words
        out.append(pred("nws_wind", *windy(place, d), lead_days=_lead(rec, d), said=said, **({"words": words[(place, d)]} if said else {})))
        if place not in near:
            out.append(pred("airports_wind", *windy(place, d), lead_days=_lead(rec, d), reason="not tested here"))
    for x in rec.get("airport_wind") or []:
        out.append(pred("airports_wind", *windy(x["place"], x["date"]), x["p"], lead_days=_lead(rec, x["date"]), said=x["said"]))
    for x in rec.get("town_wind") or []:          # the tested chance for tomorrow (JC-FL-4), high or low, on a card or not
        out.append(pred("town_wind", *windy(x["place"], x["date"]), x["p"], lead_days=_lead(rec, x["date"]), gust_ms=x["gust_ms"], blend=x["blend"]))
    from bb import snowstart, tripscore
    for b in rec.get("blend_days", []):
        for hz in ("snow_lo", "snow_hi"):
            g = tripscore.group_of(b["place"], hz)
            v = {c: x.get(hz) for c, x in b["votes"].items() if x.get(hz) is not None}
            if not g or not v:
                continue
            frame = {"type": "screen_day", "place": b["place"], "date": b["date"], "group": g}
            ev = f"watch:{b['place']}:{b['date']}:{g}"
            if b.get("at"):                  # an inland station outside config/places.yaml: checked at its own snow station
                frame["at"] = b["at"]
            kw = {"lead_days": b["lead_days"], "families": sorted(v), "untested": True}
            for c, p in v.items():
                out.append(pred(f"ens_{c}", ev, frame, p, **kw))
            out.append(pred("ens_avg", ev, frame, snowstart.ensemble_mean(v), **kw))
            sp = {c: x.get(hz) for c, x in (b.get("votes_split") or {}).items() if x.get(hz) is not None and c in v}
            for c, p in sp.items():
                out.append(pred(f"ens_{c}_split", ev, frame, p, **kw))
            if sp:
                out.append(pred("ens_avg_split", ev, frame, snowstart.ensemble_mean(v | sp), **kw))
            for c, ws in (b.get("votes_ways") or {}).items():
                for w, x in ws.items():
                    if x.get(hz) is not None:
                        out.append(pred(f"ens_{c}_{w}", ev, frame, x[hz], **kw))
            sh = (b.get("nbm") or {}).get(hz)
            if sh is not None:
                out.append(pred("ens_half", ev, frame, snowstart.combine(v, sh)[0], **kw))
    seen = set()
    out = [ln for ln in out if not ((ln["issuer"], ln["event"]) in seen or seen.add((ln["issuer"], ln["event"])))]

    pl = config.load("places")["places"]
    screened = {q["id"]: q for q in rec.get("places", []) if isinstance(q, dict) and q.get("id")}
    for place, doc in (rec.get("wpc_shown") or {}).items():
        if not isinstance(doc, dict):
            continue
        st = pl.get(place, {})
        sc = screened.get(place, {})
        station = "K" + str(st["asos"]).upper() if st.get("asos") else (place.upper() if st else "")
        for per in doc.get("periods", []):
            for hz, var in (("snow", "snow_depth_new"), ("ice", "ice_accretion")):
                for row in per.get(hz, []):
                    ev = {"id": f"{hz}{row['label_in']}", "variable": var, "statistic": "total",
                          "threshold": {"op": ">=", "units": "m", "value": row["threshold_m"]},
                          "place": {"kind": "station", "station": station,
                                    "name": st.get("name") or sc.get("name", place),
                                    "lat": st.get("lat", sc.get("lat")), "lon": st.get("lon", sc.get("lon"))},
                          "window": {"start_utc": per["start_utc"], "end_utc": per["end_utc"],
                                     "tz": st.get("tz", "America/New_York")}}
                    key = f"wpc:{place}:{per['start_utc'][:13]}:{hz}:{row['label_in']}"
                    out.append(pred("wpc", key, {"type": "event", "event": ev}, row.get("p"),
                                    cycle_utc=doc.get("cycle_utc")))

    for place, doc in (rec.get("wn3") or {}).items():
        if not isinstance(doc, dict):                  # the "label" entry
            continue
        place = doc.get("station") or place             # scored where it was read
        for d in doc.get("days", []):
            if d.get("hours", 0) < 24:                  # a partial day isn't the day's extreme
                continue
            lead = _lead(rec, d["date"])
            if lead < 1:
                continue
            for k, med, outer, q in (("high", "high_k", "high_p90_k", "90"), ("low", "low_k", "low_p10_k", "10")):
                if d.get(med) is None:
                    continue
                qs = {"50": d[med]} | ({q: d[outer]} if d.get(outer) is not None else {})
                out.append(pred("wn3_shown", f"wn3:{place}:{d['date']}:{k}",
                                {"type": "screen_day", "place": place, "date": d["date"], "group": k},
                                quantiles=qs, lead_days=lead, init_utc=doc.get("init_utc")))

    for c in rec.get("cards", []):
        out.append(pred("watch_card", f"card:{c['id']}",
                        {"type": "screen_span", "place": c["place"], "first": c["first"], "last": c["last"],
                         "group": GROUP_TRUTH.get(c["group"], c["group"])},
                        c.get("p_max"), level=c.get("level"), source=c.get("source")))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.watchledger", description=__doc__.splitlines()[0])
    ap.add_argument("--run", required=True)
    ap.add_argument("--screen", type=Path, required=True)
    ap.add_argument("--root", type=Path, default=config.ROOT / "ledger")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    rec = json.loads(a.screen.read_text())
    done = {(ln.get("issuer"), ln.get("event"), ln.get("screen_run")) for ln in ledger.read(a.root)
            if ln.get("kind") == "prediction" and ln.get("screen_run")}
    new = [ln for ln in lines(rec) if (ln["issuer"], ln["event"], ln["screen_run"]) not in done]
    if not new:
        print("watchledger: nothing new")
        return 0
    if a.dry_run:
        print(f"watchledger: {len(new)} lines (dry run)")
        return 0
    p = ledger.append(new, a.run, datetime.now(timezone.utc), root=a.root)
    print(f"watchledger: {len(new)} lines -> {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
