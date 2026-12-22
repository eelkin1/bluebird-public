"""bb.ledger: K-ville predictions and outcomes (level 2.4 segment 13)."""

import json
from datetime import date, datetime, timezone

import pytest

from bb import ledger

UTC = timezone.utc
NOW = datetime(2027, 1, 12, 21, 30, tzinfo=UTC)
RUN = "r20270112T213000Z"


def grace_rec():
    ok = {"night": "2027-01-12", "lead": 1, "status": "ok", "number_a": 0.6312, "q_s": 0.55, "q_06": 0.7,
          "paths": {"cold": 0.6, "ice": 0.08, "snow": 0.0, "other": 0.0},
          "payload": {"number_a_pct": 63, "split_pct": {"cold": 60, "ice": 8}, "dominant": "cold",
                      "number_b_pct": 6, "confidence": "moderate", "rank": 1}}
    gap = {"night": "2027-01-13", "lead": 2, "status": "gap", "reason": "temperature guidance missing"}
    return {"issued": "2027-01-12", "issued_utc": "2027-01-12T21:22:00Z", "nights": [ok, gap]}


def test_lines_are_stamped_hashed_and_run_unique(tmp_path):
    p = ledger.append(ledger.predictions_from_grace(grace_rec()), RUN, NOW, version="abc1234", root=tmp_path)
    assert p == tmp_path / "2027" / "01" / "12" / f"{RUN}.jsonl"
    lines = ledger.read(tmp_path)
    assert [l["status"] for l in lines] == ["ok", "gap"] and "p_raw" not in lines[1]
    assert lines[0]["p_raw"] == 0.6312 and lines[0]["p_displayed"] == 63 and lines[0]["paths"]["ice"] == 0.08
    assert all(l["desk_version"] == "abc1234" and l["run_id"] == RUN and len(l["hash"]) == 64 for l in lines)
    assert ledger.verify(tmp_path) == []
    # a second run writes its own file, never this one
    p2 = ledger.append(ledger.predictions_from_grace(grace_rec()), "r20270112T213100Z", NOW, version="x", root=tmp_path)
    assert p2 != p and len(p.read_text().splitlines()) == 2


def test_verify_catches_an_edited_line(tmp_path):
    p = ledger.append(ledger.predictions_from_grace(grace_rec()), RUN, NOW, version="v", root=tmp_path)
    p.write_text(p.read_text().replace('"p_displayed": 63', '"p_displayed": 70'))
    assert ledger.verify(tmp_path, date(2027, 1, 12)) == [f"{p}:1 hash mismatch"]


def test_bad_run_id_and_kind_refused(tmp_path):
    with pytest.raises(ledger.Invalid):
        ledger.append([], "../evil", NOW, root=tmp_path)
    with pytest.raises(ledger.Invalid):
        ledger.append([{"kind": "gossip"}], RUN, NOW, version="v", root=tmp_path)


def test_e_phys_from_readings_and_logger():
    night = date(2027, 1, 12)        # Tuesday: S = 01:00 EST = 06:00Z on the 13th
    rd = [{"read_utc": "2027-01-13T02:30:00Z", "temp_k": 272.6},     # 31.0 °F at 9:30 pm
          {"read_utc": "2027-01-13T06:30:00Z", "temp_k": 272.0}]
    s, two = ledger.phys_lines(night, rd, "readings")
    assert s["checkpoint"] == "s" and s["crossed_h31"] is True and s["crossed_h32"] is True and s["y"] == 1.0
    assert two["checkpoint_utc"] == "2027-01-13T07:00:00Z" and two["readings"] == 2 and s["min_k"] == 272.6
    at32 = [{"read_utc": "2027-01-13T02:30:00Z", "temp_k": 273.15}]  # 32.0 °F: the policy line
    lg = ledger.phys_lines(night, at32, "logger")[0]
    assert lg["crossed_h32"] is True and lg["crossed_h31"] is False and lg["y"] == pytest.approx(0.9)
    rd32 = ledger.phys_lines(night, at32, "readings")[0]
    assert rd32["crossed_h32"] is True and rd32["crossed_h31"] is None and rd32["y"] is None
    warm = [{"read_utc": "2027-01-13T02:30:00Z", "temp_k": 273.4}]   # 32.4 °F: below 32.5
    assert ledger.phys_lines(night, warm, "readings")[0]["crossed_h32"] is True
    mild = [{"read_utc": "2027-01-13T02:30:00Z", "temp_k": 274.0}]   # 33.5 °F
    assert ledger.phys_lines(night, mild, "readings")[0]["y"] is None      # can't rule out
    assert ledger.phys_lines(night, mild, "logger")[0]["y"] == 0.0
    with pytest.raises(ledger.Invalid):
        ledger.phys_lines(night, mild, "guess")


