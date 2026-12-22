"""The WN3 18Z ladder test (ops/prereg/wn3-18z-ladder.md): S18 vs S12 at 21:34 x S, synthetic rows only."""
from datetime import date, datetime, timezone

from bb import btwn3_18z as t18
from bb.tests.test_btwn3 import FakeRaw, _station_rec

UTC = timezone.utc


def _rec18(night: date, mins: float, noise: float):
    init = datetime(night.year, night.month, night.day, 18, tzinfo=UTC)
    leads = list(range(5, 14))                                  # 18:00-02:00 EST
    p50 = [mins + noise + 0.3 * abs(h - 14) for h in leads]
    return {"night": night.isoformat(), "status": "ok", "init": init.strftime("%Y-%m-%dT%HZ"), "lead_h": leads,
            "p10": [v - 2 for v in p50], "p50": p50, "p90": [v + 2 for v in p50]}


def _stations(raw, sharp18=True, winters=(2024, 2025, 2026), skip18=()):
    st12 = {nr["night"].isoformat(): _station_rec(nr["night"], nr["min"], 3 * nr["wn3_noise"] + nr["junk"] / 2)
            for nr in raw.nights if nr["winter"] in winters}
    st18 = {nr["night"].isoformat(): _rec18(nr["night"], nr["min"], nr["wn3_noise"] if sharp18 else nr["junk"] * 2)
            for nr in raw.nights if nr["winter"] in winters and nr["night"].isoformat() not in skip18}
    return st12, st18


def test_fresher_sharper_18z_is_adopted_and_noise_is_not():
    raw = FakeRaw()
    good = t18.evaluate(raw, *_stations(raw, True))
    r = good["rule"]
    assert r["runnable"] and r["nights"] == 120 and r["s18_adopted"], r
    assert r["brier_s18"] < r["brier_s12"] and r["tib_s18"] < r["tib_s12"] and r["s18_wins"] >= 2
    assert good["decision"]["brier_wn3_alone_18z"] < good["decision"]["brier_wn3_alone_12z"]
    assert "pwl_feature" in good["reported_only"] and "brier_swap_no_refit" in good["decision"]
    bad = t18.evaluate(raw, *_stations(raw, False))
    assert not bad["rule"]["s18_adopted"], bad["rule"]


def test_same_nights_for_both_and_missing_18z_drops_the_night():
    raw = FakeRaw()
    skip = {"2025-01-10", "2026-01-20"}
    res = t18.evaluate(raw, *_stations(raw, True, skip18=skip))
    assert res["decision"]["nights"] == 118
    assert sum(v["n"] for v in res["decision"]["by_winter"].values()) == 118


def test_one_winter_is_not_runnable():
    raw = FakeRaw()
    res = t18.evaluate(raw, *_stations(raw, True, winters=(2025,)))
    assert not res["rule"]["runnable"] and not res["rule"]["s18_adopted"]


def test_score_refuses_until_the_pull_is_complete(monkeypatch, capsys):
    monkeypatch.setattr(t18, "complete", lambda ref: False)
    assert t18.main(["--done-from", ""]) == 1
    assert "not complete" in capsys.readouterr().err


def test_coverage_counts_statuses_only(tmp_path, monkeypatch):
    import json
    from bb import config, wn3archive
    monkeypatch.setattr(config, "ROOT", tmp_path)
    cfg = config.load("wn3")
    a = cfg["archive"]
    for d, status in ((a["dir_18z"], "ok"), (a["dir"], "ok")):
        p = tmp_path / d / "w20261210T120000Z.jsonl"
        p.parent.mkdir(parents=True)
        lines = []
        for w in a["winters"]:
            for i, n in enumerate(wn3archive.nights(w, cfg)):
                st = "missing" if (d == a["dir_18z"] and i == 0) else status   # first night: no 18Z
                lines.append(json.dumps({"schema": wn3archive.SCHEMA, "night": n.isoformat(), "status": st}))
        if d == a["dir_18z"]:
            lines = lines[:-1]                                                  # last night not pulled
        p.write_text("\n".join(lines) + "\n")
    txt = t18.coverage(ref=None)
    assert "| 2024 | 42 | 41 | 1 | 0 | 42 | 41 |" in txt and "| 2026 | 42 | 40 | 1 | 1 | 42 | 40 |" in txt
    assert not t18.complete(ref=None) and "NOT complete" in txt
