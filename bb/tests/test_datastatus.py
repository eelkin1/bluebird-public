""""""

import json
from datetime import datetime, timezone

from bb import cards, datastatus

NOW = datetime(2026, 12, 16, 7, 40, tzinfo=timezone.utc)


def _root(tmp_path, refresh_runs=None, now_runs=None, desk_runs=None, model_runs=None):
    for m, t in (model_runs or {}).items():
        d = tmp_path / "watch" / "models" / m
        d.mkdir(parents=True, exist_ok=True)
        (d / "20261216.jsonl").write_text(json.dumps({"model": m, "run_utc": t, "pulled_utc": t, "places": []}) + "\n")
    if refresh_runs is not None:
        d = tmp_path / "watch" / "refresh"
        d.mkdir(parents=True)
        (d / "w20261216T052735Z.json").write_text(json.dumps({"at_utc": "2026-12-16T05:27:40Z", "runs": refresh_runs}))
    if now_runs is not None:
        (tmp_path / "out").mkdir()
        (tmp_path / "out" / "now_runs.json").write_text(json.dumps({"at_utc": "2026-12-16T07:27:40Z", "runs": now_runs}))
    if desk_runs is not None:
        case = tmp_path / "cases" / "morning-20261216"
        (case / "runs" / "d20261216T120500Z").mkdir(parents=True)
        (case / "data").mkdir()
        (case / "question.json").write_text(json.dumps({"question": "What's the weather today?"}))
        (case / "data" / "abc.json").write_text(json.dumps({"command": "bb runs", "data": {
            "checked_utc": "2026-12-16T12:06:00Z", "models": [{"model": m, "present_utc": t} for m, t in desk_runs.items()]}}))
    return tmp_path


HOURLY = {"nbm_core": "20261216T06Z", "nbm_qmd": "20261215T12Z", "gefs": "20261216T00Z", "wn3": "2026-12-15T18Z"}


def test_parse_cycle_takes_every_form_the_records_use():
    for v in ("20261216T04Z", "2026-12-16T04Z", "2026-12-16T04:00:00Z"):
        assert datastatus.parse_cycle(v) == datetime(2026, 12, 16, 4, tzinfo=timezone.utc)
    assert datastatus.parse_cycle("") is None and datastatus.parse_cycle(None) is None


def test_hourly_models_use_this_sessions_refresh_over_an_older_record(tmp_path):
    root = _root(tmp_path, refresh_runs={"nbm_core": "20261216T04Z"}, now_runs=HOURLY)
    at = datetime(2026, 12, 16, 7, 30, tzinfo=timezone.utc)   # qmd 00Z isn't due until 07:36Z
    rows = {r["id"]: r for r in datastatus.build(at, root)["models"]}
    assert rows["nbm_core"]["have_utc"] == "2026-12-16T06:00:00Z"
    assert rows["nbm_core"]["expected_utc"] == "2026-12-16T06:00:00Z"   # core runs every hour, 1.2 h after
    assert rows["nbm_core"]["status"] == "current"
    assert rows["nbm_qmd"]["status"] == "current"     # the refresh uses qmd 00Z and 12Z only (cycles_override)
    assert rows["wn3"]["status"] == "current"         # 00Z isn't due until 9 h after init
    assert datastatus.build(NOW, root)["models"][1]["status"] == "behind"   # 07:40Z: qmd 00Z is out, we hold 12Z


def test_other_models_come_from_the_hourly_model_check(tmp_path):
    at = datetime(2026, 12, 16, 12, 30, tzinfo=timezone.utc)
    root = _root(tmp_path, now_runs=HOURLY | {"nbm_core": "20261216T11Z"},
                 desk_runs={"ecmwf": "2026-12-16T00:00:00Z", "hrrr": "2026-12-16T10:00:00Z"},
                 model_runs={"ecmwf": "2026-12-16T00:00:00Z", "gfs": "2026-12-15T18:00:00Z"})
    p = datastatus.build(at, root)
    rows = {r["id"]: r for r in p["models"]}
    assert rows["ecmwf"]["status"] == "current" and rows["ecmwf"]["group"] == "models"
    assert rows["gfs"]["status"] == "behind"           # Open-Meteo's 00Z was due 6.5 h after: 06:30Z
    assert rows["hrrr"]["status"] == "unknown"         # nothing from the model check yet: grey, not the desk's run
    assert p["desk"] == {"run_utc": "2026-12-16T12:05:00Z", "case": "morning-20261216", "question": "What's the weather today?"}
    assert p["all_current"] is False and "not current" in p["line"]
    assert p["briefing"] is None        # no question.json asked_utc: not a delivered case


def test_the_newest_delivered_briefing(tmp_path):
    for cid, asked, phase in (("rdu-snow-20261231-2", "2026-12-09T13:05:00Z", "published"),
                              ("rdu-rain-20261213", "2026-12-09T14:25:00Z", "drafting")):
        d = tmp_path / "cases" / cid
        d.mkdir(parents=True)
        (d / "question.json").write_text(json.dumps({"question": "q " + cid, "asked_utc": asked}))
        (d / "phase.json").write_text(json.dumps({"phase": phase, "updated_utc": asked.replace(":05:", ":40:").replace(":25:", ":50:")}))
    b = datastatus.build(NOW, tmp_path)["briefing"]
    assert b == {"case": "rdu-snow-20261231-2", "question": "q rdu-snow-20261231-2", "delivered_utc": "2026-12-09T13:40:00Z", "by": "team"}


def test_all_current_only_when_every_model_is(tmp_path):
    at = datetime(2026, 12, 16, 12, 30, tzinfo=timezone.utc)
    desk = {"ecmwf": "2026-12-16T00:00:00Z", "geps": "2026-12-16T00:00:00Z", "gfs": "2026-12-16T06:00:00Z",
            "hrrr": "2026-12-16T10:00:00Z", "rrfs": "2026-12-16T06:00:00Z", "rtma": "2026-12-16T11:00:00Z",
            "urma": "2026-12-16T05:00:00Z", "wn2": "2026-12-16T00:00:00Z"}
    root = _root(tmp_path, now_runs=HOURLY | {"nbm_core": "20261216T11Z", "nbm_qmd": "20261216T00Z", "gefs": "20261216T06Z",
                                              "wn3": "2026-12-16T00Z"}, desk_runs=desk,
                 model_runs={m: t for m, t in desk.items()})
    p = datastatus.build(at, root)
    assert [r["id"] for r in p["models"] if r["status"] != "current"] == []
    assert p["all_current"] is True and p["line"] == "All model data is current."
    assert all(g["all_current"] for g in p["groups"])


def test_card_is_valid(tmp_path):
    c = datastatus.card(NOW, _root(tmp_path, now_runs=HOURLY), version="t", writer="w1")
    assert c["card_id"] == "ops/data/status" and c["stale_after_utc"] == "2026-12-16T09:40:00Z"
    cards.validate_card(c)
