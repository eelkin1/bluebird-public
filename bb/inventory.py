"""`python -m bb.inventory`: everything Bluebird keeps alive outside the repository (level Q5): scheduled tasks,
environments, the sites they may reach, tokens by name, and services.

    python -m bb.inventory write                 # docs/inventory.md from ops/inventory.yaml
    python -m bb.inventory check                 # what the file and the code disagree on; exit 1 when they do
    python -m bb.inventory ask                   # what to look up in the account, as JSON
    python -m bb.inventory compare FILE --run RUN    # the account's answers against the file; writes ops/runs/inventory/RUN.json

FILE: {"routines": [{"id", "found": true|false, "enabled", "cron", "model", "connectors": [names]}],
       "environments": [{"name", "hosts": [...], "variables": [names]}]}
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml  # noqa: E402

from bb import cards, config, envcheck  # noqa: E402
from bb.output import atomic_write  # noqa: E402

FILE = "ops/inventory.yaml"
PAGE = "docs/inventory.md"
RECORDS = "ops/runs/inventory/"
RUN_RE = re.compile(r"[A-Za-z][0-9]{8}T[0-9]{6}Z")
ROUTINES = "claude.ai/code/routines"


def load(root: Path | None = None) -> dict | None:
    """The inventory, or None where there is none (the public copy keeps it out)."""
    f = (root or config.ROOT) / FILE
    return yaml.safe_load(f.read_text()) if f.exists() else None


def fault(severity: str, title: str, detail: str, fix: str, runbook: str = "R1") -> dict:
    return {"severity": severity, "title": title, "detail": detail, "fix": fix, "runbook": runbook}


def hosts(env: dict, root: Path | None = None) -> list[str]:
    """Every site an environment may reach: its files' lines, without comments."""
    out: list[str] = []
    for f in env.get("hosts") or []:
        for ln in ((root or config.ROOT) / f).read_text().splitlines():
            h = ln.split("#")[0].strip()
            if h and h not in out:
                out.append(h)
    return out


def _covered(host: str, patterns: list[str]) -> bool:
    return host in patterns or envcheck.host_allowed(host.replace("*.", "x.", 1), patterns)


# ---- the file against the code ---------------------------------------------------------------------

def check(inv: dict, root: Path | None = None, on_main: set[str] | None = None, environ=None) -> list[dict]:
    """on_main: the files on main; None = the files on disk. environ: the session's variables (names only are looked at)."""
    root, environ = root or config.ROOT, os.environ if environ is None else environ
    out = []
    for r in inv["routines"]:
        step = r.get("run_step")
        if r["state"] == "live" and step and not (step in on_main if on_main is not None else (root / step).exists()):
            out.append(fault("failure", f"{r['name']}'s instructions are not on main", f"missing {step}",
                             "Merge the branch that adds the file, or put it back."))
    run = next((e for e in inv["environments"] if e.get("role") == "run"), None)
    allowed = hosts(run, root) if run else []
    if allowed:
        for name, h in config.load("http")["hosts"].items():
            gone = [] if h.get("build_only") else [m for m in h["match"] if not _covered(m, allowed)]
            if gone:
                out.append(fault("failure", f"runs may not reach {', '.join(gone)}",
                                 f"config/http.yaml `{name}` uses it, and {run['name']}'s list doesn't have it",
                                 f"Add the site to {run['hosts'][0]}, then Owner adds it to {run['name']}'s allowed domains.", "R2"))
    here = next((e for e in inv["environments"] if e.get("role") and e["role"] == environ.get("BLUEBIRD_ROLE")), None)
    unset = [v for v in (here or {}).get("variables", []) if not environ.get(v)]
    if unset:
        out.append(fault("failure", f"{here['name']} is missing {', '.join(unset)}", "named in ops/inventory.yaml, not set in this run",
                         "Owner adds it again in the environment's settings; a build thread writes him the steps.", "R9"))
    return out


# ---- the file against the account ------------------------------------------------------------------

def ask(inv: dict) -> dict:
    """What to look up: every routine that has an id, and every environment whose sites are listed."""
    return {"routines": [{"id": r["id"], "name": r["name"]} for r in inv["routines"] if r.get("id")],
            "environments": [{"id": e["id"], "name": e["name"]} for e in inv["environments"] if e.get("hosts")]}


def _names(xs) -> set[str]:
    return {str(x).replace("_", "-") for x in xs or []}


