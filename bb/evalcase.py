"""Frozen eval cases for the seat evals (level 3.4 segment 10; Product Document section 24
"Seat evals on 5 frozen cases"; Stage 3 plan, level 3.4).

A frozen case is a real live case captured once, so every later eval sees the same data:

- `question.json`, the run's `baseline.json` and `baseline_inputs.json`;
- every command the built seats are told to run today (the "Commands you can run today" block
  of each `.claude/agents/<seat>.md`), filled in for the case's place and run once, live, with
  its printed table, exit code and the data files it saved, in `replay.json`;
- `frozen.json`: the case name, the pinned clock (`asked_utc`, when the case was asked) and when
  the capture ran.

The eval runner (segment 11) copies a frozen case into `cases/` and bb answers the seats from
`replay.json`, so the seats work with the web denied and the clock pinned. A command the
capture did not run is answered as a data gap, never fetched live.

    python -m bb.evalcase freeze <case> --run RUN --name NAME   # capture into evals/frozen/NAME
    python -m bb.evalcase list                                    # the frozen cases and their seats
    python -m bb.evalcase recapture NAME --command 'point --place krdu'   # failed model output only
    python -m bb.evalcase add-sounding NAME --station kbos               # soundings as of the case's clock

Exit 0 captured (a command that failed live is captured as failed, like any gap), 2 refused.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import shlex
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config  # noqa: E402

SCHEMA = "frozen.v1"


def frozen_root(root: Path | None = None) -> Path:
    return (root or config.ROOT) / "evals" / "frozen"


def built_seats(root: Path | None = None) -> list[str]:
    """Seats in the staffing table that have an agent file (the four built in level 3.4)."""
    root = root or config.ROOT
    seats = config.load("staffing")["seats"]
    return [s for s in seats if (root / ".claude" / "agents" / f"{s}.md").is_file()]


def seat_commands(seat: str, root: Path | None = None) -> list[str]:
    """The `bb ...` commands listed under "Commands you can run today" in the seat's file."""
    text = ((root or config.ROOT) / ".claude" / "agents" / f"{seat}.md").read_text()
    if "**Commands you can run today**" not in text:
        return []
    block = text.split("**Commands you can run today**", 1)[1].split("\n- **", 1)[0]
    return re.findall(r"`(bb [^`]+)`", block)


def place_key(q: dict) -> str:
    """The config/places.yaml key of the case's (first) event place, matched by coordinates."""
    p = q["events"][0]["place"]
    for key, row in config.load("places")["places"].items():
        if abs(row["lat"] - p["lat"]) < 1e-3 and abs(row["lon"] - p["lon"]) < 1e-3:
            return key
    raise ValueError(f"no place in config/places.yaml at {p['lat']}, {p['lon']}")


def fill(cmd: str, case: str, key: str, event: str) -> str:
    for k, v in {"<case>": case, "<id>": event, "<key>": key, "<station key>": key,
                 "<point key>": key}.items():
        cmd = cmd.replace(k, v)
    return cmd


def norm(argv: list[str]) -> str:
    """Replay key: the bb arguments without `--case X` (the eval copy has another case id)."""
    out, skip = [], False
    for a in argv:
        if skip:
            skip = False
            continue
        if a == "--case":
            skip = True
            continue
        if a.startswith("--case="):
            continue
        out.append(a)
    return " ".join(out)


def run_live(argv: list[str]) -> tuple[int, str]:
    """Run one bb command in-process; returns (exit code, printed text with stderr after)."""
    from bb import cli

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(argv)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 2
        except Exception as exc:  # a crash is captured as a failed command, like any gap
            print(f"bb: {type(exc).__name__}: {exc}", file=sys.stderr)
            code = 2
    text = out.getvalue() + (("\n" + err.getvalue()) if err.getvalue().strip() else "")
    return int(code or 0), text


