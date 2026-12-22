"""Step 1 F2 1.6 live check: per-seat waits inside one tool call, from the hook audit."""
import json

from bb import seatwait


def test_longest_gap_after_a_bash_call_per_seat(tmp_path):
    rows = [{"agent_type": "red-team", "agent_id": "a", "tool": "Bash", "ts": "2026-12-19T11:20:00Z"},
            {"agent_type": "red-team", "agent_id": "a", "tool": "Read", "ts": "2026-12-19T11:35:07Z"},   # 907 s
            {"agent_type": "red-team", "agent_id": "a", "tool": "Read", "ts": "2026-12-19T12:05:00Z"},   # after Read
            {"agent_type": "wildcard", "agent_id": "b", "tool": "Bash", "ts": "2026-12-19T11:20:00Z"},
            {"agent_type": "wildcard", "agent_id": "b", "tool": "Bash", "ts": "2026-12-19T11:24:00Z"},
            {"agent_type": None, "agent_id": None, "tool": "Bash", "ts": "2026-12-19T11:00:00Z"}]
    w = seatwait.waits(rows)
    assert w["red-team"]["max_s"] == 907 and w["wildcard"]["max_s"] == 240 and "desk" not in w
    p = tmp_path / "s.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    assert seatwait.main([str(p), "--over", "300"]) == 1
    assert seatwait.main([str(p), "--over", "1000"]) == 0
