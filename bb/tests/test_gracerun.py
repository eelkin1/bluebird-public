"""bb grace (level 2.4 segment 12): a stored past day replayed through the live command."""

from datetime import date, datetime, timezone

import json
from pathlib import Path
import pytest

from bb import btecall, btleadfit, btq, cards, config, gracerun

DAY = date(2026, 1, 23)


@pytest.fixture(scope="module")
def inp():
    return btecall.Inputs()


@pytest.fixture(scope="module")
def models(inp):
    # pinned to B with A fallback: these tests cover the B/A path whatever ships live
    # (model C's own path: test_model_c_is_used_only_with_wn3_and_falls_back_to_b_then_a)
    import copy
    cfg = copy.deepcopy(config.load("backtest"))
    cfg["fit"]["shipped"], cfg["fit"]["fallback"] = "B", "A"
    cfg["fit"]["lead_shipped"], cfg["fit"]["lead_fallback"] = "B", None
    return gracerun.Models(cfg=cfg, inp=inp)


def test_live_config_ships_c_with_b_then_a_fallback():
    from bb import btfit
    assert btfit.shipped_variants() == ["S", "B", "A"]


def stored_raw(inp, day=DAY, sources=("gefs",)):
    d = day.isoformat()
    return {"issued": d,
            "nbm": [r for r in inp.raw.nbm if r["night"] == d],
            "ens": [r for r in inp.raw.ens if r["night"] == d and r["source"] in sources],
            "lead": [r for r in inp.lead if r["issued"] == d],
            "obs": {}, "inputs": {}, "evts": []}


def test_targets_are_tonight_plus_six():
    t = gracerun.targets(DAY)
    assert t[0] == (DAY, 1) and t[-1] == (date(2026, 1, 29), 7) and len(t) == 7


def test_lead_q_unspread_matches_fold_prediction(inp, monkeypatch):
    """R6 for nights 2-7: the live lead function, unspread, reproduces the committed
    leave-one-winter-out prediction when given that winter's fold."""
    cfg = config.load("backtest")
    train = btleadfit.usable(btleadfit.table(btleadfit.load_raw(cfg), cfg=cfg), "s")
    _, folds = btleadfit.lowo(train, "s", cfg)
    want = {(r["night"], int(r["lead"])): float(r["p"]) for r in
            __import__("csv").DictReader(open(config.ROOT / cfg["lead"]["fit_dir"] / "predictions.csv"))
            if r["checkpoint"] == "s"}
    monkeypatch.setattr(btq, "nodes", lambda c: [(0.0, 1.0)])
    nights = {n: inp.nights[n] for n in inp.nights}
    checked = 0
    for (night, lead) in [("2026-01-24", 2), ("2026-01-27", 5), ("2025-01-21", 3)]:
        if (night, lead) not in want:
            continue
        p = gracerun.lead_q(folds[int(night[:4])], inp.lead, nights, night, lead, cfg)
        assert p == pytest.approx(want[(night, lead)], abs=1e-4)
        checked += 1
    assert checked >= 2