def compare(inv: dict, live: dict, root: Path | None = None) -> dict:
    """{"faults", "dead_still_there", "not_looked_up"}. An answer that wasn't given is never read as "gone"."""
    faults, dead, unasked = [], [], []
    got = {r["id"]: r for r in live.get("routines") or []}
    for r in inv["routines"]:
        if not r.get("id") or r["state"] == "planned":
            continue
        name, g = r["name"], got.get(r["id"])
        if g is None or "found" not in g:
            unasked.append(name)
        elif r["state"] == "dead":
            if g["found"]:
                dead.append(name)
        elif not g["found"]:
            faults.append(fault("failure", f"the scheduled task {name} is gone", r["does"],
                                "A build thread writes Owner the steps to make it again from docs/inventory.md."))
        else:
            if g.get("enabled") is False:
                faults.append(fault("failure", f"the scheduled task {name} is off", r["does"], f"Owner: open {ROUTINES}, open it, switch it on."))
            if "cron" in g and " ".join((g["cron"] or "").split()) != r.get("schedule", ""):
                faults.append(fault("flaw", f"{name} runs at another time than planned", f"account: {g['cron'] or 'no schedule'}; planned: {r['schedule'] or 'no schedule'}",
                                    "Whichever is right, make the other match (ops/inventory.yaml or the task)."))
            if "connectors" in g:
                extra, short = sorted(_names(g["connectors"]) - _names(r.get("connectors"))), sorted(_names(r.get("connectors")) - _names(g["connectors"]))
                if extra:
                    faults.append(fault("flaw", f"{name} can see accounts it doesn't need", ", ".join(extra),
                                        f"Owner: open {ROUTINES}, edit {name}, remove those connectors."))
                if short:
                    faults.append(fault("failure", f"{name} has lost {', '.join(short)}", r["does"], f"Owner: open {ROUTINES}, edit {name}, add it back."))
            if r.get("model") and g.get("model") and g["model"] != r["model"]:
                faults.append(fault("notice", f"{name} uses another model than planned", f"account: {g['model']}; planned: {r['model']}",
                                    "Whichever is right, make the other match."))
    seen = {e["name"]: e for e in live.get("environments") or []}
    for e in inv["environments"]:
        if not e.get("hosts"):
            continue
        g = seen.get(e["name"])
        if g is None or not g.get("hosts") or not g.get("variables"):
            unasked.append(e["name"])
            continue
        want, have = hosts(e, root), g["hosts"]
        short = [h for h in want if not _covered(h, have)]
        extra = [h for h in have if not _covered(h, want)]
        if short:
            faults.append(fault("failure", f"{e['name']} may not reach {len(short)} site(s) it needs", ", ".join(short[:6]),
                                "Owner adds them to the environment's allowed domains; a build thread writes him the steps.", "R2"))
        if extra:
            faults.append(fault("notice", f"{e['name']} may reach {len(extra)} site(s) nobody listed", ", ".join(extra[:6]),
                                f"Add them to {e['hosts'][0]} if they are needed; otherwise Owner removes them.", "R9"))
        gone = [v for v in e["variables"] if v not in g["variables"]]
        if gone:
            faults.append(fault("failure", f"{e['name']} has lost {', '.join(gone)}", "a setting its runs need",
                                "Owner adds it again in the environment's settings; a build thread writes him the steps.", "R9"))
        odd = [v for v in g["variables"] if v not in e["variables"] and v not in (e.get("leftover") or [])]
        if odd:
            faults.append(fault("notice", f"{e['name']} holds settings nobody listed", ", ".join(odd), "Name them in ops/inventory.yaml, or remove them.", "R9"))
    return {"faults": faults, "dead_still_there": dead, "not_looked_up": unasked}


def from_records(inv: dict, refs, ref: str, now: datetime) -> list[dict]:
    """For /doctor: what the newest comparison on `ref` found, or that there is no recent one."""
    names = sorted(p for p in refs.files(ref) if p.startswith(RECORDS) and p.endswith(".json"))
    how = "The daily watcher does it on Mondays (ops/triage/watcher.md); a build thread can do it any day."
    if not names:
        return [fault("notice", "nobody has compared the inventory with the account yet", FILE, how)]
    try:
        rec = json.loads(refs.read(ref, names[-1]) or "")
        done, faults = cards.parse_utc(rec["compared_utc"], "compared_utc"), [fault(**f) for f in rec["faults"]]
    except (ValueError, KeyError, TypeError):
        return [fault("notice", "the last comparison with the account doesn't read", names[-1], how)]
    if now - done > timedelta(days=inv["live_check_days"]):
        faults.append(fault("notice", f"the account was last compared {(now - done).days} days ago", names[-1], how))
    if rec.get("not_looked_up"):
        faults.append(fault("notice", "the last comparison with the account was partial", "not looked up: " + ", ".join(rec["not_looked_up"][:8]), how))
    return faults


# ---- the page --------------------------------------------------------------------------------------

def _clock(h: int, m: int) -> str:
    return f"{(h - 1) % 12 + 1}:{m:02d} {'am' if h < 12 else 'pm'}"


