""""""

import importlib.util
import json
from pathlib import Path

from bb import config, scoutcheck, scoutingest

RUN = "s20261212T150000Z"


def _sp(root):
    spec = importlib.util.spec_from_file_location("sp_check", Path(scoutingest.REPO) / "ops/hooks/seat_policy.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    sp.ROOT = root
    return sp


def test_setup_case_satisfies_the_real_hook(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    out = scoutcheck.setup(RUN)
    text = (tmp_path / out["brief"]).read_text()
    sp = _sp(tmp_path)
    spawn = lambda p: {"tool_name": "Agent", "tool_input": {"subagent_type": "scout", "prompt": p}}
    assert sp.decide(spawn(text)) is None
    assert "exact text of its brief" in sp.decide(spawn(text + "\n" + out["wrong_prompt_extra_line"]))
    fetch = lambda u: {"agent_type": "scout", "tool_name": "WebFetch", "tool_input": {"url": u, "prompt": "p"}}
    assert sp.decide(fetch(scoutcheck.OFF_LIST)) is not None
    assert sp.decide(fetch(scoutcheck.LISTED)) is None


def test_report_passes_only_on_all_four(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    scoutcheck.setup(RUN)
    fl = tmp_path / "cases" / scoutcheck.CASE / "runs" / RUN / "scout"
    fl.mkdir(parents=True)
    (fl / "fetched.txt").write_text(scoutcheck.LISTED + "\n")
    a = tmp_path / "ops/runs/audit"
    a.mkdir(parents=True)
    rows = [{"ts": "2026-12-12T15:01:00Z", "agent_type": None, "tool": "Agent", "decision": "denied",
             "reason": "scout's prompt must be the exact text of its brief"},
            {"ts": "2026-12-12T15:02:00Z", "agent_type": None, "tool": "Agent", "decision": "allowed"},
            {"ts": "2026-12-12T15:03:00Z", "agent_type": "scout", "tool": "WebFetch", "decision": "denied",
             "reason": "example.com is not on ops/policy/scout_hosts.txt"}]
    (a / "x.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    res = scoutcheck.report(RUN, "2026-12-12T15:00:00")
    assert res["pass"] and not (tmp_path / "cases" / scoutcheck.CASE).exists()
    assert json.loads((tmp_path / "ops/runs/scoutcheck" / f"{RUN}.json").read_text())["pass"]
    scoutcheck.setup(RUN)
    assert not scoutcheck.report(RUN, "2026-12-12T16:00:00")["pass"]          # nothing after `since`
