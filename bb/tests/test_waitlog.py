"""bb.waitlog: the desk run's wait on the background full pull (level 3.4 seg 1)."""

import importlib.util
import re

from bb import config, waitlog


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_returns_as_soon_as_marker_appears(tmp_path):
    log = tmp_path / "pull.log"
    clock = Clock()

    def sleep(s):
        clock.sleep(s)
        if clock.t >= 30:
            log.write_text("bb pull --full · ...\nnext: bb baseline --case c --run r\n")
    ok, tail = waitlog.wait(log, ["next: bb baseline"], 540, 10, sleep=sleep, clock=clock)
    assert ok and clock.t == 30 and tail[-1].startswith("next: bb baseline")


def test_times_out_without_marker(tmp_path):
    log = tmp_path / "pull.log"
    log.write_text("still going\n")
    clock = Clock()
    ok, tail = waitlog.wait(log, ["next: bb baseline"], 95, 10, sleep=clock.sleep, clock=clock)
    assert not ok and clock.t == 95 and tail == ["still going"]


def test_a_log_that_never_appears_ends_the_wait_early(tmp_path, capsys, monkeypatch):
    clock = Clock()
    ok, tail = waitlog.wait(tmp_path / "none.log", ["next:"], 540, 10, sleep=clock.sleep, clock=clock, start_s=20)
    assert not ok and clock.t == 20 and tail == []
    monkeypatch.setitem(config.load("snapshot")["full"], "wait_start_s", 0)
    assert waitlog.main([str(tmp_path / "none.log"), "--until", "next:", "--max", "1"]) == 1
    assert "never started" in capsys.readouterr().out


def test_error_marker_and_missing_file(tmp_path, capsys):
    log = tmp_path / "pull.log"
    assert waitlog.found(log, ["x"]) == (False, [])
    log.write_text("bb pull --full: KeyError 'events'\n")
    assert waitlog.main([str(log), "--until", "next: bb baseline", "--until", "bb pull --full:", "--max", "1"]) == 0
    assert "marker found" in capsys.readouterr().out


def test_max_is_capped_by_config(tmp_path):
    assert waitlog.main([str(tmp_path / "x"), "--until", "y", "--max", "9999"]) == 2
    cfg = config.load("snapshot")["full"]
    assert cfg["wait_s"] <= cfg["wait_max_s"] < 600   # under the Bash tool's 10-minute ceiling


def test_desk_briefing_waits_with_waitlog_not_sleep():
    """Since segment 12 the driver prints the wait command; the run step only runs it."""
    text = (config.ROOT / "ops" / "run-steps" / "desk-briefing.md").read_text()
    assert "`wait`" in text and "600000" in text
    assert not re.search(r"`sleep \d+", text)
    src = (config.ROOT / "bb" / "desknext.py").read_text()
    assert "bb.waitlog" in src and "sleep" not in src