def test_replayed_day_gives_seven_ranked_cards(inp, models, tmp_path):
    batch = tmp_path / "out" / "cards_batch.json"
    now = datetime(2026, 1, 23, 21, 30, tzinfo=timezone.utc)
    rec = gracerun.run(DAY, "kville-baseline", raw=stored_raw(inp), models=models, batch=batch,
                       now=now, version="abc1234")
    ok = [n for n in rec["nights"] if n["status"] == "ok"]
    assert len(ok) == 7
    assert all(0 <= n["number_a"] <= 1 for n in ok)
    assert ok[0]["payload"]["number_b_pct"] is not None
    assert all(n["payload"]["paths_unavailable"] == ["ice", "snow"] for n in ok)   # no inputs given
    assert all(n["payload"]["number_b_pct"] is None for n in ok[1:])          # JC-21
    assert sorted(n["payload"]["rank"] for n in ok)[0] == 1
    assert all(n["payload"]["number_a_pct"] % 10 == 0 for n in ok if n["lead"] >= 4)
    b = cards.validate_batch(json.loads(batch.read_text()))
    ids = [w["doc_id"] for w in b["writes"]]
    assert ids == [f"kville~grace~night{d}" for d in range(1, 8)] + ["kville~track~record"]
    card = b["writes"][0]["data"]
    # level 2.5: code writes the headline words; no hand readings yet, so the learning cap holds
    p1 = card["payload"]
    assert p1["word"] in ("unlikely", "coin flip", "likely") and "frequency" not in p1
    assert p1["event_line"] == "Chance grace is in effect at your shift start, 2:30 am"
    assert p1["offset_note"].startswith("Bluebird assumes the phone app reads the same as the airport")
    assert p1["why"].startswith("Mostly ") and p1["learning"].startswith("Learning the arbiter (0 of 7")
    assert b["writes"][-1]["data"]["payload"]["lines"][0].startswith("Nights we said 60% or more")
    assert card["stale_after_utc"] == "2026-01-24T23:30:00Z" and card["desk_version"] == "abc1234"
    assert {r["model"] for r in card["model_runs"]} >= {"nbm_core", "nbm_qmd", "gefs"}
    assert json.loads((tmp_path / "out" / "grace.json").read_text())["nights"][0]["night"] == "2026-01-23"
    from bb import ledger
    allp = ledger.predictions_from_grace(rec)
    preds = [p for p in allp if p["issuer"] == "bb_baseline"]
    assert len(preds) == 7 and preds[0]["paths"]["cold"] == round(ok[0]["paths"]["cold"], 4)
    assert preds[0]["model"] == ok[0]["model"] == "A"           # stored day: GEFS only, so B falls back
    sh = [p for p in allp if p["event"] == "kville_grace_q"]
    n1 = {p["issuer"]: p for p in sh if p["lead"] == 1}
    assert set(n1) == {"kville_q_B", "kville_q_A", "kville_q_wn3_alone"}
    assert n1["kville_q_A"]["shipped"] and n1["kville_q_A"]["p_raw"] == ok[0]["q_s"]
    assert n1["kville_q_B"]["status"] == "gap" and not n1["kville_q_B"]["shipped"]
    assert n1["kville_q_wn3_alone"]["status"] == "gap"
    assert {p["issuer"] for p in sh if p["lead"] == 2} == {"kville_q_B", "kville_q_wn3_alone"}
    # the 24th was a 1.00 storm grace night in the golden set; tonight's cold call stays below it
    assert ok[1]["q_s"] > 0.5


def test_missing_guidance_is_a_gap_card_not_a_number(inp, models, tmp_path):
    raw = stored_raw(inp)
    raw["lead"] = [r for r in raw["lead"] if int(r["lead"]) != 4]
    rec = gracerun.run(DAY, "kville-baseline", raw=raw, models=models, batch=tmp_path / "b.json",
                       now=datetime(2026, 1, 23, 21, 30, tzinfo=timezone.utc), version="x")
    gap = [n for n in rec["nights"] if n["lead"] == 4][0]
    assert gap["status"] == "gap" and "number_a" not in gap
    b = json.loads((tmp_path / "b.json").read_text())
    assert b["writes"][3]["data"]["payload"]["status"] == "gap"


def test_storm_warning_raises_the_snow_path(inp, models):
    raw = stored_raw(inp)
    raw["evts"] = [{"phenomena": "WS", "significance": "W",
                    "issue_utc": datetime(2026, 1, 23, 12, tzinfo=timezone.utc),
                    "expire_utc": datetime(2026, 1, 26, 12, tzinfo=timezone.utc)}]
    res = gracerun.compute(raw, models)
    by = {n["lead"]: n for n in res}
    assert "paths_unavailable" in by[1]["payload"]
    raw["inputs"] = {"2026-01-23": {"p_ice_001in": 0.1, "p_snow_2in": 0.0}, "2026-01-27": {"gap": "no FICEAC"}}
    by = {n["lead"]: n for n in gracerun.compute(raw, models)}
    assert "paths_unavailable" not in by[1]["payload"] and by[5]["payload"]["paths_unavailable"] == ["ice", "snow"]
    assert by[1]["payload"]["split_pct"]["snow"] == 80 and by[1]["inputs"]["warnings"] == ["WS"]
    assert by[5]["inputs"]["warnings"] == []          # expired before the 27th's window


