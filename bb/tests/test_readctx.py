"""Reading context (level 4.2 segment 2): each reading gets what KRDU, RTMA/RTMA-RU, Synoptic and
WeatherNext read at that minute, nearest native time within tolerance, never interpolated; a
failing source is a named gap; lines merge by union and retries stop once complete or final."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from bb import readctx as rc, readings, units, wn3

FIX = Path(__file__).parent / "fixtures" / "readctx"
UTC = timezone.utc


def reading(tid="t1", read="2026-12-09T02:31:00Z", app_f=41):
    return {"tap_id": tid, "read_utc": read, "night": "2026-12-08", "app_f": app_f}


class Fake:
    def __init__(self, fail=(), krdu_1min=True):
        self.cfg = rc.settings()
        self.fail, self.k1 = set(fail), krdu_1min
        self.calls = []

    def _chk(self, name):
        self.calls.append(name)
        if name in self.fail:
            raise ConnectionResetError(f"{name} reset (recorded)")

    def krdu(self, a, b):
        self._chk("krdu")
        return rc.parse_krdu((FIX / "krdu_5min_20261209T02.csv").read_text())

    def krdu_1min(self, a, b):
        self._chk("krdu_1min")
        return [{"valid_utc": "2026-12-09T02:31:00Z", "t_k": round(units.f_to_k(41), 3)}] if self.k1 else []

    def rtma(self, kind, valid):
        self._chk(kind)
        self.calls.append(f"{kind}@{valid:%H%M}")
        return {"zip27708": 279.1, "kville_gps": 278.6} if kind == "rtma" else {"zip27708": 279.0, "kville_gps": 278.4}

    def synoptic(self, a, b):
        self._chk("synoptic")
        return [{"stid": "D1234", "network": "CWOP", "distance_mi": 0.8,
                 "rows": [{"valid_utc": "2026-12-09T02:20:00Z", "t2m_k": 279.5},
                          {"valid_utc": "2026-12-09T02:35:00Z", "t2m_k": 279.3}]},
                {"stid": "FAR", "network": "X", "distance_mi": 3.0,
                 "rows": [{"valid_utc": "2026-12-09T01:50:00Z", "t2m_k": 280.0}]}]

    def wn3(self, place, kind):
        self._chk("wn3")
        var = "temperature_2m_p50" if kind == "surface" else "station_head_temperature_2m_p50"
        old = wn3.PointSeries(place, datetime(2026, 12, 8, 12, tzinfo=UTC), np.array([14, 15]), {var: np.array([280.0, 279.0])})
        new = wn3.PointSeries(place, datetime(2026, 12, 8, 18, tzinfo=UTC), np.array([8, 9]), {var: np.array([278.5, 278.0])})
        late = wn3.PointSeries(place, datetime(2026, 12, 9, 6, tzinfo=UTC), np.array([1]), {var: np.array([270.0])})
        return [old, new, late]


def test_metar_temperature_groups():
    assert rc.metar_temp_c("KRDU 090251Z 00000KT 10SM BKN250 04/02 A3024 RMK AO2 SLP240 T00440022") == (4.4, 0.1)
    assert rc.metar_temp_c("KRDU 090205Z AUTO 00000KT 10SM 06/01 A3024 RMK T00600010 MADISHF") == (6.0, 0.1)
    assert rc.metar_temp_c("KXYZ 090205Z AUTO 00000KT 10SM M02/M05 A3024") == (-2, 1.0)


def test_recorded_krdu_5min_rows():
    rows = rc.parse_krdu((FIX / "krdu_5min_20261209T02.csv").read_text())
    kinds = {r["valid_utc"]: r["type"] for r in rows}
    assert kinds["2026-12-09T02:51:00Z"] == "routine" and kinds["2026-12-09T02:50:00Z"] == "5min"


def test_fill_takes_nearest_native_times_and_names_them():
    ln = rc.fill(reading(), Fake())
    c, u = ln["context"], ln["used"]
    assert u["krdu"]["valid_utc"] == "2026-12-09T02:30:00Z" and c["krdu_k"] == pytest.approx(273.15 + 5.0)
    assert c["krdu_1min_k"] == pytest.approx(units.f_to_k(41), abs=1e-3)
    assert u["rtma"]["valid_utc"] == "2026-12-09T03:00:00Z" and c["rtma_k"] == 279.1 and c["rtma_kville_gps_k"] == 278.6
    assert u["rtma_ru"]["valid_utc"] == "2026-12-09T02:30:00Z" and c["rtma_ru_k"] == 279.0
    assert [s["stid"] for s in c["synoptic"]] == ["D1234"] and c["synoptic"][0]["valid_utc"] == "2026-12-09T02:35:00Z"
    # newest run that covers 03:00 (nearest whole hour); the 06Z run starts after the reading
    assert c["wn3_krdu_k"] == 278.0 and u["wn3_krdu"]["init_utc"] == "2026-12-08T18:00:00Z" and u["wn3_krdu"]["lead_h"] == 9
    assert ln["gaps"] == ["econet: not registered (NC State CLOUDS)"]


def test_rtma_times_never_stretch():
    hr, ru = rc.rtma_times(datetime(2026, 12, 9, 2, 31, tzinfo=UTC), rc.settings())
    assert hr == datetime(2026, 12, 9, 3, tzinfo=UTC) and ru == datetime(2026, 12, 9, 2, 30, tzinfo=UTC)
    hr, ru = rc.rtma_times(datetime(2026, 12, 9, 2, 7, 30, tzinfo=UTC), rc.settings())
    assert ru == datetime(2026, 12, 9, 2, 0, tzinfo=UTC)
    assert rc.rtma_url("rtma_ru", ru).endswith("rtma2p5_ru.20261209/rtma2p5_ru.t0200z.2dvaranl_ndfd.grb2")


def test_a_failing_source_is_a_named_gap():
    ln = rc.fill(reading(), Fake(fail={"rtma_ru", "synoptic"}))
    assert ln["context"]["krdu_k"] is not None and "rtma_ru_k" not in ln["context"]
    assert any(g.startswith("rtma_ru: ConnectionResetError") for g in ln["gaps"])
    assert any(g.startswith("synoptic:") for g in ln["gaps"])


def test_run_retries_only_what_is_missing_then_stops(tmp_path):
    rs = [reading(), reading("t2", "2026-12-09T04:25:00Z")]
    now = datetime(2026, 12, 9, 4, 34, tzinfo=UTC)
    res = rc.run("a20261209T043400Z", rs, Fake(fail={"rtma_ru"}, krdu_1min=False), now, tmp_path)
    assert res["filled"] == 1 and res["waiting"] == 1            # t2 is 9 minutes old: waits
    src = Fake(krdu_1min=True)
    rc.run("a20261209T053400Z", rs, src, now + timedelta(hours=1), tmp_path)
    m = rc.merged(tmp_path)
    assert m["t1"]["final"] and m["t1"]["context"]["rtma_ru_k"] == 279.0 and m["t1"]["context"]["krdu_k"] is not None
    assert src.calls.count("krdu") == 1          # t1 asked only for what it missed; t2 for everything
    assert not m["t2"]["final"] and any(g.startswith("krdu:") for g in m["t2"]["gaps"])   # fixture ends 03:00
    res = rc.run("a20261209T063400Z", rs, Fake(), now + timedelta(hours=2), tmp_path)
    assert res["filled"] == 1                     # only t2 is retried
    assert all(p.name.startswith("a2026") for p in (tmp_path / "2026-12-08").iterdir())


def test_final_after_72_hours_even_if_incomplete(tmp_path):
    now = datetime(2026, 12, 12, 3, tzinfo=UTC)
    rc.run("a20261212T030000Z", [reading()], Fake(fail={"synoptic"}), now, tmp_path)
    assert rc.merged(tmp_path)["t1"]["final"]


def test_display_rule_check_flags_other_side_near_the_line():
    ctx = {"t1": {"context": {"krdu_k": units.f_to_k(31.0), "rtma_ru_k": units.f_to_k(35.0)}}}
    out = rc.display_rule_check([reading(app_f=32)], ctx)
    assert out["near_line"] == 1 and out["near_line_other_side"][0]["ref"] == "krdu_k"


def test_cli_passthrough(tmp_path, monkeypatch):
    called = {}
    monkeypatch.setattr(rc, "main", lambda argv: called.setdefault("argv", argv) and 0)
    readings.main(["context", "--run", "a20261209T053400Z"])
    assert called["argv"] == ["--run", "a20261209T053400Z"]
