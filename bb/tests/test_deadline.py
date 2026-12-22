"""Step 1 item 1.6: the forecasters' data commands stop on time with a named gap."""

import io
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bb import cli, deadline, ens, grib, nbm
from bb.tests.test_ens import END, FIX, INIT, START, sandbox  # noqa: F401  (fixture)

UTC = timezone.utc
ROOT = Path(__file__).resolve().parents[2]


def test_every_seat_data_command_has_a_limit_under_the_bash_limit():
    cfg = deadline.config.load("deadlines")
    env = (ROOT / "ops/env/bluebird-run/variables.env").read_text()
    bash_s = int(next(l.split("=")[1] for l in env.splitlines() if l.startswith("BASH_DEFAULT_TIMEOUT_MS"))) / 1000
    for cmd in ("ens", "nbm", "point", "obs", "official", "sounding", "runs", "initcheck", "climo", "trend", "rain",
                "wn3 point", "wn3 compare", "wn3 cross"):
        assert 0 < deadline.limit_for(cmd.split()) < bash_s, cmd
    assert deadline.limit_for(["wn3", "fetch"]) is None     # the wn3-fetch routine runs as long as it needs
    assert deadline.limit_for(["pull", "--full"]) is None
    assert cfg["ens_source_s"] < deadline.limit_for(["ens"])


def test_limit_lookup_and_switch(monkeypatch):
    cfg = {"commands": {"wn3 point": 30, "ens": 300}}
    assert deadline.limit_for(["wn3", "point", "krdu"], cfg) == 30
    assert deadline.limit_for(["wn3", "fetch"], cfg) is None
    assert deadline.limit_for(["ens", "--case", "c"], cfg) == 300
    assert deadline.limit_for(["show", "x"], cfg) is None      # unlisted commands have no limit
    monkeypatch.setenv("BB_DEADLINE_OFF", "1")
    assert deadline.limit_for(["ens"], cfg) is None


def test_timer_prints_a_named_gap_and_exits():
    out, exits = io.StringIO(), []
    t = deadline.arm(["ens", "--case", "c"], out=out, exit_fn=exits.append, cfg={"commands": {"ens": 0.05}})
    t.join(2)
    assert exits == [0]
    text = out.getvalue()
    assert text.startswith("bb ens · stopped at its 0 s limit")
    assert "\ngaps: bb ens did not finish within its 0 s limit" in text


def test_python_m_bb_stops_a_hung_command(tmp_path):
    # A real process: a command that would hang stops at its limit and exits 0 with the gap line.
    cfg = tmp_path / "deadlines.yaml"
    cfg.write_text("commands: {ens: 1}\n")
    code = ("import sys, time, runpy\n"
            "from bb import config, cli\n"
            "real = config.load\n"
            f"config.load = lambda n: {{'commands': {{'ens': 1}}}} if n == 'deadlines' else real(n)\n"
            "cli.main = lambda argv=None: time.sleep(30)\n"
            "sys.argv = ['bb', 'ens']\n"
            "runpy.run_module('bb', run_name='__main__')\n")
    t0 = time.monotonic()
    p = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=20,
                       env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin:/bin"})
    assert time.monotonic() - t0 < 10
    assert p.returncode == 0, p.stderr
    assert "gaps: bb ens did not finish within its 1 s limit" in p.stdout


# ----- bb ens: whole members until the limit ----------------------------------------------
def _jobs(members, steps=3):
    e = grib.IdxEntry(0, 0, 9, "d", "2t", "sfc", "0", "")
    return [(m, "instant", f, f"u/{m}/{f}", e) for m in members for f in range(steps)]


def test_fetch_until_keeps_all_members_when_in_time():
    jobs = _jobs(["cf00", "pf01", "pf02"])
    kept_jobs, msgs, kept = ens.fetch_until(jobs, time.monotonic() + 5, 2, None,
                                             fetch=lambda job, g: job[0].encode())
    assert kept == 3 and kept_jobs == jobs and msgs[0] == b"u/cf00/0"


def test_fetch_until_keeps_only_whole_members_at_the_limit():
    slow = {"pf02"}

    def fetch(job, g):
        if job[0].split("/")[1] in slow:
            time.sleep(1.0)
        return b"x"

    jobs = _jobs(["pf02", "cf00", "pf01"])
    kept_jobs, msgs, kept = ens.fetch_until(jobs, time.monotonic() + 0.3, 4, None, fetch=fetch)
    assert kept == 2 and {j[0] for j in kept_jobs} == {"cf00", "pf01"}
    assert len(kept_jobs) == len(msgs) == 6            # every kept member has all its steps


def test_fetch_until_raises_a_real_fetch_error():
    def fetch(job, g):
        raise OSError("boom")
    with pytest.raises(OSError):
        ens.fetch_until(_jobs(["cf00"]), time.monotonic() + 2, 1, None, fetch=fetch)


def test_pull_grib_with_a_past_deadline_names_the_stop():
    text = (FIX / "ecmwf_enfo_t12z_12h.index").read_text()

    def getter(u, rng):
        if u.endswith(".index"):
            f = int(u.split("-")[-3].rstrip("h"))
            return text.replace('"step": "12"', f'"step": "{f}"').encode()
        time.sleep(0.2)
        a, b = rng.split("=")[1].split("-")
        return b"GRIB" + b"\0" * (int(b) - int(a) - 3)

    def decode(msg, lat, lon):
        return grib.PointValue(270.0, lat, lon, 10.0, "2t", "K", "202611300000")

    r = ens.pull_grib("ecmwf", INIT, START, END, {"lat": 36, "lon": -79}, getter=getter, decode=decode,
                      deadline=time.monotonic() + 0.05)
    assert r["stopped_at_deadline"] and r["members_kept"] < r["members_available"] == 50


def test_bb_ens_names_the_shortfall(sandbox, monkeypatch):  # noqa: F811
    def pull(src, init, s, e, place, now=None, deadline=None):
        assert deadline is not None
        return {"source": src, "init_utc": "2026-11-29T12:00:00Z", "native_step_h": 3, "fhours": [12],
                "inst": {"cf00": {"2026-11-30T00:00:00Z": 270.0}}, "period_min": {}, "period_min_end": {},
                "members_available": 51, "members_kept": 1, "stopped_at_deadline": True}
    monkeypatch.setattr(ens, "plan_cycle", lambda *a, **k: INIT)
    monkeypatch.setattr(ens, "pull_grib", pull)
    monkeypatch.setattr(cli, "_now", lambda: datetime(2026, 11, 29, 20, tzinfo=UTC))
    assert cli.main(["ens", "--source", "ecmwf"]) == 0
    rec = json.loads(next((sandbox / "cases" / "test-case" / "data").glob("*.json")).read_text())
    assert any(g.startswith("ecmwf: 1 of 51 members arrived inside the 240 s limit") for g in rec["gaps"])


def test_bb_nbm_with_no_cycle_is_a_gap_not_a_traceback(sandbox, monkeypatch, capsys):  # noqa: F811
    def none(now, getter=None, max_back_h=12):
        assert max_back_h == 18
        raise LookupError(f"no NBM cycle found in the last {max_back_h} hours")
    monkeypatch.setattr(nbm, "latest_cycle", none)
    monkeypatch.setattr(cli, "_now", lambda: datetime(2026, 11, 29, 20, tzinfo=UTC))
    assert cli.main(["nbm"]) == 0
    assert "gaps: nbm: no NBM cycle found in the last 18 hours" in capsys.readouterr().out
