"""Reads the forecasters' answers. Nothing here knows what happened.
A forecaster hands back only the numbers it would change, each with its reason. Every other question keeps the trained code's number."""
from lib import CFG, DATA, read

BECAUSE = {"numbers": ("setup", "trend"), "text": ("setup", "trend", "words")}
_KEYS: dict = {}


def key(pid: str) -> dict:
    if pid not in _KEYS:
        _KEYS[pid] = read(DATA / "keys" / f"{pid}.json")
    return _KEYS[pid]


def path(pid: str, arm: str):
    return DATA / "answers" / pid / f"{arm}.json"


def number(form, v):
    """A chance, or three whole degrees in order; None when it makes no sense."""
    try:
        if form == "points":
            v = [float(round(float(x))) for x in v]
            return v if len(v) == 3 and sorted(v) == v and -80 < v[0] <= v[2] < 140 else None
        return v if 0 <= (v := float(v)) <= 1 else None
    except (TypeError, ValueError):
        return None


def moves(pid: str, arm: str, d) -> dict | None:
    """{question: (new number, reason's kind or None when no allowed reason was given)}; None when the answer can't be read."""
    if not isinstance(d, dict) or not isinstance(d.get("moves"), dict):
        return None
    form, out = {q["id"]: q["form"] for q in key(pid)["questions"]}, {}
    for k, m in d["moves"].items():
        v = number(form[k], m.get("to")) if k in form and isinstance(m, dict) else None
        if v is None:
            return None
        out[k] = (v, m.get("because") if m.get("because") in BECAUSE[CFG["arms"][arm]["page"]] and str(m.get("why") or "").strip() else None)
    return out


def answer(pid: str, arm: str) -> dict | None:
    """An arm's number for every question, the code's own where it made no case; None when missing, failed, or marked as remembered."""
    f = path(pid, arm)
    d = read(f) if f.exists() else {}
    if d.get("failed") or d.get("remembered") or (M := moves(pid, arm, d)) is None:
        return None
    return {k: M[k][0] if k in M and M[k][1] else [float(x) for x in v] if isinstance(v, list) else float(v) for k, v in key(pid)["default"].items()}


def arms(page: dict, stage: int) -> list[str]:
    """Who answers a page in a stage: everyone, on every page that has the code's numbers."""
    return list(CFG["arms"]) if stage in page["stages"] and key(page["id"]).get("default") else []
