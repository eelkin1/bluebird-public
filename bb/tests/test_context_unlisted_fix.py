"""Fix thread t20261212T124720Z"""

import json
from pathlib import Path

from bb import context

ROOT = Path(__file__).resolve().parents[2]
BOTH = ["mcp__Google-Calendar__suggest_time", "mcp__Google_Calendar__suggest_time"]


def test_suggest_time_counts_as_known_both_spellings():
    assert context.unlisted_tools(BOTH) == []
    assert context.unlisted_tools(BOTH + ["mcp__Google-Calendar__brand_new_tool"]) == \
        ["mcp__Google-Calendar__brand_new_tool"]


def test_refused_known_is_never_allowed():
    pol = json.loads((ROOT / "ops/policy/context_tools.json").read_text())
    assert not set(pol["refused_known"]) & set(pol["allowed"])