def test_cli_routes_to_gracerun(monkeypatch):
    from bb import cli
    seen = {}
    monkeypatch.setattr(gracerun, "main", lambda argv: seen.setdefault("argv", argv) and 0)
    cli.main(["grace", "--slot", "kville-baseline", "--date", "2027-01-10"])
    assert seen["argv"] == ["--slot", "kville-baseline", "--date", "2027-01-10"]


def test_ice_snow_at_lead_three_uses_todays_run():
    """Night 3's window from today's 12Z run: forecast hours 54-72 (largest window, percent)."""
    from bb.tests.test_btgrace import idx
    seen = []

    def idx_get(url, rng=None):
        f = int(url.split("f")[-1].split(".")[0])
        seen.append(f)
        return idx("2026012112", f).encode()

    vals = iter([5.0, 10.0, 40.0, 20.0, 0.0, 0.0])

    def msg_get(url, rng):
        a, b = rng.split("=")[1].split("-")
        return b"GRIB" + b"x" * (int(b) - int(a) - 3)

    got = gracerun.ice_snow(date(2026, 1, 21), date(2026, 1, 23), datetime(2026, 1, 21, 12, tzinfo=timezone.utc),
                            idx_getter=idx_get, msg_getter=msg_get,
                            decode=lambda m, p: ("x", [(next(vals), 1.0)]), mcfg=config.load("models"))
    assert sorted(seen) == [60, 66, 72]
    assert got == {"p_ice_001in": 0.4, "p_snow_2in": 0.2}


def test_nights_2_to_7_use_q_as_the_cold_path(inp, models):
    """Review JC-21-1: the night-1 call model is not applied beyond tonight."""
    res = {n["lead"]: n for n in gracerun.compute(stored_raw(inp), models)}
    for d in range(2, 8):
        assert res[d]["paths"]["cold"] == pytest.approx(res[d]["q_s"], abs=1e-4)
    from bb import grace
    c = models.coef
    # q_s is stored to 4 places; through the call model's slope that rounding is worth up to ~2e-4
    assert res[1]["paths"]["cold"] == pytest.approx(grace.p_cold(res[1]["q_s"], c["a"], c["b"]), abs=3e-4)


def test_continuation_rule_inactive_until_the_tap_has_a_reason(inp, models, tmp_path):
    res = gracerun.compute(stored_raw(inp), models)
    assert res[0]["payload"]["continuation"] == "inactive: needs the grace tap"
    assert all("continuation" not in n["payload"] for n in res[1:])
    res = gracerun.compute(stored_raw(inp), models, storm_grace_last_night=True)
    assert "continuation" not in res[0]["payload"] and res[0]["inputs"]["storm_grace_last_night"] is True
    assert res[0]["paths"]["snow"] >= 0.8
    from bb import ledger
    assert gracerun.storm_grace_last_night(DAY, tmp_path) is None
    ledger.append([{"kind": "outcome_call", "night": "2026-01-22", "checkpoint": "s", "called": True,
                    "reason": "storm", "tap_id": "x"}], "r20260123T120000Z",
                  datetime(2026, 1, 23, 12, tzinfo=timezone.utc), version="v", root=tmp_path)
    assert gracerun.storm_grace_last_night(DAY, tmp_path) is True


def test_programmed_night_from_config():
    kv = {"p_checks": {"confirmed": "2027-01-29"}}
    assert gracerun.programmed_nights(kv) == {"2027-01-29": "P-Checks (programmed)"}
    assert gracerun.programmed_nights({"p_checks": {"confirmed": None}}) == {}


def test_patient_retries_network_errors_after_long_waits():
    calls, waits = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise OSError("IEM: connection reset by peer")
        return ["ok"]
    assert gracerun.patient(flaky, [20, 40, 60], sleep=waits.append) == ["ok"]
    assert waits == [20.0, 40.0] and len(calls) == 3