def freeze(case: str, run: str, name: str, root: Path | None = None, runner=run_live,
           now: datetime | None = None) -> dict:
    root = root or config.ROOT
    if (root / "evals" / "active.json").exists():
        raise ValueError("an eval is active (evals/active.json): capture would replay, not fetch")
    src = root / "cases" / case
    q = json.loads((src / "question.json").read_text())
    rdir = src / "runs" / run
    if not (rdir / "baseline.json").is_file():
        raise ValueError(f"{case} run {run} has no baseline.json; run bb baseline first")
    key = place_key(q)
    event = q["events"][0]["id"]
    seats = built_seats(root)
    dest = frozen_root(root) / name
    if dest.exists():
        raise ValueError(f"evals/frozen/{name} already exists; frozen cases are never overwritten")
    # Capture into a scratch copy so the real case's data folder is untouched; bb commands
    # write their outputs to cases/<scratch>/data, which becomes the frozen data folder.
    scratch_id = f"frz-{name}"[:64]
    scratch = root / "cases" / scratch_id
    if scratch.exists():
        shutil.rmtree(scratch)
    (scratch / "runs" / run).mkdir(parents=True)
    sq = dict(q, case=scratch_id)
    (scratch / "question.json").write_text(json.dumps(sq, indent=1, sort_keys=True) + "\n")
    for f in ("baseline.json", "baseline_inputs.json"):
        if (rdir / f).is_file():
            shutil.copy2(rdir / f, scratch / "runs" / run / f)
    if (src / "data").is_dir():
        shutil.copytree(src / "data", scratch / "data")
    data = scratch / "data"
    data.mkdir(exist_ok=True)
    replay: dict[str, dict] = {}
    asked_by: dict[str, list[str]] = {}
    for seat in seats:
        for raw in seat_commands(seat, root):
            argv = shlex.split(fill(raw, scratch_id, key, event))[1:]
            k = norm(argv)
            asked_by.setdefault(k, []).append(seat)
            if k in replay:
                continue
            before = {p.name for p in data.glob("*.json")} if data.is_dir() else set()
            code, text = runner(argv)
            after = {p.name for p in data.glob("*.json")} if data.is_dir() else set()
            replay[k] = {"argv": argv, "exit": code, "stdout": text, "data": sorted(after - before)}
    t = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    (dest / "runs").mkdir(parents=True)
    shutil.copy2(src / "question.json", dest / "question.json")
    for f in ("baseline.json", "baseline_inputs.json"):
        if (rdir / f).is_file():
            shutil.copy2(rdir / f, dest / "runs" / f)
    shutil.copytree(data, dest / "data")
    shutil.rmtree(scratch)
    for k, row in replay.items():
        row["seats"] = sorted(set(asked_by[k]))
    meta = {"schema": SCHEMA, "name": name, "source_case": case, "source_run": run,
            "asked_utc": q["asked_utc"], "captured_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "place": key, "playbook": q.get("playbook"), "tier": q.get("tier"),
            "seats": seats, "commands": len(replay),
            "failed": sorted(k for k, r in replay.items() if r["exit"] not in (0, 1))}
    (dest / "replay.json").write_text(json.dumps(replay, indent=1, sort_keys=True) + "\n")
    (dest / "frozen.json").write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n")
    return meta


def recapture(name: str, key: str, root: Path | None = None, runner=run_live,
              now: datetime | None = None) -> dict:
    """Re-run one captured command that failed live because of a bb bug since fixed. Allowed
    only for a failed entry and only for model output (never observations: that could show
    the outcome); the entry records when and why it was re-run."""
    root = root or config.ROOT
    dest = frozen_root(root) / name
    replay = json.loads((dest / "replay.json").read_text())
    row = replay.get(key)
    if row is None or row["exit"] in (0, 1):
        raise ValueError(f"{key!r} is not a failed entry of {name}")
    if row["argv"][0] not in RECAPTURE_OK:
        raise ValueError(f"bb {row['argv'][0]} may not be re-captured (only {sorted(RECAPTURE_OK)})")
    meta = json.loads((dest / "frozen.json").read_text())
    scratch_id = f"frz-{name}"[:64]
    data = root / "cases" / scratch_id / "data"
    data.mkdir(parents=True, exist_ok=True)
    argv = [a if a != meta["source_case"] else scratch_id for a in row["argv"]]
    code, text = runner(argv)
    new = sorted(p.name for p in data.glob("*.json"))
    for f in new:
        shutil.copy2(data / f, dest / "data" / f)
    shutil.rmtree(root / "cases" / scratch_id)
    t = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    row.update(exit=code, stdout=text, data=new,
               recaptured={"at_utc": t, "was": {"exit": row["exit"], "stdout": row["stdout"][-300:]}})
    meta["failed"] = sorted(k for k, r in replay.items() if r["exit"] not in (0, 1))
    (dest / "replay.json").write_text(json.dumps(replay, indent=1, sort_keys=True) + "\n")
    (dest / "frozen.json").write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n")
    return row


