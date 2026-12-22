"""Level 2.3 segment 4: issuance-time ensemble cycles, raw rows and features (offline)."""

from datetime import date, datetime, timezone

import pytest

from bb import btens, ens, units

UTC = timezone.utc


def test_cycle_at_uses_the_live_availability_rule():
    # 16:22 EST = 21:22Z; GEFS +4.2 h -> 12Z (18Z not until 22:12Z); ECMWF +7.8 h -> 12Z (19:48Z).
    assert btens.cycle_at("gefs", date(2025, 1, 20), "16:22") == datetime(2025, 1, 20, 12, tzinfo=UTC)
    assert btens.cycle_at("ecmwf", date(2025, 1, 20), "16:22") == datetime(2025, 1, 20, 12, tzinfo=UTC)


def _fake_pull(fail_first=False):
    calls = []

    def pull(source, init, start, end, place):
        calls.append(init)
        if fail_first and len(calls) == 1:
            raise OSError("404")
        return {"inst": {"m1": {"2025-01-21T03:00:00Z": 272.0}, "m2": {"2025-01-21T03:00:00Z": 275.0}},
                "period_min": {"m1": [271.0]}, "period_min_end": {"m1": {"2025-01-21T09:00:00Z": 271.0}}}
    return pull, calls


def test_night_rows_and_fallback_to_previous_cycle():
    pull, calls = _fake_pull(fail_first=True)
    rows = btens.night_rows("gefs", date(2025, 1, 20), pull=pull)
    assert calls == [datetime(2025, 1, 20, 12, tzinfo=UTC), datetime(2025, 1, 20, 6, tzinfo=UTC)]
    assert {r["cycle"] for r in rows} == {"20250120T06Z"} and len(rows) == 3


def test_gap_row_when_no_run():
    rows = btens.night_rows("gefs", date(2025, 1, 20), pull=lambda *a: (_ for _ in ()).throw(OSError()))
    assert [r["kind"] for r in rows] == ["gap"]


def test_features_respect_checkpoints():
    k = lambda f: units.to_si(f, "degF", "temperature")
    rows = [{"night": "2025-01-20", "issuance": "16:22", "source": "gefs", "cycle": "20250120T12Z", "member": m,
             "kind": kind, "valid_utc": t, "value": v}
            for m, kind, t, v in [("m1", "inst", "2025-01-21T03:00:00Z", k(33)), ("m1", "pmin", "2025-01-21T09:00:00Z", k(30)),
                                  ("m2", "inst", "2025-01-21T03:00:00Z", k(32)), ("m2", "inst", "2025-01-21T09:00:00Z", k(35))]]
    f = btens.features(rows)[0]
    assert f["gefs_frac_s"] == pytest.approx(0.5 * 0.9)          # m2 at 32 F: H32 only
    assert f["gefs_frac_by_6am"] == pytest.approx(0.5 + 0.5 * 0.9)
    assert f["members"] == 2


def test_collect_keeps_period_min_window_ends():
    class PV:
        def __init__(self, v, valid):
            self.value, self.valid = v, valid
    jobs = [("m1", "instant", 3, "u", None), ("m1", "min0-3", 3, "u", None)]
    msgs = [b"a", b"b"]
    vals = iter([PV(270.0, "202501210300"), PV(269.0, "202501210300")])
    w = {}
    inst, pmin = ens.collect(jobs, msgs, {"lat": 0, "lon": 0}, decode=lambda m, a, b: next(vals), windows=w)
    assert pmin == {"m1": [269.0]} and w == {"m1": {"2025-01-21T03:00:00Z": 269.0}}