def test_patient_raises_the_last_error_when_every_try_fails():
    import pytest
    waits = []

    def down():
        raise OSError("reset")
    with pytest.raises(OSError):
        gracerun.patient(down, [1, 2], sleep=waits.append)
    assert waits == [1.0, 2.0]


def test_night1_uses_model_b_when_ecmwf_is_there(inp, models):
    """JC-2 passed"""
    assert models.variants == ["B", "A"]
    res = gracerun.compute(stored_raw(inp, sources=("gefs", "ecmwf")), models)
    n1 = res[0]
    assert n1["status"] == "ok" and n1["model"] == "B" and n1["payload"]["night1_model"] == "B"
    assert "night1_model_note" not in n1["payload"]
    assert all(n["model"] == "pooled lead" for n in res[1:] if n["status"] == "ok")


def test_night1_falls_back_to_model_a_without_ecmwf(inp, models):
    res = gracerun.compute(stored_raw(inp), models)            # GEFS only: ECMWF missing
    n1 = res[0]
    assert n1["status"] == "ok" and n1["model"] == "A"
    assert "needs ECMWF" in n1["payload"]["night1_model_note"]
    # the fallback is exactly the old model A number
    a = gracecard_q(models.by_variant["A"]["shift_start"], inp)
    assert n1["q_s"] == round(a, 4)


def gracecard_q(model, inp):
    from bb import gracecard
    nights = {d.isoformat(): gracerun.stub_night(d, models_cfg()) for d, _ in gracerun.targets(DAY)}
    raw = stored_raw(inp)
    return gracecard.live_q(model, raw["nbm"], raw["ens"], {}, nights, DAY.isoformat(), "16:22", "shift_start")


def models_cfg():
    return config.load("backtest")


def _wn3_rec(night: str, p50: float) -> dict:
    """A night-1 WN3 record in the archive shape: 12Z run, leads 11-24, flat p50."""
    return {"init": f"{night}T12Z", "lead_h": list(range(11, 25)), "p10": [p50 - 2] * 14,
            "p50": [p50] * 14, "p90": [p50 + 2] * 14}


@pytest.mark.parametrize("top", ["C", "S"])
def test_model_c_is_used_only_with_wn3_and_falls_back_to_b_then_a(inp, monkeypatch, top):
    """JC-90: if WN3 enters, night 1 is C, with B and then A as fallbacks, each named."""
    import hashlib
    from bb import btfit, btwn3
    station = {r["night"]: _wn3_rec(r["night"], 268 + int(hashlib.md5(r["night"].encode()).hexdigest()[:2], 16) / 20)
               for r in inp.raw.nbm}
    monkeypatch.setattr(btwn3, "load_station", lambda ref=None: station)
    cfg = dict(config.load("backtest"))
    cfg["fit"] = dict(cfg["fit"], shipped=top, fallback=["B", "A"], lead_shipped="B", lead_fallback=None)
    assert btfit.shipped_variants(cfg) == [top, "B", "A"]
    m = gracerun.Models(cfg=cfg, inp=inp)
    raw = stored_raw(inp, sources=("gefs", "ecmwf"))
    raw["wn3"] = {DAY.isoformat(): _wn3_rec(DAY.isoformat(), 270.0)}
    n1 = gracerun.compute(raw, m)[0]
    assert n1["model"] == top and "night1_model_note" not in n1["payload"]
    assert n1["payload"]["wn3"]["counted"] is True and n1["payload"]["wn3"]["cycle"] == "12Z"
    assert "WeatherNext" in n1["payload"]["wn3"]["credit"]
    assert n1["payload"]["wn3"]["text"].startswith("WeatherNext alone (12Z run): ")
    assert "Counted in the number" in n1["payload"]["wn3"]["text"]
    raw.pop("wn3")
    n1 = gracerun.compute(raw, m)[0]
    assert n1["model"] == "B" and "needs WeatherNext and ECMWF" in n1["payload"]["night1_model_note"]
    assert "wn3" not in n1["payload"]


