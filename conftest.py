"""The public copy leaves out the owner's records and licensed data. A test that needs one of those files is
skipped, and says which; a test that fails for any other reason still fails."""
import errno
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parent
LEFT_OUT = ("alerts", "answers", "cases", "data", "docs", "evals", "ledger", "memory", "plans", "reports", "requests",
            "watch", "app/next", "app/tests", "app/looks", "app/page-v1.html", "app/page.html", "app/widget/data.json", "ops/runs", "ops/smoke",
            "ops/spikes", "ops/testfire", "ops/triage", "ops/prereg", "ops/runbook.md", "ops/policy/approved.txt",
            "bb/tests/fixtures/officiallog", "bb/tests/fixtures/scout", "bb/tests/fixtures/memo/local-analyst-r2.json", "bb/tests/fixtures/twc", "bb/tests/fixtures/stations", "bb/tests/fixtures/outsidelog",
            "bb/tests/fixtures/kvreplay")
LISTED = {line.split(" #")[0].strip() for line in (ROOT / "tests_left_out.txt").read_text().splitlines()
          if line.strip() and not line.startswith("#")}


def _left_out(exc):
    """The left-out file this error is about, or None."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, OSError) and exc.errno == errno.ENOENT and exc.filename:
            p = pathlib.Path(str(exc.filename))
            p = p if p.is_absolute() else ROOT / p
            if p.is_relative_to(ROOT) and not p.exists():
                rel = p.relative_to(ROOT).as_posix()
                if any(rel == d or rel.startswith(d + "/") for d in LEFT_OUT):
                    return rel
        exc = exc.__cause__ or exc.__context__
    return None


def pytest_ignore_collect(collection_path):
    if collection_path.is_relative_to(ROOT) and collection_path.relative_to(ROOT).as_posix() in LISTED:
        return True
    return None


def pytest_collection_modifyitems(items):
    for it in items:
        if it.nodeid in LISTED or it.nodeid.split("[")[0] in LISTED:
            it.add_marker(pytest.mark.skip(reason="needs files the public copy leaves out"))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    rep = (yield).get_result()
    rel = rep.failed and call.excinfo and _left_out(call.excinfo.value)
    if rel:
        rep.outcome = "skipped"
        rep.longrepr = (str(item.path), item.location[1] or 0, f"Skipped: needs {rel}, which the public copy leaves out")
