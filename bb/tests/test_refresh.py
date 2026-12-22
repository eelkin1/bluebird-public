"""One ladder refresh (level 4.1 segment 4, JC-101): the backtested 16:22 / 21:34 night-1 models,
the 21:34 fallback without the KRDU reading, and Number A rebuilt from the afternoon's paths."""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from bb import btecall, refresh

ET = ZoneInfo("America/New_York")
DAY = date(2026, 1, 23)                 # the pre-storm golden night


def t(hhmm):
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 1, 23, h, m, tzinfo=ET).astimezone(timezone.utc)


@pytest.fixture(scope="module")
def inp():
    return btecall.Inputs()


@pytest.fixture(scope="module")
def models(inp):
    return refresh.Models(inp=inp)


def raw_for(inp, with_obs=True):
    d = DAY.isoformat()
    return {"issued": d, "nbm": [r for r in inp.raw.nbm if r["night"] == d],
            "ens": [r for r in inp.raw.ens if r["night"] == d and r["source"] in ("gefs", "ecmwf")],
            "obs": {d: inp.raw.obs[d]} if with_obs and d in inp.raw.obs else {}, "wn3": {}}


AFTERNOON = {"status": "ok", "paths": {"cold": 0.2, "ice": 0.05, "snow": 0.10, "nws": 0.0, "other": 0.0}}


def test_issuance_switches_at_2134():
    assert refresh.model_issuance(DAY, t("21:33")) == "16:22"
    assert refresh.model_issuance(DAY, t("21:34")) == "21:34"
    assert refresh.model_issuance(DAY, datetime(2026, 1, 24, 5, 22, tzinfo=timezone.utc)) == "21:34"  # 00:22


def test_early_refresh_uses_the_1622_model(inp, models):
    r = refresh.compute(raw_for(inp), models, DAY, t("20:07"), AFTERNOON)
    assert r.issuance == "16:22" and r.variant in ("S", "B") and 0 <= r.p_raw <= 1
    assert r.paths["ice"] == 0.05 and r.paths["snow"] == 0.10 and r.paths["cold"] != 0.2
    assert r.p_raw >= max(r.paths.values())


def test_late_refresh_uses_the_2134_model_with_the_reading(inp, models):
    r = refresh.compute(raw_for(inp), models, DAY, t("21:40"), AFTERNOON)
    assert r.issuance == "21:34" and not any("9:45 pm model" in p for p in r.partial)
    early = refresh.compute(raw_for(inp), models, DAY, t("20:07"), AFTERNOON)
    assert r.q_s != early.q_s        # the reading moves the number


def test_late_refresh_without_the_reading_falls_back_named(inp, models):
    r = refresh.compute(raw_for(inp, with_obs=False), models, DAY, t("21:40"), AFTERNOON)
    assert r.issuance == "16:22" and r.p_raw is not None
    assert any("no KRDU reading since 6 pm" in p for p in r.partial)


def test_no_afternoon_line_is_partial_not_silent(inp, models):
    r = refresh.compute(raw_for(inp), models, DAY, t("20:07"), None)
    assert r.p_raw == pytest.approx(r.paths["cold"]) or r.p_raw >= r.paths["cold"]
    assert any("no afternoon number" in p for p in r.partial)


def test_no_guidance_is_a_gap(models):
    r = refresh.compute({"issued": DAY.isoformat(), "nbm": [], "ens": [], "obs": {}}, models, DAY, t("20:07"), AFTERNOON)
    assert r.p_raw is None and "temperature guidance missing" in r.partial


def test_afternoon_line_reads_tonights_night1(tmp_path):
    d = tmp_path / "ledger" / "2026" / "12" / "09"
    d.mkdir(parents=True)
    (d / "a20261209T212230Z.jsonl").write_text(
        '{"event": "kville_grace_a", "lead": 2, "night": "2026-12-10"}\n'
        '{"event": "kville_grace_a", "lead": 1, "night": "2026-12-09", "status": "ok", "paths": {"cold": 0.1}}\n')
    assert refresh.afternoon_line(date(2026, 12, 9), tmp_path)["paths"] == {"cold": 0.1}
    assert refresh.afternoon_line(date(2026, 12, 10), tmp_path) is None


def _wn3(path, night):
    import json
    from bb import config
    for f in sorted((config.ROOT / path).glob("*.jsonl")):
        for ln in f.read_text().splitlines():
            r = json.loads(ln)
            if r.get("night") == night and r.get("status") == "ok":
                return {night: r}
    return {}


def test_late_refresh_counts_18z_when_present_and_logs_both(inp, models):
    """JC-104: from 21:34 the number is S18 when today's 18Z is in; S12 is logged beside it."""
    d = DAY.isoformat()
    assert models.s18 is not None
    raw = dict(raw_for(inp), wn3=_wn3("data/wn3/archive", d), wn3_18z=_wn3("data/wn3/archive_18z", d))
    r = refresh.compute(raw, models, DAY, t("21:40"), AFTERNOON)
    assert r.variant == "S" and r.wn3_run == "18Z" and r.q_s == r.shadow_q["s18"]
    assert r.shadow_q["s12"] is not None and r.shadow_q["s12"] != r.shadow_q["s18"]
    assert {"model": "wn3", "cycle_utc": "2026-01-23T18:00:00Z"} in r.model_runs
    assert r.as_dict()["shadow_q"]["s18"] == round(r.q_s, 4)
    # 18Z not in yet: S12 counts, named 12Z, S18 logged as missing
    r12 = refresh.compute(dict(raw, wn3_18z={}), models, DAY, t("21:40"), AFTERNOON)
    assert r12.wn3_run == "12Z" and r12.q_s == r.shadow_q["s12"] and r12.shadow_q["s18"] is None
    # before 21:34 18Z is never used
    early = refresh.compute(raw, models, DAY, t("20:07"), AFTERNOON)
    assert early.wn3_run in ("12Z", None) and early.shadow_q == {}