def test_wn3_line_shown_but_not_counted_while_b_ships(inp, models):
    raw = stored_raw(inp, sources=("gefs", "ecmwf"))
    raw["wn3"] = {DAY.isoformat(): _wn3_rec(DAY.isoformat(), 268.0)}     # well below freezing
    n1 = gracerun.compute(raw, models)[0]
    assert n1["model"] == "B" and n1["payload"]["wn3"]["counted"] is False
    assert n1["payload"]["wn3"]["p_pct"] >= 90
    raw["wn3"] = {DAY.isoformat(): dict(_wn3_rec(DAY.isoformat(), 268.0), lead_h=list(range(11, 18)),
                                        p10=[266] * 7, p50=[268] * 7, p90=[270] * 7)}   # hours missing
    assert "wn3" not in gracerun.compute(raw, models)[0]["payload"]


def _grid_rec(day: str, p50: float, last: int = 180) -> dict:
    """An issuance-day grid record in the archive shape: 12Z run, hours 1..last, flat p50."""
    n = last
    return {"init": f"{day}T12Z", "hours": [1, last], "p10": [p50 - 2] * n, "p50": [p50] * n, "p90": [p50 + 2] * n}


def test_nights_2_7_use_c_with_wn3_grid_and_b_without(inp, monkeypatch):
    """JC-90 verdict: nights 2-7 are the pooled model plus x_wn3 (C); a run without the grid uses B, named."""
    import copy, hashlib
    from bb import btwn3, btwn3lead
    days = {r["issued"] for r in inp.lead}
    grid = {d: _grid_rec(d, 268 + int(hashlib.md5(d.encode()).hexdigest()[:2], 16) / 20) for d in days}
    monkeypatch.setattr(btwn3lead, "load_grid", lambda ref=None: grid)
    monkeypatch.setattr(btwn3, "load_station", lambda ref=None: {})
    cfg = copy.deepcopy(config.load("backtest"))
    cfg["fit"].update(shipped="B", fallback="A", lead_shipped="C", lead_fallback="B")
    m = gracerun.Models(cfg=cfg, inp=inp)
    assert m.lead_variants == ["C", "B"] and m.lead_by["C"].inputs[-1] == "wn3"
    raw = stored_raw(inp, sources=("gefs", "ecmwf"))
    raw["wn3_grid"] = {DAY.isoformat(): _grid_rec(DAY.isoformat(), 270.0)}
    res = gracerun.compute(raw, m)
    leads = [r for r in res if r["lead"] > 1 and r["status"] == "ok"]
    assert leads and all(r["payload"]["lead_model"] == "C" and "lead_model_note" not in r["payload"] for r in leads)
    raw.pop("wn3_grid")
    leads_b = [r for r in gracerun.compute(raw, m) if r["lead"] > 1 and r["status"] == "ok"]
    assert all(r["payload"]["lead_model"] == "B" and "needs WeatherNext" in r["payload"]["lead_model_note"]
               for r in leads_b)
    # B's numbers are exactly the plain pooled model's
    assert [r["q_s"] for r in leads_b] == [r["q_s"] for r in gracerun.compute(stored_raw(inp, sources=("gefs", "ecmwf")),
                                                                             gracerun.Models(cfg=dict(cfg, fit=dict(cfg["fit"], lead_shipped="B", lead_fallback=None)), inp=inp))
                                           if r["lead"] > 1 and r["status"] == "ok"]


def test_wn3_live_grid_reads_cache_and_stops_at_a_gap():
    from types import SimpleNamespace
    hs = list(range(1, 11)) + [12, 13]                          # hour 11 missing
    vals = {f"temperature_2m_{st}": [270.0 + i for i in range(len(hs))] for st in ("p10", "p50", "p90")}
    prod = SimpleNamespace(init=datetime(2026, 1, 23, 12, tzinfo=timezone.utc), lead_h=hs, values=vals)
    cache = SimpleNamespace(products={("20260123T12Z", "krdu", "surface"): prod})
    g = gracerun.wn3_live_grid(DAY, cache=cache)
    rec = g[DAY.isoformat()]
    assert rec["init"] == "2026-01-23T12Z" and rec["hours"] == [1, 10] and len(rec["p50"]) == 10
    assert gracerun.wn3_live_grid(DAY, cache=SimpleNamespace(products={})) == {}


