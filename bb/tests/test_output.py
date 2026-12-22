"""bb.output and bb.runmeta: content-hash refs, case paths, compact stdout."""

import json
from datetime import datetime, timezone

import pytest

from bb import output, runmeta

T = datetime(2026, 11, 29, 21, 0, 5, tzinfo=timezone.utc)
RUN = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def meta():
    return runmeta.current("r20261129T210000Z", now=T, desk_version="abc1234")


def rec(**over):
    kw = dict(command="bb nbm", source="NBM qmd (noaa-nbm-grib2-pds)", retrieved_utc=T,
              data={"rows": [{"fhour": 1, "p50_k": 271.15}]}, run=meta(), model_run_utc=RUN,
              native_step_h=1.0)
    kw.update(over)
    return output.Record(**kw)


def test_run_ids():
    assert runmeta.new_run_id("r", T) == "r20261129T210005Z"
    assert runmeta.valid_run_id(runmeta.new_run_id("i", T, suffix=True))
    assert not runmeta.valid_run_id("../x")
    with pytest.raises(ValueError):
        runmeta.new_run_id("x", T)
    with pytest.raises(ValueError):
        runmeta.current("bad id", now=T)


def test_run_id_from_environment(monkeypatch):
    monkeypatch.setenv("BLUEBIRD_RUN_ID", "r20261129T171227Z")
    assert runmeta.current(now=T, desk_version="v").run_id == "r20261129T171227Z"


def test_save_writes_under_content_hash(tmp_path):
    ref, path = output.save(rec(), "kville-20261129", tmp_path)
    assert path == tmp_path / "kville-20261129" / "data" / f"{ref}.json"
    body = json.loads(path.read_text())
    assert body["ref"] == ref and body["units"] == "SI"
    assert body["model_run_utc"] == "2026-11-29T12:00:00Z"
    assert body["retrieved_utc"] == "2026-11-29T21:00:05Z"
    assert body["run"]["run_id"] == "r20261129T210000Z"
    assert output.load("kville-20261129", ref, tmp_path) == body
    assert not list(path.parent.glob(".*.tmp"))


def test_same_content_same_ref_and_different_content_new_ref(tmp_path):
    a, _ = output.save(rec(), "c1", tmp_path)
    b, _ = output.save(rec(), "c1", tmp_path)
    c, _ = output.save(rec(data={"rows": []}), "c1", tmp_path)
    assert a == b != c


def test_tampered_file_fails_load(tmp_path):
    ref, path = output.save(rec(), "c1", tmp_path)
    body = json.loads(path.read_text())
    body["data"]["rows"][0]["p50_k"] = 260.0
    path.write_text(json.dumps(body))
    with pytest.raises(output.OutputError, match="does not match"):
        output.load("c1", ref, tmp_path)


@pytest.mark.parametrize("bad", ["../etc", "/abs", "Case", "", "a/b", "x" * 65])
def test_case_id_cannot_escape_cases(bad, tmp_path):
    with pytest.raises(output.OutputError):
        output.case_dir(bad, tmp_path)


def test_bad_ref_rejected(tmp_path):
    with pytest.raises(output.OutputError):
        output.load("c1", "../../x", tmp_path)


def test_nan_is_refused(tmp_path):
    with pytest.raises(ValueError):
        output.save(rec(data={"x": float("nan")}), "c1", tmp_path)


def test_compact_short_output_is_stamped():
    lines = output.table(["fhour", "p50"], [[1, "28°F"], [2, "27°F"]])
    text = output.compact(rec(), "0123456789ab", lines)
    first = text.splitlines()[0]
    assert "NBM qmd" in first and "run 2026-11-29T12:00:00Z" in first
    assert "got 2026-11-29T21:00:05Z" in first and "ref 0123456789ab" in first
    assert text.endswith("\n") and "more lines" not in text


def test_compact_caps_lines_and_keeps_gaps():
    lines = [f"row {i}" for i in range(200)]
    text = output.compact(rec(gaps=["open-meteo: 429 twice"]), "0123456789ab", lines)
    out = text.splitlines()
    assert len(out) <= output.MAX_LINES
    assert out[-1] == "gaps: open-meteo: 429 twice"
    assert "more lines: Read cases/<case>/data/0123456789ab.json" in out[-2]


def test_compact_caps_bytes():
    lines = ["x" * 400 for _ in range(30)]
    text = output.compact(rec(), "0123456789ab", lines)
    assert len(text.encode()) <= output.MAX_BYTES
    assert "more lines" in text


def test_emit_returns_ref_and_text(tmp_path):
    ref, text = output.emit(rec(), "c1", ["a"], tmp_path)
    assert f"ref {ref}" in text and (tmp_path / "c1" / "data" / f"{ref}.json").exists()
