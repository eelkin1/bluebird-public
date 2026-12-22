"""WN3 archive pull (segment 6): nights, window, yearly + per-init stores, fallback, resume, time box."""
import json
from datetime import date, datetime, timezone

from bb import config, wn3archive
from bb.tests import wn3_synth as syn
from bb.tests.test_wn3spike import FakeSession

UTC = timezone.utc


def _cfg(monkeypatch, first="01-08", last="01-10"):
    real = config.load

    def load(name, *a, **k):
        c = real(name, *a, **k)
        if name == "wn3":
            c = dict(c, archive=dict(c["archive"], first_night=first, last_night=last))
        return c
    monkeypatch.setattr(config, "load", load)
    return config.load("wn3")


def test_nights_frame_and_dst_window():
    cfg = config.load("wn3")
    n = wn3archive.nights(2025, cfg)
    assert n[0] == date(2025, 1, 8) and n[-1] == date(2025, 2, 18) and len(n) == 42
    s, e = wn3archive.window(date(2027, 3, 13), "America/New_York", cfg)
    assert (s.hour, e.hour, (e - s).total_seconds() / 3600) == (23, 11, 12)   # DST night is an hour short


def test_pull_from_yearly_archive_with_fallback_and_missing(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch)
    inits = [datetime(2025, 1, 8, 12, tzinfo=UTC), datetime(2025, 1, 9, 6, tzinfo=UTC)]
    files, _ = syn.build_archive(2025, inits)
    rep = wn3archive.run("w20261208T100000Z", winters=[2025], session=FakeSession(files, "x"), out_dir=tmp_path)
    assert (rep["ok"], rep["missing"], rep["remaining"]) == (2, 1, 0) and rep["result"] == "archive complete"
    recs = {r["night"]: r for r in map(json.loads, (tmp_path / "w20261208T100000Z.jsonl").read_text().splitlines())}
    a, b = recs["2025-01-08"], recs["2025-01-09"]
    assert a["init"] == "2025-01-08T12Z" and not a["fallback"] and a["lead_h"] == list(range(11, 25))
    assert b["init"] == "2025-01-09T06Z" and b["fallback"] and b["lead_h"][0] == 17
    assert abs(b["p50"][0] - a["p50"][0] - (1 - 0.25 * 6)) < 0.02   # run 2 is +1 K, 6 leads later
    assert a["p10"][0] < a["p50"][0] < a["p90"][0]
    assert recs["2025-01-10"]["status"] == "missing"


def test_resume_skips_done_nights_and_time_box_stops(tmp_path, monkeypatch):
    _cfg(monkeypatch, last="01-12")
    inits = [datetime(2025, 1, d, 12, tzinfo=UTC) for d in range(8, 13)]
    files, _ = syn.build_archive(2025, inits)
    ticks = iter(range(0, 10_000, 600))                       # every clock read: +10 minutes
    rep = wn3archive.run("w20261208T100000Z", winters=[2025], workers=1, session=FakeSession(files, "x"),
                         out_dir=tmp_path, max_seconds=1080, clock=lambda: next(ticks))
    assert rep["ok"] < 5 and rep["remaining"] == 5 - rep["ok"]
    rep2 = wn3archive.run("w20261208T110000Z", winters=[2025], workers=2, session=FakeSession(files, "x"),
                          out_dir=tmp_path)
    assert rep2["ok"] == 5 - rep["ok"] and rep2["result"] == "archive complete"


def test_2026_nights_come_from_per_init_stores(tmp_path, monkeypatch):
    _cfg(monkeypatch, last="01-08")
    files, _ = syn.build(datetime(2026, 1, 8, 12, tzinfo=UTC), real_layout=True)
    rep = wn3archive.run("w20261208T100000Z", winters=[2026], session=FakeSession(files, "x"), out_dir=tmp_path)
    assert rep["ok"] == 1, rep


