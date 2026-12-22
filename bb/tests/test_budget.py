"""bb budget: tier refusals at 60% / 85% of the week's ceiling, PAUSE, and the uncalibrated default."""

import json
from datetime import datetime, timezone

import pytest

from bb import budget, config

AT = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)


def cfg(k=1000.0):
    c = config.load("budget")
    return c | {"weighted_tokens_per_weekly_pct": k}


def record(root, sid, utc, out_tokens, model="claude-sonnet-5-5", name=None):
    d = root / "ops" / "runs" / "usage"
    d.mkdir(parents=True, exist_ok=True)
    rec = {"session_id": sid, "measured_utc": utc, "by_model": {model: {"output_tokens": out_tokens}}}
    (d / f"{name or sid}.json").write_text(json.dumps(rec))


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    return tmp_path


def test_real_config_is_uncalibrated_and_allows(root):
    r = budget.check("full", AT)
    assert r["ok"] and r["allowed"] == "full" and not r["calibrated"] and "uncalibrated" in r["reason"]
    assert r["budget_pct"] == 15


def test_kville_weeks_raise_the_ceiling():
    assert budget.ceiling_pct(datetime(2027, 1, 12, 3, tzinfo=timezone.utc)) == 35
    assert budget.ceiling_pct(datetime(2027, 2, 8, 12, tzinfo=timezone.utc)) == 15
    assert budget.ceiling_pct(datetime(2027, 2, 8, 4, tzinfo=timezone.utc)) == 35


@pytest.mark.parametrize("pct_used,tier,ok,allowed", [
    (8.9, "full", True, "full"),          # 59% of 15%
    (9.3, "full", False, "standard"),     # 62%
    (9.3, "standard", True, "standard"),
    (13.0, "full", False, "quick"),       # 87%: past both lines
    (13.0, "standard", False, "quick"),
    (20.0, "quick", True, "quick"),       # the quick take is never refused by budget
])
def test_tier_lines(root, pct_used, tier, ok, allowed):
    # sonnet output weight 5: tokens = pct * k / 5
    record(root, "s1", "2026-12-06T12:00:00Z", pct_used * 1000 / 5)
    r = budget.check(tier, AT, cfg())
    assert (r["ok"], r["allowed"]) == (ok, allowed), r
    assert r["used_pct"] == pytest.approx(pct_used)


def test_window_model_weights_and_duplicate_sessions(root):
    record(root, "old", "2026-11-29T12:00:00Z", 10_000)                 # outside the 7 days
    record(root, "s1", "2026-12-06T12:00:00Z", 100, "claude-opus-5-5")   # 100*5*1.67
    record(root, "s1", "2026-12-06T12:01:00Z", 120, "claude-opus-5-5", name="s1-snapshot")
    tokens, n = budget.week_use(AT, cfg())
    assert n == 1 and tokens == pytest.approx(120 * 5 * 1.67)


def test_unknown_model_counts_as_dearest():
    assert budget._model_weight("claude-mystery-9", config.load("budget")["model_weights"]) == 1.67


def test_pause_refuses_everything(root):
    (root / "ops").mkdir()
    (root / "ops" / "PAUSE").write_text("")
    r = budget.check("quick", AT)
    assert not r["ok"] and r["allowed"] == "baseline"


def test_cli_exit_codes(root, capsys):
    assert budget.main(["check", "--tier", "full", "--at", "2026-12-07T15:00:00Z"]) == 0
    assert budget.main(["check", "--tier", "huge"]) == 2
    (root / "ops").mkdir()
    (root / "ops" / "PAUSE").write_text("")
    assert budget.main(["check", "--tier", "standard"]) == 10
