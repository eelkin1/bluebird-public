"""Level 4.4a segment 2: the year-round WeatherNext pull (bb.yrpull wn3; prereg amendment 1)."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone

from bb import yrpull


class Fake:
    """BigQuery answering temperature_2m p10/p50/p90; runs listed in `have` exist."""

    def __init__(self, have, est=300_000_000_000, billed=27_000_000):
        self.have, self.est, self.billed, self.queries = have, est, billed, []

    def request(self, method, url, *, body=None, **kw):
        b = json.loads(body)
        q = b["query"]
        if b["dryRun"]:
            return json.dumps({"totalBytesProcessed": str(self.est)}).encode()
        self.queries.append(q)
        init = q.split("TIMESTAMP('")[1][:13]
        if "-71.0" not in q:              # only KBOS's cell exists in this fake
            init = "none"
        maxh = int(re.search(r"f.hours <= (\d+)", q).group(1))
        cols = ["temperature_2m_p10", "temperature_2m_p50", "temperature_2m_p90"]
        rows = [["42.4", "-71.0", str(h), "280", "281", "283"] for h in range(1, maxh + 1)] if init in self.have else []
        return json.dumps({"jobComplete": True, "totalBytesProcessed": str(self.billed), "totalBytesBilled": str(self.billed),
                           "schema": {"fields": [{"name": f} for f in ["cell_lat", "cell_lon", "hours"] + cols]},
                           "rows": [{"f": [{"v": v} for v in r]} for r in rows]}).encode()


def test_issue_and_run_choice_follow_dst():
    # 15:00 EST = 20Z: the 12Z run (arrives 19:45Z) is in; 15:00 EDT = 19Z: 12Z not yet, so 06Z.
    w = yrpull.issue_utc(date(2025, 1, 15), "KBOS")
    s = yrpull.issue_utc(date(2025, 7, 15), "KBOS")
    assert w == datetime(2025, 1, 15, 20, tzinfo=timezone.utc) and s == datetime(2025, 7, 15, 19, tzinfo=timezone.utc)
    assert [i.hour for i in yrpull.wn3_inits(w)] == [12, 6]
    assert [i.hour for i in yrpull.wn3_inits(s)] == [6, 0]
    assert yrpull.end_of_day2_utc(date(2025, 1, 15), "KBOS") == datetime(2025, 1, 18, 5, tzinfo=timezone.utc)


def test_pull_fallback_missing_resume(tmp_path, monkeypatch):
    days = [date(2025, 1, 3), date(2025, 1, 6)]
    monkeypatch.setattr(yrpull.yrframe, "days", lambda thin=False, cfg=None: days)
    fake = Fake({"2025-01-03 12", "2025-01-06 06"})
    rep = yrpull.run_wn3("y20261212T130000Z", session=fake, out=tmp_path)
    assert (rep["ok"], rep["missing"], rep["error"], rep["remaining"]) == (2, 2, 0, 0), rep
    recs = [json.loads(x) for x in (tmp_path / "y20261212T130000Z.jsonl").read_text().splitlines()]
    ok = {(r["station"], r["issue_day"]): r for r in recs if r["status"] == "ok"}
    a, b = ok[("KBOS", "2025-01-03")], ok[("KBOS", "2025-01-06")]
    assert a["init"] == "2025-01-03T12Z" and not a["fallback"] and a["hours"] == [1, 65]
    assert b["init"] == "2025-01-06T06Z" and b["fallback"] and b["hours"] == [1, 71]
    assert {r["station"] for r in recs if r["status"] == "missing"} == {"KRDU"}            # fake has no KRDU cell
    again = yrpull.run_wn3("y20261212T140000Z", session=fake, out=tmp_path)
    assert again["remaining"] == 0 and "earlier run finished" in again["result"]


def test_billed_stop(tmp_path, monkeypatch):
    monkeypatch.setattr(yrpull.yrframe, "days", lambda thin=False, cfg=None: [date(2025, 1, 3), date(2025, 1, 6)])
    rep = yrpull.run_wn3("y1", session=Fake({"2025-01-03 12"}, billed=2_000_000_000), out=tmp_path)
    assert rep["error"] == 1 and rep["ok"] == 0 and rep["remaining"] == 4


def test_old_missing_rows_are_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(yrpull.yrframe, "days", lambda thin=False, cfg=None: [date(2025, 1, 3)])
    (tmp_path / "old.jsonl").write_text(json.dumps({"schema": yrpull.WN3_SCHEMA, "status": "missing",
                                                    "station": "KBOS", "issue_day": "2025-01-03"}) + "\n")
    assert yrpull.done(tmp_path) == {}                     # pulled before the 8 km fix: retried
    rep = yrpull.run_wn3("y2", session=Fake({"2025-01-03 12"}), out=tmp_path)
    assert rep["ok"] == 1 and "KBOS:2025-01-03" in yrpull.done(tmp_path)


def test_prefilter_reaches_every_fetch_place_cell_centre():
    from bb import config
    near = config.load("wn3")["bigquery"]["near_m"]
    assert near >= 7000            # a 0.1 deg cell's corner is ~7 km from its centre at 42 N