# Commands whose output is model guidance only, so a late re-run cannot show the outcome.
RECAPTURE_OK = ("point",)


def add_sounding(name: str, station: str, root: Path | None = None, getter=None,
                 now: datetime | None = None, redo: bool = False) -> dict:
    """Level 4.4b: add `sounding --point <station>` to a frozen case, computed as of the case's own
    clock (asked_utc): the newest BUFKIT cycles that existed then, read from IEM's archive. Model
    guidance issued before the question, so it can't show the outcome. Used for the Boston, Cape and
    NJ cases, frozen when soundings existed only at KRDU. Never replaces a captured entry."""
    from bb import grib, sounding
    root = root or config.ROOT
    dest = frozen_root(root) / name
    replay = json.loads((dest / "replay.json").read_text())
    meta = json.loads((dest / "frozen.json").read_text())
    key = f"sounding --point {station}"
    if key in replay and not (redo and "added" in replay[key]):
        raise ValueError(f"{key!r} is already captured in {name}" + ("" if "added" not in replay[key] else
                                                                       " (use --redo to add it again)"))
    if station not in sounding.stations():
        raise ValueError(f"{station} is not a BUFKIT station")
    asked = datetime.fromisoformat(meta["asked_utc"].replace("Z", "+00:00"))
    scratch_id = f"frz-{name}"[:64]
    data = root / "cases" / scratch_id / "data"
    data.mkdir(parents=True, exist_ok=True)
    cfg = sounding._cfg()
    code, text = sounding.run(list(cfg["models"]), float(cfg["hours"]), int(cfg["every_h"]), scratch_id,
                              now=asked, getter=getter or grib.http_get, station=station)
    new = sorted(p.name for p in data.glob("*.json"))
    if "429" in text or "throttled" in text:
        shutil.rmtree(root / "cases" / scratch_id)
        raise ValueError("IEM throttled the fetch; nothing was added. Try again in a few minutes")
    for f in new:
        shutil.copy2(data / f, dest / "data" / f)
    shutil.rmtree(root / "cases" / scratch_id)
    for f in (replay.get(key) or {}).get("data", []):          # a redo replaces the earlier files
        if f not in new:
            (dest / "data" / f).unlink(missing_ok=True)
    t = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    row = {"argv": ["sounding", "--point", station], "exit": code, "stdout": text, "data": new,
           "seats": ["local-analyst", "mesoscale-analyst", "red-team", "wildcard"],
           "added": {"at_utc": t, "as_of_utc": meta["asked_utc"], "why": "level 4.4b: soundings beyond KRDU"}}
    replay[key] = row
    meta["commands"] = len(replay)
    meta["failed"] = sorted(k for k, r in replay.items() if r["exit"] not in (0, 1))
    (dest / "replay.json").write_text(json.dumps(replay, indent=1, sort_keys=True) + "\n")
    (dest / "frozen.json").write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n")
    return {"name": name, "key": key, "exit": code, "data": new}


ALIASES = {"--point": "--place"}   # bb initcheck and bb sounding take either spelling