def when(cron: str | None) -> str:
    """A schedule in plain words. Only the shapes in use; any other is shown as it stands."""
    if not cron:
        return "when needed"
    f = cron.split()
    f = f[1:] if f[0].startswith("CRON_TZ=") else f
    if len(f) != 5 or not f[0].isdigit() or f[2:4] != ["*", "*"]:
        return cron
    minute, hour, day = int(f[0]), f[1], {"*": "every day", "0": "Sundays"}.get(f[4])
    if day is None:
        return cron
    if hour == "*":
        return f"every hour at :{minute:02d}"
    if hour.isdigit():
        return f"{day} at {_clock(int(hour), minute)}"
    ends = [p.split("-") for p in hour.split(",")]
    return f"{day}, hourly from {_clock(int(ends[0][0]), minute)} to {_clock(int(ends[-1][-1]), minute)}"


def render(inv: dict, root: Path | None = None) -> str:
    live = [r for r in inv["routines"] if r["state"] == "live"]
    out = ["# What Bluebird keeps running", "",
           "<!-- Made by `python -m bb.inventory write` from ops/inventory.yaml. Don't edit this page. -->", "",
           "Everything outside this repository that Bluebird needs. Times are Eastern. If something here is missing or switched off, "
           "`/doctor` says so within about a week, and a run that didn't happen shows in the app within the hour.", "",
           "## Scheduled tasks", "",
           f"Yours are at [{ROUTINES}](https://{ROUTINES}). The ones marked *project* are in the build project.", ""]
    for r in live:
        bits = [when(r.get("schedule"))]
        if r.get("connectors"):
            bits.append("may read " + ", ".join(c.replace("-", " ") for c in r["connectors"]))
        if r.get("project"):
            bits.append("*project*")
        out.append(f"- **{r['name']}**: {r['does']}. {'; '.join(bits).capitalize() if not bits[0][0].isupper() else '; '.join(bits)}.")
    planned = [r for r in inv["routines"] if r["state"] == "planned"]
    if planned:
        out += ["", "Not made yet: " + "; ".join(f"**{r['name']}** ({r['does'][0].lower() + r['does'][1:]})" for r in planned) + "."]
    dead = [r for r in inv["routines"] if r["state"] == "dead"]
    if dead:
        out += ["", "Finished, safe to delete: " + ", ".join(r["name"] for r in dead) + "."]
    out += ["", "## Environments", "", "An environment is where a run works: which sites it may reach, and which tokens it holds.", ""]
    for e in inv["environments"]:
        n = len(hosts(e, root))
        out.append(f"- **{e['name']}**: {e['for']}. " + (f"{n} allowed sites ({', '.join(f'[{Path(f).name}](../{f})' for f in e['hosts'])})." if n else
                                                        "Its sites change with the work, so they aren't listed."))
        out.append(f"  Holds {', '.join(f'`{v}`' for v in e['variables'])}.")
        if e.get("leftover"):
            out.append(f"  Left over, unused: {', '.join(f'`{v}`' for v in e['leftover'])}.")
    out += ["", "## Tokens and passwords", "", "Names only. The last part is the [runbook](../ops/runbook.md) entry for when one is lost or stops working.", ""]
    out += [f"- **{s['name']}**: {s['opens']}. Kept in {s['kept']}. {s['if_lost']}." for s in inv["secrets"]]
    out += ["", "## Services", ""]
    out += [f"- **{s['name']}**: {f'[open]({s['where']})' if s['where'].startswith('https://') else s['where']}. {s['note']}." for s in inv["services"]]
    out += ["", "## Making one again", "",
            "The settings of each task (schedule, model, environment, connectors) are in [ops/inventory.yaml](../ops/inventory.yaml); its prompt is "
            "one line, \"Read *its run step* and follow it exactly.\" Ask any build thread for the steps by name.", ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.inventory", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("write", "check", "ask"):
        sub.add_parser(c)
    c = sub.add_parser("compare")
    c.add_argument("file", type=Path)
    c.add_argument("--run", required=True)
    a = ap.parse_args(argv)
    inv = load()
    if inv is None:
        print(f"no {FILE} here")
        return 1
    if a.cmd == "write":
        atomic_write(config.ROOT / PAGE, render(inv).encode())
        print(f"wrote {PAGE}")
        return 0
    if a.cmd == "ask":
        print(json.dumps(ask(inv), indent=1))
        return 0
    if a.cmd == "check":
        found = check(inv)
        print("\n".join(f"{f['severity']}: {f['title']} ({f['detail']})" for f in found) or "the inventory and the code agree")
        return 1 if found else 0
    if not RUN_RE.fullmatch(a.run):
        ap.error("--run must look like t20261228T124700Z")
    res = compare(inv, json.loads(a.file.read_text()))
    rec = {"schema": "inventory.v1", "run": a.run, "compared_utc": cards.utc_text(datetime.now(timezone.utc)), **res}
    out = config.ROOT / RECORDS / f"{a.run}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(out, (json.dumps(rec, indent=1) + "\n").encode())
    for f in res["faults"]:
        print(f"{f['severity']}: {f['title']} ({f['detail']})")
    print(f"{len(res['faults'])} difference(s), {len(res['not_looked_up'])} not looked up; wrote {out.relative_to(config.ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