def test_nights_without_ice_and_snow_say_so(inp, models):
    """"""
    raw = stored_raw(inp)
    raw["inputs"] = {"2026-01-23": {"p_ice_001in": 0.1, "p_snow_2in": 0.0}, "2026-01-27": {"gap": "no FICEAC"}}
    by = {n["lead"]: n for n in gracerun.compute(raw, models)}
    lab = config.load("kville")["grace_paths"]["unavailable"]
    assert by[5]["payload"]["paths_note"] == lab["label"] and by[5]["payload"]["paths_note_short"] == lab["short"]
    assert "paths_note" not in by[1]["payload"]
    raw["evts"] = [{"phenomena": "WS", "significance": "W",
                    "issue_utc": datetime(2026, 1, 23, 12, tzinfo=timezone.utc),
                    "expire_utc": datetime(2026, 1, 28, 12, tzinfo=timezone.utc)}]
    by = {n["lead"]: n for n in gracerun.compute(raw, models)}
    assert by[5]["payload"]["split_pct"].get("snow")
    assert "paths_note" not in by[5]["payload"]      # a warning already counts snow that night


def test_page_shows_the_paths_note():
    app = Path(__file__).resolve().parents[2] / "app"
    v1 = (app / "page-v1.html").read_text()
    assert "p.paths_note_short" in v1 and "p.paths_note" in v1
    page = (app / "page.html").read_text()    # the redesigned page: K-ville tab and week rows
    assert "paths_note_short" in page and "p.paths_note" in page


def test_gefs_members_fill_nights_nbm_cannot_reach(inp, models):
    """JC-F1: a night with no NBM ice/snow takes the GEFS member shares when the live pull gave them;
    the card names the source and drops the cold-only line."""
    raw = stored_raw(inp)
    raw["inputs"] = {"2026-01-23": {"p_ice_001in": 0.1, "p_snow_2in": 0.0}, "2026-01-27": {"gap": "no FICEAC"}}
    raw["ens_icesnow"] = {"2026-01-27": {"p_snow_2in": 0.3, "p_ice_001in": 0.0, "n": 31, "cycle": "20260123T12Z"},
                          "2026-01-28": {"gap": "no GEFS members"}}
    by = {n["lead"]: n for n in gracerun.compute(raw, models)}
    p5 = by[5]["payload"]
    assert "paths_unavailable" not in p5 and "paths_note" not in p5
    assert p5["paths_source"] == ("Night 5: ice and snow from the GEFS ensemble (31 of 31 members, 12Z run, at RDU), "
                                  "not backtested: Durham has had too few ice and snow nights to test it.")
    assert by[5]["inputs"]["p_snow_2in"] == 0.3 and by[5]["inputs"]["icesnow_source"] == "gefs 20260123T12Z n=31"
    assert p5["split_pct"].get("snow") == 30
    assert by[6]["payload"]["paths_unavailable"] == ["ice", "snow"] and "paths_source" not in by[6]["payload"]


def test_page_shows_the_paths_source():
    page = (Path(__file__).resolve().parents[2] / "app" / "page.html").read_text()
    assert "paths_source" in page


def test_too_few_gefs_members_is_a_gap(inp, models):
    """Review B1: 3 of 31 members is not a share; the night stays cold only."""
    raw = stored_raw(inp)
    raw["inputs"] = {"2026-01-23": {"p_ice_001in": 0.1, "p_snow_2in": 0.0}}
    raw["ens_icesnow"] = {"2026-01-27": {"p_snow_2in": 0.33, "p_ice_001in": 0.0, "n": 3, "cycle": "20260123T12Z"},
                          "2026-01-28": {"p_snow_2in": 0.0, "p_ice_001in": 0.1, "n": 28, "cycle": "20260123T12Z"},
                          "2026-01-29": {"p_snow_2in": 0.0, "p_ice_001in": 0.0, "n": 31, "cycle": "20260123T12Z"}}
    by = {n["lead"]: n for n in gracerun.compute(raw, models)}
    assert by[5]["payload"]["paths_unavailable"] == ["ice", "snow"] and "paths_source" not in by[5]["payload"]
    assert by[6]["payload"]["paths_source"].startswith("Nights 6-7: ") and "(28 of 31 members" in by[6]["payload"]["paths_source"]
    assert by[7]["payload"]["paths_source"] == by[6]["payload"]["paths_source"]