def canon(argv: list[str]) -> str:
    """Order-free replay key: the subcommand, positionals in order, then `--flag value` groups
    sorted, without `--case` and with flag aliases merged. `--hours=12` equals `--hours 12`."""
    toks = [t for a in argv for t in (a.split("=", 1) if a.startswith("--") and "=" in a else [a])]
    pos, groups, i = [], [], 0
    while i < len(toks):
        t = toks[i]
        if t.startswith("--"):
            val = toks[i + 1] if i + 1 < len(toks) and not toks[i + 1].startswith("--") else None
            if t != "--case":
                groups.append(ALIASES.get(t, t) + ("" if val is None else " " + val))
            i += 2 if val is not None else 1
            continue
        pos.append(t)
        i += 1
    return " ".join(pos + sorted(groups))


def lookup(frozen_dir: Path, argv: list[str]) -> dict | None:
    """The captured answer for a command (flag order and aliases ignored), or None."""
    replay = json.loads((frozen_dir / "replay.json").read_text())
    want = canon(argv)
    for row in replay.values():
        if canon(row["argv"]) == want:
            return row
    return None


def seat_subcommands(root: Path | None = None) -> set[str]:
    rows = json.loads(((root or config.ROOT) / "ops" / "policy" / "seats.json").read_text())["seats"]
    return {sub for row in rows.values() for sub in row.get("bb", [])}


def replay_for(argv: list[str], root: Path | None = None) -> tuple[int, str] | None:
    """Replay mode. While `evals/active.json` names a frozen case, every seat-callable bb
    command is answered from that case's capture and never reaches the network; a command the
    capture lacks is a data gap. Returns None when no eval is active (bb runs live)."""
    root = root or config.ROOT
    marker = root / "evals" / "active.json"
    if not argv or not marker.is_file():
        return None
    if argv[0] not in seat_subcommands(root):
        return None
    active = json.loads(marker.read_text())
    row = lookup(frozen_root(root) / active["frozen"], argv)
    if row is None:
        return 2, (f"bb {' '.join(argv)}: not available in this case's data (frozen case "
                   f"{active['frozen']}); name it in gaps and carry on")
    return int(row["exit"]), row["stdout"]


def list_frozen(root: Path | None = None) -> list[dict]:
    d = frozen_root(root)
    return [json.loads(p.read_text()) for p in sorted(d.glob("*/frozen.json"))] if d.is_dir() else []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.evalcase")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("freeze")
    f.add_argument("case")
    f.add_argument("--run", required=True)
    f.add_argument("--name", required=True)
    sub.add_parser("list")
    rc = sub.add_parser("recapture")
    rc.add_argument("name")
    rc.add_argument("--command", required=True, help="the replay key, e.g. 'point --place krdu'")
    ad = sub.add_parser("add-sounding")
    ad.add_argument("name")
    ad.add_argument("--station", required=True)
    ad.add_argument("--redo", action="store_true", help="add again an entry this command added (e.g. after a 429)")
    args = ap.parse_args(argv)
    if args.cmd == "add-sounding":
        try:
            out = add_sounding(args.name, args.station, redo=args.redo)
        except (ValueError, FileNotFoundError) as exc:
            print(f"bb.evalcase: {exc}", file=sys.stderr)
            return 2
        print(json.dumps({"ok": out["exit"] in (0, 1), **out}))
        return 0
    if args.cmd == "recapture":
        try:
            row = recapture(args.name, args.command)
        except (ValueError, FileNotFoundError) as exc:
            print(f"bb.evalcase: {exc}", file=sys.stderr)
            return 2
        print(json.dumps({"ok": row["exit"] in (0, 1), "exit": row["exit"], "data": row["data"]}))
        return 0
    if args.cmd == "list":
        for m in list_frozen():
            print(f"{m['name']}: {m['place']} {m['playbook']} asked {m['asked_utc']}, "
                  f"{m['commands']} commands, {len(m['failed'])} failed live")
        return 0
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", args.name):
        print("bad name", file=sys.stderr)
        return 2
    try:
        meta = freeze(args.case, args.run, args.name)
    except (ValueError, FileNotFoundError) as exc:
        print(f"bb.evalcase: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"ok": True, **{k: meta[k] for k in ("name", "place", "commands", "failed")}}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