def test_done_nights_also_read_from_a_git_ref(tmp_path, monkeypatch):
    import subprocess
    _cfg(monkeypatch)
    repo = tmp_path / "repo"
    (repo / "data/wn3/archive").mkdir(parents=True)
    rec = {"schema": wn3archive.SCHEMA, "night": "2025-01-08", "status": "ok"}
    (repo / "data/wn3/archive/w1.jsonl").write_text(json.dumps(rec) + "\n")
    for c in (["init", "-q"], ["add", "data"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", *c], cwd=repo, check=True)
    monkeypatch.setattr(config, "ROOT", repo)
    (repo / "data/wn3/archive/w1.jsonl").unlink()            # gone from disk, still in HEAD
    assert set(wn3archive.done_nights(tmp_path / "empty", "HEAD")) == {"2025-01-08"}
    assert wn3archive.done_nights(tmp_path / "empty") == {}


def test_coverage_counts_statuses_only(tmp_path, monkeypatch):
    _cfg(monkeypatch)
    recs = [{"schema": wn3archive.SCHEMA, "night": "2025-01-08", "status": "ok", "fallback": False},
            {"schema": wn3archive.SCHEMA, "night": "2025-01-09", "status": "ok", "fallback": True},
            {"schema": wn3archive.SCHEMA, "night": "2024-01-08", "status": "missing"}]
    (tmp_path / "w1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    cov = wn3archive.coverage([2024, 2025], tmp_path)
    r24, r25 = cov["rows"]
    assert (r25["ok_12z"], r25["ok_06z_fallback"], r25["not_pulled"]) == (1, 1, 1)
    assert (r24["missing"], r24["not_pulled"]) == (1, 2) and not cov["complete"] and cov["covered_winters"] == []
    assert "| 2025 | 3 | 1 | 1 | 0 | 1 |" in wn3archive.coverage_md(cov)


class GridFake:
    """BigQuery answering temperature_2m columns; runs listed in `have` exist."""

    def __init__(self, have, est=300_000_000_000, est3=None):
        self.have, self.est, self.est3, self.queries = have, est, est3, []

    def request(self, method, url, *, body=None, **kw):
        b = json.loads(body)
        q = b["query"]
        cols = [c for c in ("temperature_2m_p10", "temperature_2m_p50", "temperature_2m_p90") if f"f.{c}" in q]
        if b["dryRun"]:
            e = self.est3 if (self.est3 and len(cols) == 3) else self.est
            return json.dumps({"totalBytesProcessed": str(e)}).encode()
        self.queries.append(q)
        init = q.split("TIMESTAMP('")[1][:13]
        rows = []
        if init in self.have:
            for h in range(1, 181):
                rows.append(["35.9", "-78.8", str(h)] + [str(275 + {"p10": -2, "p50": 0, "p90": 2}[c[-3:]]) for c in cols])
        return json.dumps({"jobComplete": True, "totalBytesProcessed": "10485760", "totalBytesBilled": "10485760",
                           "schema": {"fields": [{"name": f} for f in ["cell_lat", "cell_lon", "hours"] + cols]},
                           "rows": [{"f": [{"v": v} for v in r]} for r in rows]}).encode()


def test_grid_pull_fallback_missing_and_per_column(tmp_path, monkeypatch):
    _cfg(monkeypatch)
    fake = GridFake({"2025-01-08 12", "2025-01-09 06"})
    rep = wn3archive.run_grid("w20261208T100000Z", winters=[2025], session=fake, out_dir=tmp_path)
    assert (rep["ok"], rep["missing"], rep["remaining"]) == (2, 6, 0), rep
    recs = {r["night"]: r for r in map(json.loads, (tmp_path / "w20261208T100000Z.jsonl").read_text().splitlines())}
    assert recs["2025-01-08"]["init"] == "2025-01-08T12Z" and recs["2025-01-08"]["hours"] == [1, 180]
    assert recs["2025-01-09"]["fallback"] and recs["2025-01-02"]["status"] == "missing"
    assert "2025-01-10" not in recs                                        # last night needs no issuance
    assert all("f.hours <= 180" in q for q in fake.queries)
    big = GridFake({"2025-01-08 12"}, est3=2_000_000_000_000)          # 3 columns too big: 1 per column
    wn3archive.run_grid("w20261208T110000Z", winters=[2025], session=big, out_dir=tmp_path / "b")
    assert sum("2025-01-08 12" in q for q in big.queries) == 3
    assert len(wn3archive.done_nights(tmp_path, schema=wn3archive.GRID_SCHEMA)) == 8


def test_result_line_says_when_already_complete():
    from bb.wn3archive import _result
    assert _result("archive complete", 3, 2, "nights left") == "3 nights left"
    assert _result("archive complete", 0, 2, "nights left") == "archive complete"
    r = _result("grid archive complete", 0, 0, "grid nights left")
    assert r.startswith("grid archive complete") and "nothing to pull" in r


def test_18z_cycle_pulls_18z_only_to_its_own_folder(tmp_path, monkeypatch):
    """ops/prereg/wn3-18z-ladder.md section 3: 18Z of the night's date, no 06Z/12Z fallback,
    hours 18:00-02:00 local (leads 5-13 in EST), coverage labelled 18Z."""
    monkeypatch.setenv("BB_WN3_CYCLE", "18z")
    _cfg(monkeypatch)
    cfg = wn3archive._cfg()
    assert cfg["archive"]["dir"] == "data/wn3/archive_18z" and wn3archive.archive_dir().name == "archive_18z"
    inits = [datetime(2025, 1, 8, 18, tzinfo=UTC), datetime(2025, 1, 9, 12, tzinfo=UTC)]
    files, _ = syn.build_archive(2025, inits)
    rep = wn3archive.run("w20261210T120000Z", winters=[2025], session=FakeSession(files, "x"), out_dir=tmp_path)
    assert (rep["ok"], rep["missing"]) == (1, 2)
    recs = {r["night"]: r for r in map(json.loads, (tmp_path / "w20261210T120000Z.jsonl").read_text().splitlines())}
    a = recs["2025-01-08"]
    assert a["init"] == "2025-01-08T18Z" and not a["fallback"] and a["lead_h"] == list(range(5, 14))
    assert recs["2025-01-09"]["status"] == "missing"          # 12Z exists but is never used
    cov = wn3archive.coverage(winters=[2025], out_dir=tmp_path)
    assert cov["rows"][0]["ok_12z"] == 1 and "| 18Z |" in wn3archive.coverage_md(cov)


def test_18z_flag_sets_the_cycle(monkeypatch):
    monkeypatch.setenv("BB_WN3_CYCLE", "")          # so that monkeypatch puts back what main() sets: it used to leak into every later test
    monkeypatch.delenv("BLUEBIRD_ROLE", raising=False)
    import os
    assert wn3archive.main(["--18z", "--run", "w20261210T120000Z"]) == 2     # still refuses outside example-models
    assert os.environ.get("BB_WN3_CYCLE") == "18z"

