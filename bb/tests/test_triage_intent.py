""""""

import re
from datetime import date

import pytest

from bb import config, triage

PACK = config.ROOT / triage.INTENT_PACK
PRODUCTS = {"G": "Every product", "K": "K-ville safety", "O": "Evening outlook", "L": "Ladder card",
            "F": "Failure pushes", "B": "Full briefing", "Q": "Quick take", "C": "Morning check-in",
            "R": "App readings", "S": "Smoke check"}


def test_every_rule_parses_with_a_unique_id_a_source_and_its_section():
    rules = triage.intent_rules()
    bullets = [ln for ln in PACK.read_text().splitlines() if ln.startswith("- **") and re.match(r"- \*\*[A-Z]-", ln)]
    assert len(bullets) == len(rules) >= 40
    for rid, r in rules.items():
        assert r["source"], f"{rid} has no source"
        assert r["section"].startswith(rid[0] + ". "), f"{rid} sits under {r['section']}"
        assert len(r["text"]) > 30


def test_every_product_has_a_section():
    secs = {r["section"] for r in triage.intent_rules().values()}
    for letter, name in PRODUCTS.items():
        assert any(s.startswith(f"{letter}. {name}") for s in secs), name


def test_duplicate_ids_are_refused(tmp_path):
    p = tmp_path / "i.md"
    p.write_text("Version: 9\n## G. x\n- **G-1** one rule long enough to count. *Source:* a\n"
                 "- **G-1** again the same id here. *Source:* b\n")
    with pytest.raises(ValueError, match="G-1"):
        triage.intent_rules(p)


def test_continuation_lines_join_and_source_splits(tmp_path):
    p = tmp_path / "i.md"
    p.write_text("Version: 2\n## Q. Quick\n- **Q-1** first part\n  second part. *Source:* the doc\n\nother text\n")
    r = triage.intent_rules(p)["Q-1"]
    assert r["text"] == "first part second part." and r["source"] == "the doc"
    assert triage.intent_version(p) == "2" and triage.intent_version() == "5"


def test_pack_matches_config_it_quotes():
    """If config moves, the pack must move with it (config wins over the pack)."""
    text, rules = PACK.read_text(), triage.intent_rules()
    kv, al, ld = config.load("kville"), config.load("alerts"), config.load("ladder")
    assert kv["threshold"]["card_copy"] in text
    assert rules["K-1"]["text"].startswith(f'Every K-ville push starts "{kv["safety"]["push_prefix"]}"')
    assert f'{kv["safety"]["push_prefix"]} {ld["rehearsal"]["push_label"]}' in rules["K-1"]["text"]
    assert f"No more than {al['kville']['daily_cap']} K-ville pushes" in rules["K-3"]["text"]
    h, m = map(int, al["kville"]["outlook"]["on_time_by_local"].split(":"))
    assert f"sent by {h - 12}:{m:02d} pm ET" in rules["O-1"]["text"]
    lo, hi = ld["flip"]["thresholds_pct"]
    assert f"crossed {lo}% or {hi}%" in rules["L-1"]["text"]
    assert f"moved {ld['flip']['min_change_pts']} points since the last number he was pushed" in rules["L-1"]["text"]
    assert f"({ld['flip']['hysteresis_pts']} points hysteresis)" in rules["L-1"]["text"]
    assert f"within {ld['flip']['soon_minutes']} minutes" in rules["L-1"]["text"]
    a, b = date.fromisoformat(ld["rehearsal"]["from"]), date.fromisoformat(ld["rehearsal"]["until"])
    assert f"({a.day} Dec-{b.day} Jan)" in rules["K-1"]["text"]
    assert al["briefing_ready"]["line"].startswith("Full briefing ready")


def test_pack_keeps_owners_words_and_the_decided_list():
    text = " ".join(PACK.read_text().split())
    for quote in ("not shy", "doesn't fully answer the question", "Silent failures", "spins up a thread"):
        assert quote in text
    assert "## Decided: not findings" in text and "never writes, corrects or estimates a weather number" in text