def test_e_call_from_taps_once_with_checkpoints():
    taps = [{"tap_id": "t1", "kind": "grace", "value": True, "tapped_utc": "2027-01-13T05:15:00Z"},   # 00:15 EST
            {"tap_id": "t2", "kind": "grace", "value": True, "tapped_utc": "2027-01-14T12:00:00Z",
             "called_utc": "2027-01-14T06:40:00Z"},                                            # 1:40 am: after S
            {"tap_id": "t3", "kind": "pause_pushes", "value": True, "tapped_utc": "2027-01-13T05:00:00Z"}]
    seen = set()
    lines = ledger.call_lines(taps, seen)
    by = {(l["tap_id"], l["checkpoint"]): l for l in lines}
    assert by[("t1", "s")]["night"] == "2027-01-12" and by[("t1", "s")]["called"] is True
    assert by[("t2", "s")]["night"] == "2027-01-13" and by[("t2", "s")]["called"] is False
    assert by[("t2", "by_2am")]["called"] is True and by[("t2", "s")]["time_source"] == "called_utc"
    assert len(lines) == 4 and ledger.call_lines(taps, seen) == []                  # idempotent


def test_no_grace_tap_is_called_false():
    lines = ledger.call_lines([{"tap_id": "n1", "kind": "grace", "value": False,
                                "tapped_utc": "2027-01-13T12:10:00Z"}], set())
    assert {l["night"] for l in lines} == {"2027-01-12"} and not any(l["called"] for l in lines)


def test_twc_forecast_kept_raw_in_kelvin():
    fc = {"made_utc": "2027-01-12T21:20:00Z", "location": "27708",
          "nights": [{"night": "2027-01-12", "lead": 1, "low_k": 271.48,
                      "hourly": [["2027-01-13T05:00:00Z", 272.04], ["2027-01-13T06:00:00Z", 271.48]]}]}
    (ln,) = ledger.twc_lines(fc)
    assert ln["kind"] == "twc_forecast" and ln["low_k"] == 271.48 and len(ln["hourly"]) == 2
    fc["nights"][0]["low_k"] = 29.0                          # °F slipped through: refused
    with pytest.raises(ledger.Invalid):
        ledger.twc_lines(fc)


def test_cli_taps_from_listing_dir(tmp_path):
    d = tmp_path / "taps"
    d.mkdir()
    (d / "a.json").write_text(json.dumps({"tap_id": "t1", "kind": "grace", "value": True,
                                          "tapped_utc": "2027-01-13T05:15:00Z"}))
    (d / "b.json").write_text(json.dumps({"tap_id": "BAD id", "kind": "grace", "value": True,
                                          "tapped_utc": "2027-01-13T05:15:00Z"}))
    root = tmp_path / "ledger"
    assert ledger.main(["taps", "--run", RUN, "--listing-dir", str(d), "--root", str(root)]) == 0
    assert ledger.main(["taps", "--run", "r20270113T120000Z", "--listing-dir", str(d), "--root", str(root)]) == 0
    calls = [l for l in ledger.read(root) if l["kind"] == "outcome_call"]
    assert len(calls) == 2 and {l["tap_id"] for l in calls} == {"t1"}
    assert ledger.main(["verify", "--root", str(root)]) == 0


def test_bb_ledger_routes_through_the_cli(tmp_path):
    from bb import cli
    assert cli.main(["ledger", "verify", "--root", str(tmp_path)]) == 0


def test_e_call_in_effect_at_s_reason_and_night_list():
    """Review JC-23-2..4: a grace "until 01:00" doesn't cover a 02:30 shift start; a P-Checks
    grace is programmed; a storm called a day ahead lands on every night it names."""
    taps = [{"tap_id": "ev", "kind": "grace", "value": True, "tapped_utc": "2027-01-16T01:00:00Z",
             "called_utc": "2027-01-16T01:00:00Z", "until_utc": "2027-01-16T06:00:00Z", "reason": "event"},  # Fri: S 02:30
            {"tap_id": "st", "kind": "grace", "value": True, "tapped_utc": "2027-01-20T16:00:00Z",
             "called_utc": "2027-01-20T16:00:00Z", "nights": ["2027-01-21", "2027-01-22"], "reason": "storm"}]
    lines = ledger.call_lines(taps, set())
    ev = {l["checkpoint"]: l for l in lines if l["tap_id"] == "ev"}
    assert ev["s"]["night"] == "2027-01-15" and ev["s"]["called"] is False and ev["s"]["weather"] is False
    st = [l for l in lines if l["tap_id"] == "st"]
    assert {l["night"] for l in st} == {"2027-01-21", "2027-01-22"} and all(l["called"] and l["weather"] for l in st)
    assert all(l["night_source"] == "tap" for l in st)


def test_tap_contract_optional_fields():
    from bb import cards
    ok = {"tap_id": "a1", "kind": "grace", "value": True, "tapped_utc": "2027-01-13T05:00:00Z",
          "nights": ["2027-01-12"], "reason": "cold", "until_utc": "2027-01-13T12:00:00Z"}
    assert cards.validate_tap(ok) == ok
    for bad in ({**ok, "reason": "vibes"}, {**ok, "nights": ["12 Jan"]}, {**ok, "kind": "test"},
                {**ok, "extra": 1}):
        with pytest.raises(cards.Invalid):
            cards.validate_tap(bad)
    valid, _ = cards.sort_taps([ok])
    assert valid[0]["reason"] == "cold" and valid[0]["nights"] == ["2027-01-12"]