def test_a_big_jump_says_why_on_the_card(tmp_path):
    real = config.ROOT / "ops" / "runs" / "cards"
    for run in ("a20261212T212232Z", "a20261213T212240Z"):
        (tmp_path / "ops/runs/cards" / run).mkdir(parents=True)
        (tmp_path / "ops/runs/cards" / run / "cards_batch.json").write_text((real / run / "cards_batch.json").read_text())
    now = datetime(2026, 12, 13, 21, 22, 40, tzinfo=timezone.utc)
    prev = gracerun.previous_numbers(now, tmp_path)
    assert prev["2026-12-16"]["pct"] == 30 and prev["2026-12-16"]["issued_utc"].startswith("2026-12-12")
    cur = json.loads((real / "a20261213T212240Z/cards_batch.json").read_text())
    by = {w["data"]["payload"]["night_date"]: w["data"] for w in cur["writes"]
          if w["data"]["card_id"].startswith("kville/grace/night")}
    pts = config.load("kville")["grace_card"]["changed_points"]
    wed = by["2026-12-16"]
    line = gracerun.changed_line(wed["payload"], prev["2026-12-16"], wed["model_runs"], pts)
    assert line == "Up from 30% on Sat's card: newer ECMWF, GEFS and NBM runs (newest Sun 3 pm ET)."
    thu = by["2026-12-17"]                                     # 0 -> 0: no line
    assert gracerun.changed_line(thu["payload"], prev["2026-12-17"], thu["model_runs"], pts) is None
    assert gracerun.changed_line({"number_a_pct": 10}, dict(prev["2026-12-18"], pct=40, display=40),
                                 prev["2026-12-18"]["runs"], pts) == "Down from 40% on Sat's card, with the same model runs."
    assert gracerun.changed_line(wed["payload"], None, wed["model_runs"], pts) is None      # first time on the card


def test_night_cards_carry_the_changed_line(inp, models, tmp_path):
    raw = stored_raw(inp)
    res = gracerun.compute(raw, models)
    n2 = [n for n in res if n["lead"] == 2][0]
    prev = {n2["night"]: {"pct": n2["payload"]["number_a_pct"] + 40 if n2["payload"]["number_a_pct"] < 50
                          else n2["payload"]["number_a_pct"] - 40, "display": 77,
                          "issued_utc": "2026-01-22T21:22:00Z", "runs": []}}
    out = gracerun.night_cards(res, raw, "x", datetime(2026, 1, 23, 21, 30, tzinfo=timezone.utc), "v", 0, prev=prev)
    ch = {c["payload"].get("night_date"): c["payload"].get("changed") for c in out if "night" in c["card_id"]}
    assert ch[n2["night"]].startswith(("Up from 77% on Thu's card: newer", "Down from 77% on Thu's card: newer"))
    assert sum(1 for v in ch.values() if v) == 1


def test_page_shows_the_changed_line():
    page = (config.ROOT / "app" / "page.html").read_text()
    assert "p.changed" in page


def test_a_far_off_weathernext_chance_says_why():
    """"""
    t = gracerun.wn3_gap(80, 0.2, 0.2, 0.3)
    assert t == (" That number is far lower because it starts from the other models, which say 30%, and WeatherNext only adjusts it, "
                 "by as much as past nights showed it should.")
    assert "far higher" in gracerun.wn3_gap(5, 0.6, 0.6, None) and "which say" not in gracerun.wn3_gap(5, 0.6, 0.6, None)
    assert gracerun.wn3_gap(30, 0.2, 0.2, 0.2) == ""            # close: nothing to explain
    assert gracerun.wn3_gap(5, 0.1, 0.6, 0.1) == ""             # the snow makes that one higher, not the formula
