""""""

import base64
import gzip
import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from bb import briefing, case as bbcase, column, config, deadline, desknext, designer, pagekit
from bb.tests.test_desknext import CASE, NOW, RUN, _to_write, good, nxt, stage  # noqa: F401  (stage is the fixture)

REAL_ROW = desknext.design_row
PAGE = "<!doctype html><html><head></head><body>Rain — then clearing</body></html>"


@pytest.fixture
def on(stage, monkeypatch):  # noqa: F811
    """A full briefing written and about to go to the app, with the designer staffed and its kit made."""
    monkeypatch.setattr(desknext, "design_row", lambda st: {"model": "opus"})
    monkeypatch.setattr(designer, "gather_ahead", lambda *a: None)

    def prepare(case, run):
        pagekit.folder(case, run).mkdir(parents=True, exist_ok=True)
        p = bbcase.run_dir(case, run) / "briefs" / "briefing-designer.md"
        p.parent.mkdir(exist_ok=True)
        p.write_text("brief")
        return p
    monkeypatch.setattr(designer, "prepare", prepare)
    draft = _to_write(stage)
    draft.write_text(good(draft))
    assert nxt()["do"] == "review" and nxt()["do"] == "write_cards"
    return stage


def made(text=PAGE):
    f = pagekit.folder(CASE, RUN)
    (f / "page.html").write_text(text)
    (f / "index.html").write_text("the designer's own source")


def card(root):
    b = json.loads((root / "out" / "briefing_batch.json").read_text())
    return next(w["data"] for w in b["writes"] if w["data"]["card_id"] == f"briefings/{CASE}/latest")


def test_the_page_follows_the_written_briefing_into_the_app(on):
    assert "design" not in card(on)["payload"]
    ins = nxt(cards="written")
    assert ins["do"] == "spawn" and ins["seats"] == [{"seat": "briefing-designer", "brief": f"cases/{CASE}/runs/{RUN}/briefs/briefing-designer.md", "model": "opus"}]
    assert bbcase.read_phase(CASE)["phase"] == "edited" and 0 < deadline.stage_left() <= 600
    made()
    ins = nxt(agents={"briefing-designer": "d1"})
    assert ins["do"] == "write_scenes"
    docs = json.loads((on / "out" / "scenes.json").read_text())
    assert docs == ins["docs"] and all(d["file_path"].startswith("out/pageparts/") for d in docs)
    assert designer.index_of(CASE, RUN) is None, "the card may name the page only once its parts are in the app"
    ins = nxt(cards="written")
    assert ins["do"] == "write_cards" and "--only briefings" in ins["say"]
    ix = card(on)["payload"]["design"]
    texts = [json.loads((on / d["file_path"]).read_text())["text"] for d in docs]
    assert gzip.decompress(base64.b64decode(column.join(texts, ix))).decode() == PAGE
    assert [p["id"] for p in ix["parts"]] == [d["doc_id"] for d in docs] and ix["sha256"] == hashlib.sha256("".join(texts).encode()).hexdigest()
    assert nxt(cards="written")["do"] == "push"
    assert bbcase.read_phase(CASE)["phase"] == "published" and deadline.stage_left() is None
    assert (bbcase.run_dir(CASE, RUN) / "page" / "index.html").is_file()


@pytest.mark.parametrize("how", ["no page", "refused", "crash", "card refused"])
def test_without_a_page_the_written_briefing_goes_out_as_ever(on, monkeypatch, how):
    if how == "crash":
        monkeypatch.setattr(designer, "prepare", lambda *a: 1 / 0)
        ins = nxt(cards="written")
    else:
        assert nxt(cards="written")["do"] == "spawn"
        if how != "no page":
            made()
        ins = nxt()
        if how == "card refused":
            ins = nxt(cards="written")
        if how != "no page":
            again = nxt(cards="failed")
            assert "once more" in again["say"]
            ins = nxt(cards="failed")
    assert ins["do"] == "push" and "Raleigh-Durham" in ins["message"]
    fin = nxt(pushed="sent")
    assert fin["do"] == "done" and " ok " in fin["closing"] and "card: written" in fin["closing"] and "carried on" not in fin["closing"]
    st = desknext.load(CASE, RUN)
    assert any(n.startswith("no designed page") for n in st["notes"]) and st["status"] == "ok"


def _release(on, minutes):
    p = on / "cases" / CASE / "question.json"
    q = json.loads(p.read_text())
    q["release_utc"] = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    p.write_text(json.dumps(q))


def test_a_morning_that_is_late_goes_out_first_and_its_page_follows(on):
    _release(on, -3)
    assert nxt(cards="written")["do"] == "push"
    ins = nxt(pushed="sent")
    assert ins["do"] == "spawn" and bbcase.read_phase(CASE)["phase"] == "published"
    made()
    assert nxt()["do"] == "write_scenes" and nxt(cards="written")["do"] == "write_cards"
    fin = nxt(cards="written")
    assert fin["do"] == "done" and "push: sent" in fin["closing"]


def test_the_time_left_before_seven():
    now = datetime(2026, 12, 25, 11, 40, tzinfo=timezone.utc)
    assert designer.until("2026-12-25T12:00:00Z", now) == now + timedelta(minutes=10)
    assert designer.until("2026-12-25T11:50:00Z", now) == now + timedelta(minutes=8)
    assert designer.until("2026-12-25T11:46:00Z", now) is None
    assert designer.until(None, now) == now + timedelta(minutes=10)


def test_who_gets_a_page(stage):  # noqa: F811
    on_disk = stage / "cases" / CASE / "question.json"
    d = json.loads(on_disk.read_text())
    for tier, book, want in (("full", "general", True), ("standard", "general", False), ("full", "kville", False)):
        on_disk.write_text(json.dumps({**d, "tier": tier, "playbook": book}))
        got = designer.row(CASE)
        assert bool(got) is want and (not want or got["model"] == "opus")
    assert REAL_ROW({"case": CASE, "smoke": True, "notes": []}) is None


def test_old_pages_leave_the_app_after_their_time(tmp_path):
    for day in ("20260801", "20260822", "20261201"):
        p = tmp_path / "cases" / "c" / "runs" / f"d{day}T120000Z" / "design.json"
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps({"parts": [{"id": f"page-{day}"}]}))
    assert designer.old_parts(datetime(2026, 12, 24, tzinfo=timezone.utc), tmp_path) == ["page-20260822"]


def test_a_page_for_a_briefing_that_went_out_without_one(on, monkeypatch):
    monkeypatch.setattr(desknext, "design_row", lambda st: None)
    nxt(cards="written")
    assert nxt(pushed="sent")["do"] == "done"
    first = bbcase.read_phase(CASE)
    monkeypatch.setattr(desknext, "design_row", lambda st: {"model": "opus"})
    monkeypatch.setattr(designer, "row", lambda c: {"model": "opus"})
    got = designer.again()
    assert (got["case"], got["run"]) == (CASE, RUN)
    assert nxt()["do"] == "spawn"
    made()
    assert nxt()["do"] == "write_scenes" and nxt(cards="written")["do"] == "write_cards"
    c = card(on)
    assert c["payload"]["design"] and c["issued_utc"] == first["history"][-1]["at_utc"], "it keeps the time it was given to him"
    fin = nxt(cards="written")
    assert fin["do"] == "done" and "page: in the app" in fin["closing"] and bbcase.read_phase(CASE) == first
    assert not bbcase.holds_lock(CASE, RUN) and designer.again()["case"] is None
