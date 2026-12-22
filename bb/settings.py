"""    settings/<YYYY-MM>/<run>.jsonl {schema setting.v1, id, at_utc, op: set|propose|confirm|undo, key, value, ...}

Settings today: `push.<kind>` = on | shadow for every push kind in config/alerts.yaml push_table ("shadow" records
the push but doesn't send it), and `push.daily_limit` = how many pushes a day at most. bb.pushtable reads the overlay, so every push path obeys it.

    python -m bb.settings list                       every setting, its config value and any override
    python -m bb.settings set --run RUN --key KEY --value VALUE --source TEXT
    python -m bb.settings confirm --run RUN --change ID
    python -m bb.settings undo --run RUN --change ID

Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from bb import config, memory

ROOT = Path(__file__).resolve().parents[1]
PUSH_VALUES = ("on", "shadow")
DAILY_LIMIT = "push.daily_limit"
WORDS = {"on": "on", "shadow": "off (recorded, not sent)"}


def _push_rows() -> dict:
    return config.load("alerts")["push_table"]


def registry() -> dict[str, dict]:
    """{key"""
    out = {}
    for kind, row in _push_rows().items():
        kville = (row.get("family") == "kville" or bool(row.get("season_only")) or "kville" in kind
                  or "ladder" in kind)
        out[f"push.{kind}"] = {"values": PUSH_VALUES, "kville": kville,
                               "label": f"{kind.replace('_', ' ')} pushes"}
    out[DAILY_LIMIT] = {"values": tuple(str(n) for n in config.load("alerts")["daily_limit"]["options"]), "kville": False,
                        "label": "pushes a day, at most"}
    return out


def _dir(root: Path | None) -> Path:
    return (root or ROOT) / "settings"


def _changes(root: Path | None) -> list[dict]:
    out = []
    base = _dir(root)
    if not base.is_dir():
        return out
    for path in sorted(base.glob("*/*.jsonl")):
        for line in path.read_text().splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("id") and d.get("op"):
                out.append(d)
    return sorted(out, key=lambda c: (c.get("at_utc", ""), c["id"]))


def _write(run: str, op: str, body: dict, at: str | None, root: Path | None) -> dict:
    at = at or memory.now_utc()
    memory._check(run, at)
    rec = {"schema": "setting.v1", "id": "s-" + hashlib.sha256(json.dumps([op, at, body], sort_keys=True).encode())
           .hexdigest()[:16], "at_utc": at, "op": op, "run": run, **body}
    path = _dir(root) / at[:7] / f"{run}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n")
    return rec


def effective(root: Path | None = None) -> dict[str, dict]:
    """{key: {value, change_id, since, source}} for every override in force."""
    ch = _changes(root)
    undone = {c.get("undoes") for c in ch if c["op"] == "undo"}
    confirmed = {c.get("confirms") for c in ch if c["op"] == "confirm" and c["id"] not in undone}
    out: dict[str, dict] = {}
    for c in ch:
        if c["id"] in undone or c["op"] not in ("set", "propose"):
            continue
        if c["op"] == "propose" and c["id"] not in confirmed:
            continue
        out[c["key"]] = {"value": c["value"], "change_id": c["id"], "since": c["at_utc"], "source": c.get("source")}
    return out


def pending(root: Path | None = None) -> list[dict]:
    """"""
    ch = _changes(root)
    done = {c.get("undoes") for c in ch if c["op"] == "undo"} | {c.get("confirms") for c in ch if c["op"] == "confirm"}
    return [c for c in ch if c["op"] == "propose" and c["id"] not in done]


def get(key: str, root: Path | None = None) -> str | None:
    hit = effective(root).get(key)
    return hit["value"] if hit else None


def set_pref(run: str, key: str, value: str, source: str, at: str | None = None, root: Path | None = None) -> dict:
    reg = registry()
    if key not in reg:
        raise ValueError(f"unknown setting {key!r}; see bb.settings list")
    if value not in reg[key]["values"]:
        raise ValueError(f"{key} takes {', '.join(reg[key]['values'])}")
    if not (source or "").strip():
        raise ValueError("a setting change needs a source")
    op = "propose" if reg[key]["kville"] else "set"
    rec = _write(run, op, {"key": key, "value": value, "source": source.strip()[:200]}, at, root)
    words = f"{reg[key]['label']}: {WORDS.get(value, value)}"
    memory.add_event(run, "setting", ("Proposed (waits for his yes) " if op == "propose" else "Set ") + words,
                     at=rec["at_utc"], refs={"change": rec["id"]}, source=f"setting|{rec['id']}", root=root)
    return {"change_id": rec["id"], "key": key, "value": value, "needs_yes": op == "propose", "words": words}


def confirm(run: str, change_id: str, at: str | None = None, root: Path | None = None) -> dict:
    if change_id not in {c["id"] for c in pending(root)}:
        raise ValueError(f"no K-ville change {change_id!r} waiting for a yes")
    rec = _write(run, "confirm", {"confirms": change_id, "source": "Owner said yes"}, at, root)
    return {"change_id": rec["id"], "confirmed": change_id}


def confirmed(change_id: str, root: Path | None = None) -> bool:
    """"""
    ch = _changes(root)
    return any(c["op"] == "confirm" and c.get("confirms") == change_id for c in ch) and \
        not any(c["op"] == "undo" and c.get("undoes") == change_id for c in ch)


def undo(run: str, change_id: str, at: str | None = None, root: Path | None = None) -> dict:
    if change_id not in {c["id"] for c in _changes(root) if c["op"] in ("set", "propose")}:
        raise ValueError(f"no setting change {change_id!r}")
    rec = _write(run, "undo", {"undoes": change_id, "source": "Owner tapped Undo"}, at, root)
    return {"change_id": rec["id"], "undoes": change_id}


def items(root: Path | None = None) -> list[dict]:
    """The overrides in force, as "What Bluebird knows" items (prefs group)."""
    reg = registry()
    out = []
    for key, e in sorted(effective(root).items()):
        label = reg.get(key, {}).get("label", key)
        out.append({"kind": "setting", "text": f"{label[0].upper()}{label[1:]}: {WORDS.get(e['value'], e['value'])}.",
                    "source": e["source"], "since": e["since"], "change_id": e["change_id"], "fact_id": key})
    for p in pending(root):
        label = reg.get(p["key"], {}).get("label", p["key"])
        out.append({"kind": "setting_pending", "text": f"Waiting for your yes: {label} {WORDS.get(p['value'], p['value'])}.",
                    "source": p.get("source"), "since": p["at_utc"], "change_id": p["id"], "fact_id": p["key"]})
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.settings")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    s = sub.add_parser("set")
    s.add_argument("--run", required=True)
    s.add_argument("--key", required=True)
    s.add_argument("--value", required=True)
    s.add_argument("--source", required=True)
    for name in ("confirm", "undo"):
        c = sub.add_parser(name)
        c.add_argument("--run", required=True)
        c.add_argument("--change", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "list":
            eff = effective()
            from bb import pushtable
            acfg = config.load("alerts")
            rows = acfg["push_table"]
            out = [{"key": k, "values": list(v["values"]), "kville": v["kville"],
                    "config": str(acfg["daily_limit"]["n"]) if k == DAILY_LIMIT else
                    str(pushtable.resolve(rows[k.split(".", 1)[1]].get("mode", "on"))),
                    "override": eff.get(k, {}).get("value")}
                   for k, v in registry().items()]
            print(json.dumps(out, indent=1))
        elif a.cmd == "set":
            print(json.dumps(set_pref(a.run, a.key, a.value, a.source)))
        elif a.cmd == "confirm":
            print(json.dumps(confirm(a.run, a.change)))
        else:
            print(json.dumps(undo(a.run, a.change)))
    except (ValueError, KeyError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
