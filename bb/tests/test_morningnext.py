"""The 7:12 am morning run's driver (level 4.5 segment 7): code runs the sequence; the session only
writes cards and pushes."""

import json
import subprocess
from datetime import datetime, timezone

import pytest

from bb import config, dispatchnext as dn, morningnext as mn, watchpush


@pytest.fixture(autouse=True)
def _shadow_modes(monkeypatch):
    """These tests were written for the shadow week"""
    from bb import config as _cfg
    real = _cfg.load

    def load(name, *a, **k):
        d = real(name, *a, **k)
        if name == "alerts":
            d = {**d, "standing_watch": {**d["standing_watch"], "mode": "shadow"},
                 "lookahead": {**d["lookahead"], "mode": "shadow"}}
        return d
    monkeypatch.setattr(_cfg, "load", load)


RUN = "m20261221T121500Z"
NOW = datetime(2026, 12, 21, 12, 15, tzinfo=timezone.utc)
SLOT = "dm-20261221"


def _screen(root, cards):
    p = root / "watch" / "runs" / f"{RUN}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"run": RUN, "local_date": "2026-12-21", "cards": cards, "gaps": [], "notes": [],
                             "places": [{"id": "kbos", "role": "home"}], "wn3": {}}))


class Fake:
    def __init__(self, root, cards=(), screen_ok=True):
        self.root, self.calls, self.cards, self.screen_ok = root, [], list(cards), screen_ok

    def __call__(self, module, argv):
        key = f"{module} {argv[0]}" if argv and not argv[0].startswith("-") else module
        self.calls.append(key)
        if key == "dispatch slot":
            return 0, json.dumps({"slot": SLOT})
        if key == "watch screen":
            if not self.screen_ok:
                return 99, "OSError: boom"
            _screen(self.root, self.cards)
            return 0, "screen ok"
        if key in ("watchcards batch", "dispatch cards"):
            i = argv.index("--batch") + 1
            p = dn.Path(argv[i]) if dn.Path(argv[i]).is_absolute() else self.root / argv[i]
            b = json.loads(p.read_text()) if p.exists() else {"writes": []}
            b["writes"].append({"doc_id": key})
            p.write_text(json.dumps(b))
            return 0, "ok"
        return 0, "ok"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "out").mkdir()
    return tmp_path


def drive(fake, monkeypatch, pushed="sent", cards_result="written"):
    monkeypatch.setattr(dn, "_run", fake)
    seen, kw = [], {}
    for _ in range(20):
        ins = mn.next_instruction(RUN, now=NOW, no_commit=True, **kw)
        seen.append(ins)
        kw = {}
        if ins["do"] == "done":
            return seen
        if ins["do"] == "write_cards":
            kw["cards_result"] = cards_result
        elif ins["do"] == "push":
            kw["pushed"] = pushed
    raise AssertionError("no done")


def test_quiet_morning_writes_cards_and_records_without_a_push(root, monkeypatch):
    f = Fake(root)
    seen = drive(f, monkeypatch)
    assert [s["do"] for s in seen] == ["write_cards", "write_cards", "done"]
    assert f.calls[:4] == ["dispatch slot", "snapshot write", "watch screen", "watchcards batch"]
    assert seen[-1]["closing"].startswith(f"{SLOT} ok · pushes: none · cards: written")


def test_heads_up_in_shadow_is_recorded_not_pushed(root, monkeypatch):
    card = {"id": "sw-kbos-snow-2026-12-25", "place": "kbos", "group": "snow", "first": "2026-12-25",
            "last": "2026-12-25", "level": "heads_up", "p_max": 0.5, "why": "x"}
    seen = drive(Fake(root, [card]), monkeypatch)
    assert "push" not in [s["do"] for s in seen]
    assert "pushes: 1 shadow" in seen[-1]["closing"]
    assert list((root / "alerts" / "shadow").glob("*.json"))


def test_real_pushes_go_one_at_a_time_and_are_closed(root, monkeypatch):
    pushes = [{"kind": "sw_heads_up", "case": f"c{i}", "group": "snow", "p": 0.5, "line": f"Heads-up {i}",
               "alert_id": f"sw-heads-up-c{i}", "ok": True, "why": "", "mode": "on", "screen": RUN,
               "local_date": "2026-12-21"} for i in (1, 2)]
    monkeypatch.setattr(watchpush, "decide", lambda *a, **k: [dict(p) for p in pushes])
    done = []
    monkeypatch.setattr(watchpush, "done", lambda run, aid, res, now, root, do_commit=True: done.append((aid, res)) or (0, ""))
    seen = drive(Fake(root, []), monkeypatch)
    msgs = [s["message"] for s in seen if s["do"] == "push"]
    assert msgs == ["<routine_summary>Heads-up 1</routine_summary>", "<routine_summary>Heads-up 2</routine_summary>"]
    assert done == [("sw-heads-up-c1", "sent"), ("sw-heads-up-c2", "sent")]
    assert "sw-heads-up-c1: sent, sw-heads-up-c2: sent" in seen[-1]["closing"]


def test_a_failed_screen_fails_the_run_but_still_saves_and_writes_the_footer(root, monkeypatch):
    seen = drive(Fake(root, screen_ok=False), monkeypatch)
    assert [s["do"] for s in seen] == ["write_cards", "done"]
    assert "FAILED (screen_failed)" in seen[-1]["closing"]


def test_rehearsal_replays_a_recorded_week_and_leaves_the_repo_alone():
    from bb import rehearse_morning
    before = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, cwd=config.ROOT).stdout
    r = rehearse_morning.rehearse(rehearse_morning.date(2026, 1, 21), 8, "kbos")
    after = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, cwd=config.ROOT).stdout
    assert before == after
    assert r["within_cap"] and len(r["mornings"]) == 8
    assert any(p.startswith("SHADOW: Boston") and "4 inches or more of snow" in p for m in r["mornings"] for p in m["pushes"])


def test_rehearsed_week_with_a_plan_place_opens_nothing_before_arrival():
    from bb import rehearse_morning
    home = rehearse_morning.rehearse(rehearse_morning.date(2025, 2, 3), 4, "kbos")
    plan = rehearse_morning.rehearse(rehearse_morning.date(2025, 2, 3), 4, "kbos",
                                     plan_from=rehearse_morning.date(2025, 2, 7))
    assert any("snow at Boston Logan (KBOS) Thu" in c for c in home["mornings"][3]["cards"])
    cards = [c for m in plan["mornings"] for c in m["cards"]]
    assert not any(c.endswith(" Thu") for c in cards)
    assert any("at Boston Logan (KBOS) Fri" in c for c in cards)


def test_morning_run_ids_are_valid_run_ids():
    from bb import runmeta
    assert runmeta.valid_run_id("m20261213T083454Z")
