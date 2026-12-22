"""Step 4 Q2: "Pause notifications" stops every push, the briefing's and the 7:12 am ones included."""

import json
from datetime import datetime, timezone

import pytest

from bb import config, desknext, dispatchnext as dn, morningnext as mn, pushtaps, watch, watchpush

NOW = datetime(2026, 12, 21, 12, 16, tzinfo=timezone.utc)      # 7:16 am ET
PAUSE = {"tap_id": "t1", "kind": "pause_pushes", "value": True, "tapped_utc": "2026-12-21T10:00:00Z"}
LIMIT = {"tap_id": "t2", "kind": "push_limit", "value": True, "tapped_utc": "2026-12-21T09:00:00Z", "n": 2}


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "out/taps/taps").mkdir(parents=True)
    return tmp_path


def _appstate(root, taps):
    """What `bb.appstate` writes from a listing, without the subprocess."""
    from bb import appstate

    def run(module, argv):
        assert module == "appstate"
        (root / pushtaps.APPSTATE).write_text(json.dumps(appstate.state(taps, now=NOW)))
        return 0, ""
    return run


def test_load_reads_the_listing_and_never_an_older_answer(root, monkeypatch):
    monkeypatch.setattr(dn, "_run", _appstate(root, [PAUSE, LIMIT]))
    st = pushtaps.load("listed", root)
    assert st["pushes_paused"] and st["push_limit"] == {"n": 2, "tapped_utc": "2026-12-21T09:00:00Z"}
    assert pushtaps.load("failed", root) is None and not (root / pushtaps.APPSTATE).exists()


def test_the_briefing_push_asks_for_the_pause_and_obeys_it(root, monkeypatch):
    from bb import briefing
    monkeypatch.setattr(briefing.bbcase, "case_path", lambda c: root)
    monkeypatch.setattr(dn, "_run", _appstate(root, [PAUSE]))
    st = {"case": "morning-20261221", "run": "d20261221T111549Z", "step": "cards_written", "notes": [], "log": []}
    assert desknext.push_ready(st, NOW)["do"] == "list_taps" and st["step"] == "taps"
    assert desknext.step_taps(st, "listed", NOW) is None and st["step"] == "finish"
    assert not list(root.glob("alerts/*.json"))


def test_the_morning_pushes_ask_for_the_pause_and_obey_it(root, monkeypatch):
    rec = {"run": "m20261221T121246Z", "local_date": "2026-12-21", "cards": [], "places": []}
    watch.runs_dir(root).mkdir(parents=True)
    (watch.runs_dir(root) / f"{rec['run']}.json").write_text(json.dumps(rec))
    asked = []

    def decide(rec, prev, hist, now, root, appstate=None):
        asked.append(appstate)
        return [{"case": "c1", "ok": not (appstate or {}).get("pushes_paused"), "why": "paused", "mode": "on"}]
    monkeypatch.setattr(watchpush, "decide", decide)
    monkeypatch.setattr(dn, "_run", _appstate(root, [PAUSE]))
    st = {"run": rec["run"], "screen": rec["run"], "notes": [], "partial": [], "log": []}
    assert mn.step_decide(st, NOW)["do"] == "list_taps" and st["step"] == "taps"
    assert mn.step_decide(st, NOW, "listed") is None
    assert asked[0] is None and asked[-1]["pushes_paused"] and st["queue"] == [] and st["step"] == "push"
