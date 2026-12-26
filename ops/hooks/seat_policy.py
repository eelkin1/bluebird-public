#!/usr/bin/env python3
"""Bluebird seat-policy hook (PreToolUse, global, fail-closed).

Product Document section 24 ("Tool limits come from one global hook") and Agent Manual
overview. Claude Code runs this before every tool call and passes the hook input as JSON on
stdin. Inside a subagent the input carries `agent_type` (the seat's `name`); in the main
session it is absent or null.

Decisions:
- deny: exit code 2, reason on stderr (Claude Code treats this like permissionDecision "deny").
- no decision: exit code 0 and no output, so the settings deny rules still apply on top.
  This hook never says "allow".

Fail closed: bad input, a missing or broken policy file, or any crash denies the call. The
settings entry also sets onFailure "block", which covers the hook not starting or timing out.

Standard library only, so it runs before `uv sync` and stays well under 100 ms.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
POLICY_DIR = Path(os.environ.get("BLUEBIRD_POLICY_DIR", ROOT / "ops" / "policy"))

# Characters that would let a command do more than run one bb subcommand with plain arguments.
SHELL_META = set(";&|`$<>(){}\\\n\r*?[]~!#")
# The K-ville night desk's frozen seats (step 2 L1, bb/kvsnapshot.py) are named kville-v1-<seat>; they work under
# their seat's row, so one policy covers the live and the frozen copy.
FROZEN_PREFIX = "kville-v1-"


def seat_name(agent: object) -> object:
    return agent[len(FROZEN_PREFIX):] if isinstance(agent, str) and agent.startswith(FROZEN_PREFIX) else agent


BB_PREFIXES = (("bb",), ("uv", "run", "bb"), ("uv", "run", "--frozen", "bb"))


class Deny(Exception):
    """Raised with the reason a call is denied."""


def load_policy() -> dict:
    policy = json.loads((POLICY_DIR / "seats.json").read_text())
    if not isinstance(policy.get("seats"), dict) or not policy["seats"]:
        raise ValueError("seats.json has no seats")
    return policy


def load_scout_hosts() -> list[str]:
    path = POLICY_DIR / "scout_hosts.txt"
    hosts = []
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip().lower()
        if line:
            hosts.append(line)
    return hosts


def host_allowed(host: str, allowed: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for entry in allowed:
        if entry.startswith("*."):
            if host.endswith(entry[1:]) and host != entry[2:]:
                return True
        elif host == entry:
            return True
    return False


def parse_bb(command: str) -> list[str]:
    """Return the bb argument list (after `bb`), or raise Deny."""
    if not isinstance(command, str) or not command.strip():
        raise Deny("empty command")
    bad = sorted(set(command) & SHELL_META)
    if bad:
        raise Deny(f"seats run one bb command with plain arguments; found {''.join(bad)!r}")
    try:
        words = shlex.split(command)
    except ValueError as exc:
        raise Deny(f"could not parse command: {exc}") from None
    for prefix in BB_PREFIXES:
        if tuple(words[: len(prefix)]) == prefix:
            args = words[len(prefix) :]
            break
    else:
        raise Deny("seats may run only bb commands")
    if not args:
        raise Deny("bb needs a subcommand")
    for arg in args:
        if "://" in arg or ".." in arg or arg.startswith("/"):
            raise Deny(f"bb arguments may not be URLs, absolute paths or '..': {arg!r}")
        if "=" in arg and not arg.startswith("--"):
            raise Deny(f"environment assignments are not allowed: {arg!r}")
        if any(m in arg for m in RAW_MARKERS):
            raise Deny("bb arguments may not point at raw K-ville Slack text (data/kville/history/raw/)")
    return args


def check_flags(sub: str, args: list[str], rule: dict) -> None:
    flags = {a.split("=", 1)[0] for a in args if a.startswith("-")}
    for flag in rule.get("require", []):
        if flag not in flags:
            raise Deny(f"bb {sub} needs {flag} for this seat")
    if "only" in rule:
        extra = sorted(flags - set(rule["only"]))
        if extra:
            raise Deny(f"bb {sub} flags not allowed for this seat: {' '.join(extra)}")
    banned = sorted(flags & set(rule.get("forbid", [])))
    if banned:
        raise Deny(f"bb {sub} flags not allowed for this seat: {' '.join(banned)}")


def check_bash(seat: str, row: dict, policy: dict, tool_input: dict) -> None:
    args = parse_bb(tool_input.get("command", ""))
    if args in (["--help"], ["-h"]):
        return  # the command list: prints usage only, reads no data (level BQ seat evals)
    sub = args[0]
    if sub in row["bb"] and args[1:] in (["--help"], ["-h"]):
        return  # one allowed command's usage
    if sub not in row["bb"]:
        allowed = ", ".join(f"bb {s}" for s in row["bb"]) or "no bb commands"
        raise Deny(f"{seat} may run only {allowed}; not bb {sub}")
    if sub == "wn3":
        if len(args) < 2:
            raise Deny("bb wn3 needs a subcommand")
        wsub = args[1]
        allowed = list(row.get("wn3", []))
        if policy.get("wn3_member_layer") is True:
            allowed += row.get("wn3_member_layer", [])
        if wsub in policy.get("wn3_never", []) or wsub not in allowed:
            raise Deny(f"{seat} may not run bb wn3 {wsub}")
    rule = row.get("flags", {}).get(sub)
    if rule:
        check_flags(sub, args[1:], rule)


def check_webfetch(seat: str, tool_input: dict) -> None:
    url = tool_input.get("url")
    if not isinstance(url, str):
        raise Deny("WebFetch without a URL")
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise Deny(f"WebFetch URL not allowed: {url!r}")
    if parts.username or parts.password or parts.port not in (None, 443, 80):
        raise Deny("WebFetch URL may not carry credentials or a port")
    if not host_allowed(parts.hostname, load_scout_hosts()):
        raise Deny(f"{parts.hostname} is not on ops/policy/scout_hosts.txt")


SEAT_ALWAYS = {"SubagentHandback"}


def check_seat(seat: str, data: dict, policy: dict) -> None:
    row = policy["seats"].get(seat)
    if row is None:
        raise Deny(f"agent type {seat!r} is not a Bluebird seat")
    tool = data.get("tool_name")
    if not isinstance(tool, str) or not tool:
        raise Deny("hook input has no tool_name")
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        raise Deny("hook input has no tool_input object")
    if tool in SEAT_ALWAYS:
        return  # the runtime's own report hand-back (spike S4 run 1)
    if tool.startswith("mcp__"):
        raise Deny("seats may not use connector (MCP) tools")
    if tool not in row["tools"]:
        raise Deny(f"{seat} may not use {tool}")
    if tool not in ("Read", "Grep", "Glob") and debate_active() is not None:
        raise Deny("in a quick debate a seat reads the case files only: no commands and no downloads")
    if seat == DESIGNER:
        check_design(tool, tool_input, data.get("cwd"))
    if seat in SNOW_SEATS:
        check_snow_read(seat, tool_input, data.get("cwd"))
    if tool in ("Read", "Grep", "Glob"):
        check_raw_history_read(tool, tool_input, data.get("cwd"))
        check_read_gate(seat, tool, tool_input, data.get("cwd"))
    elif tool == "Bash":
        check_bash(seat, row, policy, tool_input)
    elif tool == "WebFetch":
        check_webfetch(seat, tool_input)
        log_fetch(seat, tool_input["url"])


# The snow trial's two sealed forecasters (ops/prereg/snow-forecasters.md): each reads only its own folder of the morning code has open.
SNOW_SEATS = {"snow-forecaster-words": "words", "snow-forecaster-pictures": "pictures"}
SNOW_MAX_AGE_S = 3 * 3600


def snow_folder(seat: str) -> Path | None:
    """`out/snow/<morning>/<words|pictures>/` for the morning bb.snowtrial opened in the last three hours, or None."""
    import time

    p = ROOT / "out" / "snow" / "open.json"
    try:
        if not 0 <= time.time() - p.stat().st_mtime <= SNOW_MAX_AGE_S:
            return None
        morning = json.loads(p.read_text())["morning"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(morning, str) or not re.fullmatch(r"\d{8}", morning):
        return None
    return Path(os.path.realpath(ROOT)) / "out" / "snow" / morning / SNOW_SEATS[seat]


def check_snow_read(seat: str, tool_input: dict, cwd: object) -> None:
    folder = snow_folder(seat)
    if folder is None or not repo_path(tool_input.get("file_path"), cwd).is_relative_to(folder):
        raise Deny("this forecaster is sealed: it reads only the page named in its prompt and the files beside it")


def check_snow_spawn(seat: str, tool_input: dict) -> None:
    folder = snow_folder(seat)
    want = None if folder is None else f"out/snow/{folder.parent.name}/{folder.name}/page.md"
    if want is None or tool_input["prompt"].strip() != want or not (folder / "page.md").is_file():
        raise Deny(f"{seat}'s prompt must be exactly out/snow/<morning>/{SNOW_SEATS[seat]}/page.md, the page bb.snowtrial wrote "
                   "for the morning it has open")
    if tool_input.get("model") or tool_input.get("effort"):
        raise Deny("the snow trial's forecasters run on the model in their own file; leave model and effort out")


def check_design(tool: str, tool_input: dict, cwd: object) -> None:
    """"""
    from datetime import datetime, timezone
    try:
        end = datetime.fromisoformat(json.loads((ROOT / "out" / "stage.json").read_text())["until_utc"])
        over = datetime.now(timezone.utc) > end
    except (OSError, ValueError, KeyError, TypeError):
        over = False                                  # no finish time set
    if over:
        raise Deny("time is up and the briefing is due: hand back now. The last page that passed its check goes out")
    if tool not in ("Write", "Edit"):
        return
    root = Path(os.path.realpath(ROOT)) / "out" / "pages"
    target = repo_path(tool_input.get("file_path"), cwd)
    rel = target.relative_to(root).parts if target.is_relative_to(root) else ()
    if len(rel) < 3 or rel[2] in ("kit", "page.html", "draft.html", "checks.json", "look"):
        raise Deny("the Briefing Designer writes only its own page, in out/pages/<case>/<run>/ (code fills the kit and page.html)")


def log_fetch(seat: str, url: str) -> None:
    """"""
    try:
        from datetime import datetime, timezone
        cases = Path(os.path.realpath(ROOT / "cases"))
        hits = []
        for case_dir in sorted(cases.iterdir()) if cases.is_dir() else []:
            try:
                phase = json.loads((case_dir / "phase.json").read_text()).get("phase")
                lock = json.loads((case_dir / "lock.json").read_text())
                exp = datetime.fromisoformat(str(lock["expires_utc"]).replace("Z", "+00:00"))
            except Exception:
                continue
            run = lock.get("run_id")
            if phase in SPAWN_PHASES and exp > datetime.now(timezone.utc) and isinstance(run, str) \
                    and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run) \
                    and (case_dir / "runs" / run / "briefs" / f"{seat}.md").is_file():
                hits.append(case_dir / "runs" / run)
        if len(hits) == 1 and "\n" not in url and len(url) <= 2000:
            d = hits[0] / "scout"
            d.mkdir(parents=True, exist_ok=True)
            with open(d / "fetched.txt", "a", encoding="utf-8") as fh:
                fh.write(url + "\n")
    except Exception:
        pass



RAW_HISTORY = ("data", "kville", "history", "raw")
RAW_MARKERS = ("history/raw", "history\\raw")
RECURSIVE_SEARCH = {"grep", "egrep", "fgrep", "rg", "ag", "ack", "find"}


def raw_history_dir() -> Path:
    return Path(os.path.realpath(ROOT.joinpath(*RAW_HISTORY)))


def inside_raw(target: Path) -> bool:
    raw = raw_history_dir()
    return target == raw or target.is_relative_to(raw)


def above_raw(target: Path) -> bool:
    raw = raw_history_dir()
    return target != raw and raw.is_relative_to(target)


def check_raw_history_read(tool: str, tool_input: dict, cwd: object) -> None:
    raw = tool_input.get("file_path") if tool == "Read" else tool_input.get("path")
    if tool == "Glob" and not raw:
        raw = glob_folder(tool_input.get("pattern"))
    target = repo_path(raw, cwd)
    if inside_raw(target):
        raise Deny("raw K-ville Slack text (data/kville/history/raw/) is closed to runtime agents; "
                   "use data/kville/history/derived/ or a bb command")
    if tool == "Grep" and above_raw(target) and tool_input.get("output_mode") == "content":
        raise Deny(f"a content search from {target} would reach data/kville/history/raw/; "
                   "search a narrower folder or use files_with_matches")


def check_raw_history_bash(command: str, cwd: object) -> None:
    if any(m in command for m in RAW_MARKERS):
        raise Deny("raw K-ville Slack text (data/kville/history/raw/) is closed to runtime agents")
    for words in bash_words(command):
        first = os.path.basename(words[0])
        if first not in RECURSIVE_SEARCH:
            continue
        flags = [w for w in words[1:] if w.startswith("-")]
        recursive = first in ("rg", "ag", "ack", "find") or any(
            f in ("-r", "-R", "--recursive", "--dereference-recursive")
            or (not f.startswith("--") and ("r" in f[1:] or "R" in f[1:])) for f in flags)
        if not recursive:
            continue
        paths = [repo_path(w, cwd) for w in words[1:] if not w.startswith("-")]
        if first != "find":
            paths = paths[1:]  # the first plain word is the pattern
        if not paths:
            paths = [repo_path(None, cwd)]
        if any(inside_raw(p) or above_raw(p) for p in paths):
            raise Deny("a recursive search from here would reach data/kville/history/raw/ "
                       "(raw Slack text, closed to runtime agents); search a narrower folder")


# ---- Round-one read gate (seats) -------------------------------------------------------

PHASES = ["framed", "baseline", "r1_open", "r1_closed", "scenarios", "challenge", "r2",
          "assembled", "edited", "published"]
GATE_OPENS_AT = PHASES.index("r1_closed")


def repo_path(raw: object, cwd: object) -> Path:
    base = Path(cwd) if isinstance(cwd, str) and cwd else ROOT
    p = Path(raw) if isinstance(raw, str) and raw else base
    if not p.is_absolute():
        p = base / p
    return Path(os.path.realpath(p))


GLOB_CHARS = set("*?[]{}")


def glob_folder(pattern: object) -> str | None:
    """The literal folder a Glob pattern starts with ("cases/x/data/*.json" -> "cases/x/data"),
    or None. Level 3.4 eval re-test: seats put the folder in the pattern and leave `path` out, and
    the hook read that as a search from the repository root. Every match of such a pattern lies
    under its literal folder, so that folder is the search's real reach. '..' gives no folder."""
    if not isinstance(pattern, str) or not pattern:
        return None
    parts = Path(pattern).parts
    lead = []
    for part in parts[:-1]:
        if part == ".." or GLOB_CHARS & set(part):
            break
        lead.append(part)
    if ".." in parts[: len(lead) + 1] or not lead:
        return None
    return str(Path(*lead))


def round_one_closed(case_dir: Path) -> bool:
    """True only if phase.json names a phase at or after r1_closed. Anything else: closed gate."""
    try:
        phase = json.loads((case_dir / "phase.json").read_text()).get("phase")
    except Exception:
        return False
    return phase in PHASES and PHASES.index(phase) >= GATE_OPENS_AT


def own_file(seat: str, name: str) -> bool:
    """A seat's own brief or memo: `<seat>.md`, `<seat>.json`, `<seat>.txt` or `<seat>.<x>.json`."""
    return name.startswith(seat + ".")


# Files directly under runs/<run_id>/ that seats may read while round one is open: code's
# baseline and its inputs (Chief tab step 7: analysts may read the baseline numbers themselves).
RUN_FILES_OPEN_IN_ROUND_ONE = ("baseline.json", "baseline_inputs.json")


def gated_target(seat: str, case_dir: Path, rel: tuple[str, ...]) -> bool:
    """Is `rel` (parts under cases/<id>/) a file this seat may not read in round one?"""
    if not rel:
        return True  # the whole case folder contains the gated parts
    head = rel[0]
    if head == "runs":
        # Level 3.1: briefs, memos and challenge files live under runs/<run_id>/. Only the
        # seat's own brief (runs/<r>/briefs/<seat>.md) and own memo files
        # (runs/<r>/memos/r<n>/<seat>.*) are open; everything else under runs/ stays closed.
        if len(rel) == 4 and rel[2] == "briefs":
            return not own_file(seat, rel[3])
        if len(rel) == 5 and rel[2] == "memos":
            return not own_file(seat, rel[4])
        if len(rel) == 3 and rel[2] in RUN_FILES_OPEN_IN_ROUND_ONE:
            return False  # level 3.4: the code baseline is the seats' input, never a seat's view
        return True
    if head in ("memos", "briefs"):
        if len(rel) == 1:
            return True
        return not rel[1].startswith(seat)  # a seat may read its own brief and memo
    if head == "challenge":
        return True
    return head.startswith("brief-v")  # published or draft briefings


def check_read_gate(seat: str, tool: str, tool_input: dict, cwd: object) -> None:
    cases = Path(os.path.realpath(ROOT / "cases"))
    raw = tool_input.get("file_path") if tool == "Read" else tool_input.get("path")
    if tool == "Glob" and not raw:
        raw = glob_folder(tool_input.get("pattern"))
    target = repo_path(raw, cwd)
    # Level 3.4: evals/ holds the frozen cases' answers and the planted Red Team flaws. No seat
    # reads it, and while an eval runs no search may start above it (bb reads it in replay mode).
    evals = Path(os.path.realpath(ROOT / "evals"))
    above = tool != "Read" and evals.is_relative_to(target) and (evals / "active.json").exists()
    if target == evals or target.is_relative_to(evals) or above:
        raise Deny("evals/ is closed to seats; search inside a named folder such as knowledge/ or "
                   "cases/<id>/data instead")
    try:
        rel = target.relative_to(cases).parts
    except ValueError:
        rel = None
    if rel:  # inside one case
        case_dir = cases / rel[0]
        if not round_one_closed(case_dir) and gated_target(seat, case_dir, rel[1:]):
            raise Deny(f"round one is open in case {rel[0]}: other memos, briefs and challenge files stay closed")
        return
    if tool == "Read":
        return
    # Grep/Glob from above cases/ (or at cases/ itself) would sweep every case's memos.
    if target == cases or cases.is_relative_to(target):
        if cases.is_dir():
            for case_dir in cases.iterdir():
                if case_dir.is_dir() and not round_one_closed(case_dir):
                    raise Deny(f"search from {target} would reach case {case_dir.name} while round one is open; "
                               f"search inside cases/{case_dir.name}/data instead")


# ---- Main session (Chief, dispatchers, Registrar) ----------------------------------------

RUN_DENY_FIRST_WORDS = {"pip", "pip3", "npm", "npx", "curl", "wget", "gh", "uvx"}
PROTECTED = (".claude", "CLAUDE.md", "bb", "ops/hooks", "ops/policy")
READ_ONLY_COMMANDS = {"cat", "head", "tail", "less", "ls", "wc", "grep", "rg", "diff", "stat", "file", "sha256sum"}
READ_ONLY_GIT = {"diff", "log", "show", "status", "ls-files", "blame", "rev-parse"}
RUN_DENY_GIT = {"commit", "push", "merge", "rebase", "reset", "pull", "cherry-pick", "revert", "am",
                "tag", "update-ref", "filter-branch", "stash"}


def role() -> str:
    # Unset means run: the stricter rules apply unless an environment says otherwise.
    return os.environ.get("BLUEBIRD_ROLE", "run")


def is_protected(target: Path) -> bool:
    root = Path(os.path.realpath(ROOT))
    try:
        rel = target.relative_to(root).as_posix()
    except ValueError:
        return False
    return any(rel == p or rel.startswith(p + "/") for p in PROTECTED)


def load_json_policy(name: str) -> dict:
    path = POLICY_DIR / name
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{name} is not a JSON object")
    return data


DESIGNER = "briefing-designer"
SPAWN_PHASES = ("r1_open", "challenge", "r2", "edited")   # edited: the Standards Editor (level 5.3)


def spawn_case(seat: str, prompt: str) -> str | None:
    """Level 3.1: the case a spawn belongs to, or None. A spawn must name the seat's brief,
    `cases/<id>/runs/<run_id>/briefs/<seat>.md`, in a case whose phase is r1_open, challenge or
    r2, whose live lock is held by that run, and where `bb brief` wrote that file. Dispatchers
    never write briefs or open round one, so they can't spawn seats; the Chief can't hand a seat
    anything but its brief path (the prompt length limit is in ops/policy/spawn.json)."""
    from datetime import datetime, timezone

    cases = Path(os.path.realpath(ROOT / "cases"))
    for m in re.finditer(r"cases/([a-z0-9][a-z0-9_-]{0,63})/runs/([A-Za-z0-9_-]{1,80})/briefs/"
                         + re.escape(seat) + r"\.md", prompt):
        case_dir, run = cases / m.group(1), m.group(2)
        try:
            phase = json.loads((case_dir / "phase.json").read_text()).get("phase")
            lock = json.loads((case_dir / "lock.json").read_text())
            exp = datetime.fromisoformat(str(lock["expires_utc"]).replace("Z", "+00:00"))
        except Exception:
            continue
        if phase == "edited" and seat not in ("standards-editor", DESIGNER):
            continue   # level 5.3: after render only the Standards Editor reads the briefing (and the designer draws it)
        waiting = phase in (("edited", "published") if seat == DESIGNER else SPAWN_PHASES)
        if waiting and lock.get("run_id") == run and exp > datetime.now(timezone.utc) \
                and (case_dir / "runs" / run / "briefs" / f"{seat}.md").is_file():
            return m.group(1)
    return None


def inline_brief_case(seat: str, prompt: str) -> str | None:
    """The live case whose brief for `seat` is exactly `prompt`, or None (see spawn_case)."""
    from datetime import datetime, timezone

    cases = Path(os.path.realpath(ROOT / "cases"))
    if not cases.is_dir() or not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", seat):
        return None
    want = prompt.rstrip()
    for case_dir in sorted(cases.iterdir()):
        try:
            phase = json.loads((case_dir / "phase.json").read_text()).get("phase")
            lock = json.loads((case_dir / "lock.json").read_text())
            exp = datetime.fromisoformat(str(lock["expires_utc"]).replace("Z", "+00:00"))
            run = lock.get("run_id")
            if phase not in SPAWN_PHASES or exp <= datetime.now(timezone.utc) or \
                    not isinstance(run, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run):
                continue
            brief = (case_dir / "runs" / run / "briefs" / f"{seat}.md").read_text()
        except Exception:
            continue
        if brief.rstrip() == want:
            return case_dir.name
    return None


MISS_BRIEF_RE = re.compile(r"reports/misses/briefs/(m\d{8}T\d{6}Z)\.md")
MISS_BRIEF_MAX_AGE_S = 3 * 3600


def miss_brief(prompt: str) -> str | None:
    """Level 5.3 (JC-188): the Scorekeeper works the morning run's misses, not a case round. Its spawn
    prompt must name a brief code wrote (`python -m bb.scorekeep brief`) in the last few hours under
    reports/misses/briefs/; returns that run id, or None."""
    import time

    m = MISS_BRIEF_RE.fullmatch(prompt.strip())
    if not m:
        return None
    path = ROOT / "reports" / "misses" / "briefs" / f"{m.group(1)}.md"
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return None
    return m.group(1) if 0 <= age <= MISS_BRIEF_MAX_AGE_S else None


DEBATE_BRIEF_RE = re.compile(r"cases/([a-z0-9][a-z0-9-]{0,79})/debates/(q-[a-z0-9]{6,40})/(\d{1,2})-([a-z][a-z-]{1,40})\.md")
DEBATE_MAX_AGE_S = 2 * 3600


def debate_active() -> dict | None:
    """The running debate's marker, if it is fresh (a crashed debate stops counting after two hours)."""
    import time

    p = ROOT / "out" / "debate-active.json"
    try:
        if time.time() - p.stat().st_mtime > DEBATE_MAX_AGE_S:
            return None
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and isinstance(d.get("id"), str) and isinstance(d.get("case"), str) else None


def debate_brief(seat: str, prompt: str) -> str | None:
    """The debate id, when the prompt is exactly a fresh debate brief for this seat in the running debate."""
    import time

    m = DEBATE_BRIEF_RE.fullmatch(prompt.strip())
    act = debate_active()
    if not m or act is None or m.group(4) != seat or (m.group(1), m.group(2)) != (act["case"], act["id"]):
        return None
    path = ROOT / "cases" / m.group(1) / "debates" / m.group(2) / f"{m.group(3)}-{m.group(4)}.md"
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return None
    return m.group(2) if 0 <= age <= DEBATE_MAX_AGE_S else None


DASH_BRIEF_RE = re.compile(r"ops/runs/dashboard/briefs/(w\d{8}T\d{6}Z)\.md")
DASH_BRIEF_MAX_AGE_S = 2 * 3600


def dash_brief(prompt: str) -> str | None:
    """Level R1 (JC-R1-3): the Dashboard Editor works the hourly watchdog's brief, not a case round. Its spawn
    prompt must name a brief code wrote (`python -m bb.dashboard brief`, via the watchdog) in the last two
    hours under ops/runs/dashboard/briefs/; returns that run id, or None."""
    import time

    m = DASH_BRIEF_RE.fullmatch(prompt.strip())
    if not m:
        return None
    path = ROOT / "ops" / "runs" / "dashboard" / "briefs" / f"{m.group(1)}.md"
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return None
    return m.group(1) if 0 <= age <= DASH_BRIEF_MAX_AGE_S else None


STORM_BRIEF_RE = re.compile(r"ops/runs/storm/briefs/(w\d{8}T\d{6}Z)-([a-z][a-z-]{1,40})\.md")
STORM_SEATS = ("ensemble-analyst", "wildcard")


def storm_brief(seat: str, prompt: str) -> str | None:
    """"""
    import time

    m = STORM_BRIEF_RE.fullmatch(prompt.strip())
    if not m or seat not in STORM_SEATS or m.group(2) != seat:
        return None
    path = ROOT / "ops" / "runs" / "storm" / "briefs" / f"{m.group(1)}-{seat}.md"
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return None
    return m.group(1) if 0 <= age <= DASH_BRIEF_MAX_AGE_S else None


def check_spawn(tool_input: dict, policy: dict) -> None:
    seat = seat_name(tool_input.get("subagent_type"))
    if not isinstance(seat, str) or seat not in policy["seats"]:
        raise Deny(f"the main session may spawn Bluebird seats only, not {seat!r} "
                   "(no general-purpose, Explore, Plan or fork agents)")
    model = tool_input.get("model")
    if isinstance(model, str) and "fable" in model.lower() and seat != "red-team":
        raise Deny("Fable runs only for the Red Team")
    prompt = tool_input.get("prompt")
    if not isinstance(prompt, str):
        raise Deny("a seat spawn needs a prompt naming the seat's brief")
    spawn_rules = load_json_policy("spawn.json")
    if seat in (spawn_rules.get("inline_seats") or []):
        # A seat with no file tools (the Scout, level 4.4b) gets its brief's text as the prompt.
        # The prompt must BE a brief bb brief wrote for that seat in a live case, byte for byte
        # (trailing whitespace aside), so the Chief still can't add a word of its own.
        if len(prompt) > int(spawn_rules.get("inline_max_chars", 0)):
            raise Deny(f"{seat}'s prompt is longer than its brief can be")
        if inline_brief_case(seat, prompt) is None:
            raise Deny(f"{seat}'s prompt must be the exact text of its brief, "
                       f"cases/<id>/runs/<run_id>/briefs/{seat}.md, in a case waiting for it")
        return
    limit = spawn_rules.get("prompt_max_chars")
    if not isinstance(limit, int):
        raise Deny("ops/policy/spawn.json is missing prompt_max_chars")
    if len(prompt) > limit:
        raise Deny(f"a seat spawn passes only its brief path ({len(prompt)} > {limit} characters); "
                   "everything the seat needs is in the brief bb brief wrote")
    if seat in SNOW_SEATS:
        check_snow_spawn(seat, tool_input)
        return
    if seat == "scorekeeper":
        if miss_brief(prompt) is None:
            raise Deny("the Scorekeeper's prompt must be exactly reports/misses/briefs/<run>.md, a brief "
                       "python -m bb.scorekeep wrote in the last three hours")
        return
    if "/debates/" in prompt:
        if seat in ("scout", "standards-editor", "scorekeeper", "dashboard-editor", DESIGNER) or debate_brief(seat, prompt) is None:
            raise Deny(f"{seat}'s debate prompt must be exactly cases/<case>/debates/<id>/<n>-{seat}.md, the brief "
                       "bb.debate wrote for this turn of the running quick debate")
        return
    if seat == "dashboard-editor":
        if dash_brief(prompt) is None:
            raise Deny("the Dashboard Editor's prompt must be exactly ops/runs/dashboard/briefs/<run>.md, a brief "
                       "the watchdog wrote in the last two hours")
        return
    if "ops/runs/storm/briefs/" in prompt:
        if storm_brief(seat, prompt) is None:
            raise Deny(f"{seat}'s storm prompt must be exactly ops/runs/storm/briefs/<run>-{seat}.md, a brief the watchdog wrote "
                       "for the Ensemble Analyst or the Wildcard in the last two hours")
        return
    if spawn_case(seat, prompt) is None:
        raise Deny(f"no open case is waiting for {seat}: the prompt must name "
                   f"cases/<id>/runs/<run_id>/briefs/{seat}.md written by bb brief, in a case at "
                   "r1_open, challenge or r2 whose lock that run holds")


def check_trigger(tool_input: dict) -> None:
    triggers = load_json_policy("triggers.json").get("triggers") or {}
    tid = tool_input.get("trigger_id")
    rule = triggers.get(tid) if isinstance(tid, str) else None
    if not isinstance(rule, dict):
        raise Deny(f"trigger {tid!r} is not on ops/policy/triggers.json")
    text = tool_input.get("text", "")
    pattern = rule.get("text_regex")
    if not isinstance(text, str) or not isinstance(pattern, str) or re.fullmatch(pattern, text) is None:
        raise Deny(f"fire text for {tid} does not match its rule")


def bash_words(command: str) -> list[list[str]]:
    """Split a command into its subcommands' words; unparseable text is one word list."""
    out = []
    for part in re.split(r"&&|\|\||;|\||\n|\$\(|`|\(|\)", command):
        try:
            words = shlex.split(part)
        except ValueError:
            words = part.split()
        while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
            words = words[1:]  # leading VAR=value assignments
        if words:
            out.append(words)
    return out


GITHUB_TOKEN_RE = re.compile(r"GH_TOKEN|GITHUB_TOKEN|GH_ENTERPRISE_TOKEN|api\.github\.com", re.IGNORECASE)


ENV_DUMP_RE = re.compile(r"BLUEBIRD_FIRE_TOKEN|ECONET_HASH|environ|getenv|/proc/", re.IGNORECASE)
ENV_DUMP_FIRST_WORDS = {"env", "printenv", "export", "declare", "typeset", "set", "compgen"}


def git_subcommand(args: list[str]) -> str | None:
    """The git subcommand after global options (-C dir, -c key=value, --git-dir=..., etc.)."""
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"):
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        return a
    return None


def check_run_bash(command: str, cwd: object) -> None:
    if GITHUB_TOKEN_RE.search(command):
        raise Deny("runs may not use the GitHub token or the GitHub API (records go through python -m bb.commit)")
    if ENV_DUMP_RE.search(command):
        raise Deny("runs may not read environment variables or /proc (fire tokens); use python -m bb.fire")
    for words in bash_words(command):
        if os.path.basename(words[0]) in ENV_DUMP_FIRST_WORDS:
            raise Deny(f"{os.path.basename(words[0])} is not allowed in the run role (it can print fire tokens)")
    for words in bash_words(command):
        if words[:2] == ["uv", "run"]:
            words = words[2:]
            while words and words[0].startswith("-"):
                words = words[1:]  # uv run's own flags, e.g. --frozen
            if not words:
                continue
        first = os.path.basename(words[0])
        if first in RUN_DENY_FIRST_WORDS:
            raise Deny(f"{first} is not allowed in the run role")
        if first == "git":
            sub = git_subcommand(words[1:])
            if sub in RUN_DENY_GIT:
                raise Deny(f"git {sub} is not allowed in the run role; commit and push only with python -m bb.commit")
        if first in ("python", "python3") and words[1:3] == ["-m", "pip"]:
            raise Deny("pip is not allowed in the run role")
        if first == "uv" and len(words) > 1 and words[1] in ("add", "pip", "tool", "remove", "lock"):
            raise Deny(f"uv {words[1]} is not allowed in the run role")
        module_args = {i for i in range(2, len(words)) if words[i - 1] == "-m" and first in ("python", "python3")
                       and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", words[i])}
        touches = [w for i, w in enumerate(words) if i > 0 and i not in module_args and not w.startswith("-")
                   and is_protected(repo_path(w, cwd))]
        if touches:
            read_only = first in READ_ONLY_COMMANDS or (first == "git" and len(words) > 1 and words[1] in READ_ONLY_GIT)
            if not read_only:
                raise Deny(f"runs may not change protected paths ({touches[0]})")


ALERTS_DIR = ROOT / "alerts"
PAUSE_FILE = ROOT / "ops" / "PAUSE"
PUSH_RE = re.compile(r"<routine_summary>(.*)</routine_summary>", re.DOTALL)
ALERT_TZ = "America/New_York"   # must equal config/alerts.yaml `tz` (a test checks)


def alert_today() -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo(ALERT_TZ)).date().isoformat()


def check_push(tool_input: dict) -> None:
    """Level 2.6"""
    msg = tool_input.get("message")
    m = PUSH_RE.fullmatch(msg.strip()) if isinstance(msg, str) else None
    if m is None:
        raise Deny("PushNotification message must be <routine_summary>LINE</routine_summary>")
    line = m.group(1)
    if PAUSE_FILE.exists():
        raise Deny("Bluebird is paused (ops/PAUSE exists): no push of any kind")
    for f in sorted(ALERTS_DIR.glob("*.json")) if ALERTS_DIR.is_dir() else []:
        try:
            rec = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("status") == "sending" and rec.get("line") == line \
                and rec.get("local_date") == alert_today():
            return
    raise Deny("PushNotification line is not today's recorded alert (alerts/<id>.json, status sending, today's local_date)")


def check_docs_fallback(tool: str, tool_input: dict) -> None:
    """Claude Docs fallback (section 22): only the Bluebird doc's id, and never delete."""
    if tool == "mcp__Claude_Docs__delete":
        raise Deny("deleting in Claude Docs is denied")
    docs = load_json_policy("app.json").get("docs_fallback_ids") or []
    container = tool_input.get("container")
    ref = tool_input.get("ref")
    ids = []
    if isinstance(container, dict):
        ids.append(container.get("id"))
    if isinstance(ref, dict) and ref.get("object") == "project":
        ids.append(ref.get("id"))
    if not ids or any(i not in docs for i in ids):
        raise Deny("Claude Docs is allowed only for the Bluebird doc (ops/policy/app.json)")


CONTEXT_BASH_FORBIDDEN = re.compile(r"[;|`$<>\n\\&]")   # checked with each && removed


def check_context_bash(command: str, rules: list) -> None:
    if GITHUB_TOKEN_RE.search(command) or ENV_DUMP_RE.search(command):
        raise Deny("the context role may not touch tokens or the environment")
    if CONTEXT_BASH_FORBIDDEN.search(command.replace("&&", " ")):
        raise Deny("the context role runs one listed command at a time (only && may join them)")
    for part in command.split("&&"):
        part = " ".join(part.split())
        if not any(isinstance(r, str) and re.fullmatch(r, part) for r in rules):
            # No command text in the reason: it is logged and committed, and could carry email text.
            raise Deny("command not on the context role's list (ops/policy/context_tools.json)")


def own_tool_result(path: Path, data: dict) -> bool:
    """A connector result too big for the chat is saved by Claude Code beside this session's transcript, in
    `<session id>/tool-results/`."""
    sid, transcript = data.get("session_id"), data.get("transcript_path")
    if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9-]{8,80}", sid) or not isinstance(transcript, str):
        return False
    t = Path(transcript)
    if not t.is_absolute() or t.name != f"{sid}.jsonl":
        return False
    return path.parent == Path(os.path.realpath(t.parent / sid / "tool-results")) and path.suffix in (".txt", ".json")


def check_context(data: dict) -> None:
    tool = data.get("tool_name")
    tool_input = data.get("tool_input")
    if not isinstance(tool, str) or not isinstance(tool_input, dict):
        raise Deny("hook input has no tool_name or tool_input")
    pol = load_json_policy("context_tools.json")
    allowed = pol.get("allowed")
    if not isinstance(allowed, list) or tool not in allowed:
        raise Deny(f"{tool} is not on the context role's tool list (ops/policy/context_tools.json)")
    cwd = data.get("cwd")
    root = Path(os.path.realpath(ROOT))
    if tool == "Read":
        raw = tool_input.get("file_path")
        if not isinstance(raw, str):
            raise Deny("Read without a path")
        try:
            repo_path(raw, cwd).relative_to(root)
        except ValueError:
            if own_tool_result(repo_path(raw, cwd), data):
                return
            raise Deny("the context role reads only inside the repository and its own saved tool results")
        check_raw_history_read(tool, tool_input, cwd)
    elif tool == "Write":
        raw = tool_input.get("file_path")
        ok = {(root / p).as_posix() for p in pol.get("write_paths") or []}
        if not isinstance(raw, str) or repo_path(raw, cwd).as_posix() not in ok:
            raise Deny(f"the context role writes only {sorted(pol.get('write_paths') or [])}")
    elif tool == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str):
            raise Deny("Bash without a command")
        check_context_bash(command, pol.get("bash") or [])
    elif tool == "ArtifactData":
        app = load_json_policy("app.json").get("app_urls") or []
        if tool_input.get("url") not in app:
            raise Deny("ArtifactData is allowed only for the app's URL (ops/policy/app.json)")
        out_dir = tool_input.get("out_dir")
        if out_dir is not None and (not isinstance(out_dir, str) or is_protected(repo_path(out_dir, cwd))):
            raise Deny(f"ArtifactData may not save into protected paths ({out_dir})")
        check_context_artifact(tool_input, pol, root)
    elif tool == ARTIFACTS + "db_list":
        check_app_slug(tool_input, load_json_policy("app.json"))
        check_db_list(tool_input, ["cards"])
    elif tool == ARTIFACTS + "db_write_files":
        check_app_slug(tool_input, load_json_policy("app.json"))
        check_context_files(tool_input, pol, root, cwd)
    elif tool.startswith(ARTIFACTS):
        raise Deny(f"{tool} has no rule for the context role")


def context_batches(rule: dict, root: Path) -> list:
    """The `writes` of every batch file code wrote for the Registrar (out/context/cards_<run>.json)."""
    out = []
    folder = root / str(rule.get("batch_dir", ""))
    for f in sorted(folder.glob("cards_c*Z.json")) if rule.get("batch_dir") and folder.is_dir() else []:
        if not re.fullmatch(r"cards_c\d{8}T\d{6}Z\.json", f.name):
            continue
        try:
            out.append(json.loads(f.read_text()).get("writes"))
        except (OSError, ValueError, AttributeError):
            continue
    return out


def check_context_files(tool_input: dict, pol: dict, root: Path, cwd: object) -> None:
    """check_context_artifact for db_write_files: plan cards only, each from the file bb.sendcards wrote for it, holding exactly
    what the batch code wrote says for that card."""
    rule = pol.get("artifact") or {}
    prefix = rule.get("doc_prefix")
    if not isinstance(prefix, str) or not prefix or not rule.get("sent_from"):
        raise Deny("ops/policy/context_tools.json has no plan card rule")
    cards = [w for ws in context_batches(rule, root) if isinstance(ws, list) for w in ws if isinstance(w, dict)]
    for _, doc, raw in file_writes(tool_input, ["cards"]):
        if not doc.startswith(prefix):
            raise Deny(f"the context role may write only plan cards ({prefix}...)")
        target = repo_path(raw, cwd)
        if target != sent_file(rule["sent_from"], doc):
            raise Deny("the context role sends only the card files code wrote")
        try:
            data = json.loads(target.read_text())
        except (OSError, ValueError):
            raise Deny("the card file could not be read") from None
        if not any(w.get("op") == "set" and w.get("doc_id") == doc and w.get("data") == data for w in cards):
            raise Deny("the card must be exactly the one code wrote for this run")


def check_context_artifact(tool_input: dict, pol: dict, root: Path) -> None:
    """"""
    rule = pol.get("artifact") or {}
    action = tool_input.get("action")
    if action not in (rule.get("actions") or []):
        raise Deny(f"the context role may only {sorted(rule.get('actions') or [])} the app")
    if action != "batch":
        return
    writes = tool_input.get("writes")
    prefix = rule.get("doc_prefix")
    if not isinstance(writes, list) or not writes or not isinstance(prefix, str) or not prefix:
        raise Deny("a context-role batch needs a writes list")
    for w in writes:
        if not isinstance(w, dict) or not str(w.get("doc_id", "")).startswith(prefix):
            raise Deny(f"the context role may write only plan cards ({prefix}...)")
    if writes not in context_batches(rule, root):
        raise Deny("the batch must be exactly the one code wrote for this run")


def check_widget_publish(tool_input: dict, cwd) -> None:
    """Step 4 V3: the Artifact tool is denied in the run role except on the Home Screen widget's own artifact, where a
    run may read it and publish the one data file code writes. The widget's code, any other file, any other artifact,
    a new artifact and every other action stay denied."""
    rule = load_json_policy("app.json").get("widget") or {}
    url, action = rule.get("url"), tool_input.get("action")
    if not url or tool_input.get("url") != url:
        raise Deny("the Artifact publish tool is denied in the run role, except for the widget's URL (ops/policy/app.json)")
    if action in (rule.get("read_actions") or []):
        # the tool refuses to replace a file the session has not read, so the data file itself may be read too
        if set(tool_input) - {"action", "url", "path"} or tool_input.get("path", "data.json") != "data.json":
            raise Deny("a run may read the widget's artifact and its data.json, with no other field")
        return
    if action not in (None, "publish"):
        raise Deny(f"a run may not {action} the widget's artifact")
    extra = sorted(set(tool_input) - set(rule.get("publish_keys") or []))
    if extra:
        raise Deny(f"a run may publish only the widget's data file (not allowed here: {', '.join(extra)})")
    want = Path(os.path.realpath(ROOT)) / str(rule.get("file"))
    raw, base = tool_input.get("file_path"), tool_input.get("root")
    if base is not None and (not isinstance(base, str) or repo_path(base, cwd) != want.parent):
        raise Deny(f"the widget's root is {rule.get('file')}'s folder")
    if not isinstance(raw, str) or want not in {repo_path(raw, cwd), repo_path(raw, base) if base else None}:
        raise Deny(f"a run may publish only {rule.get('file')} to the widget")


ARTIFACTS = "mcp__claude-artifacts__"


def only_keys(what: str, given: dict, allowed: set[str]) -> None:
    extra = sorted(set(given) - allowed)
    if extra:
        raise Deny(f"{what} may not carry {', '.join(extra)}")


def doc_path(op: dict, collections: list) -> tuple[str, str]:
    """(collection, document id) of a write, or Deny."""
    m = re.fullmatch(r"([a-z]+)/([^/]+)", op["path"]) if isinstance(op.get("path"), str) else None
    if m is None or m.group(1) not in collections:
        raise Deny(f"a run may write only collection/document in {collections}, not {op.get('path')!r}")
    return m.group(1), m.group(2)


def sent_file(folder: object, doc: str) -> Path:
    """Where bb.sendcards puts the card with this document id."""
    return Path(os.path.realpath(ROOT)) / str(folder) / f"{doc.replace('~', '_')}.json"


def check_app_slug(tool_input: dict, rule: dict) -> None:
    if tool_input.get("slug") not in (rule.get("app_slugs") or []):
        raise Deny("the app database tools are allowed only for the app (ops/policy/app.json app_slugs)")


def check_db_list(tool_input: dict, collections: list) -> None:
    only_keys("db_list", tool_input, {"slug", "collection", "as_file", "limit", "cursor"})
    if tool_input.get("collection") not in collections:
        raise Deny(f"a run may list only {collections}")


def file_writes(tool_input: dict, collections: list) -> list[tuple[str, str, str]]:
    """[(collection, document id, file_path)] of a db_write_files call: whole documents only, each from a named file. `uri`
    is the client's own field, so it may be there, but never in place of a file_path."""
    only_keys("db_write_files", tool_input, {"slug", "files", "idempotencyKey"})
    files = tool_input.get("files")
    if not isinstance(files, list) or not files or not all(isinstance(f, dict) for f in files):
        raise Deny("db_write_files needs a files list")
    out = []
    for f in files:
        only_keys("a db_write_files entry", f, {"op", "path", "file_path", "ifVersion", "uri"})
        if f.get("op") != "set" or not isinstance(f.get("file_path"), str):
            raise Deny("a run writes whole documents from files: op set, with a file_path")
        out.append((*doc_path(f, collections), f["file_path"]))
    return out


def code_folder(target: Path, folders: list) -> bool:
    root = Path(os.path.realpath(ROOT))
    return any(target.is_relative_to(root / str(f)) for f in folders)


def check_code_file(raw: str, collection: str, db: dict, cwd: object) -> None:
    """A document goes to the app only from the folders code puts that collection's files in (app_db.files_from); the run
    may not write into them itself (check_main, app_db.code_only)."""
    target = repo_path(raw, cwd)
    folders = (db.get("files_from") or {}).get(collection) or []
    if not code_folder(target, folders) or target.suffix != ".json":
        raise Deny(f"a run may send {collection} only from .json files code wrote under {folders} ({raw})")


def check_old_app_tool(tool_input: dict, cwd: object) -> None:
    """ArtifactData, should the platform bring it back: the limits check_app_db gives the tools that replaced it."""
    rule = load_json_policy("app.json")
    db = rule.get("app_db") or {}
    if tool_input.get("url") not in (rule.get("app_urls") or []):
        raise Deny("ArtifactData is allowed only for the app's URL (ops/policy/app.json)")
    action, collection = tool_input.get("action"), tool_input.get("collection")
    if action == "list":
        only_keys("ArtifactData list", tool_input, {"action", "url", "collection", "out_dir", "limit", "cursor"})
        if collection not in (db.get("read") or []):
            raise Deny(f"a run may list only {db.get('read')}")
        out_dir = tool_input.get("out_dir")
        if out_dir is not None and (not isinstance(out_dir, str) or is_protected(repo_path(out_dir, cwd))
                                    or code_folder(repo_path(out_dir, cwd), db.get("code_only") or [])):
            raise Deny(f"ArtifactData may not save into protected paths ({out_dir})")
        return
    only_keys(f"ArtifactData {action}", tool_input, {"action", "url", "collection", "doc_id", "if_version"}
              | ({"file_path"} if action == "set" else set()))
    path = f"{collection}/{tool_input.get('doc_id')}"
    doc_path({"path": path}, db.get("write") or [])
    if action == "set":
        if not isinstance(tool_input.get("file_path"), str):
            raise Deny("a run writes whole documents from files: set, with a file_path")
        check_code_file(tool_input["file_path"], collection, db, cwd)
    elif action == "delete":
        if not path.startswith(tuple(db.get("delete") or [])):
            raise Deny(f"a run may delete only {db.get('delete')} documents, not {path}")
    else:
        raise Deny(f"a run may not {action} with ArtifactData: list, set or delete only")


def check_app_db(tool: str, tool_input: dict, cwd: object) -> None:
    rule = load_json_policy("app.json")
    db = rule.get("app_db") or {}
    check_app_slug(tool_input, rule)
    if tool == ARTIFACTS + "db_list":
        check_db_list(tool_input, db.get("read") or [])
        return
    writable = db.get("write") or []
    if tool == ARTIFACTS + "db_write_files":
        for collection, _, raw in file_writes(tool_input, writable):
            check_code_file(raw, collection, db, cwd)
        return
    only_keys("db_write", tool_input, {"slug", "ops", "idempotencyKey"})
    ops = tool_input.get("ops")
    if not isinstance(ops, list) or not ops or not all(isinstance(o, dict) for o in ops):
        raise Deny("db_write needs an ops list")
    for o in ops:
        only_keys("a db_write op", o, {"op", "path", "data", "ifVersion"})
        _, doc = doc_path(o, writable)
        if o.get("op") == "delete":
            if not o["path"].startswith(tuple(db.get("delete") or [])):
                raise Deny(f"a run may delete only {db.get('delete')} documents, not {o['path']}")
        elif o.get("op") == "set":
            try:
                same = json.loads(sent_file(db["typed_from"], doc).read_text()) == o.get("data")
            except (OSError, ValueError):
                same = False
            if not same:
                raise Deny(f"{o['path']} must be exactly the card code wrote (python -m bb.sendcards)")
        else:
            raise Deny(f"a run may not {o.get('op')} documents: set or delete only")


def check_widget_files(tool: str, tool_input: dict, cwd: object) -> None:
    """check_widget_publish for list_files, read_file and publish_files."""
    rule = load_json_policy("app.json").get("widget") or {}
    if tool_input.get("slug") not in (rule.get("slugs") or []):
        raise Deny("artifact files are allowed only for the widget (ops/policy/app.json widget.slugs)")
    if tool == ARTIFACTS + "list_files":
        only_keys("list_files", tool_input, {"slug"})
        return
    if tool == ARTIFACTS + "read_file":
        only_keys("read_file", tool_input, {"slug", "path", "paths"})
        paths = tool_input.get("paths", [tool_input.get("path")])
        named = paths + ([tool_input["path"]] if "path" in tool_input else []) if isinstance(paths, list) else [None]
        if not named or any(p not in (rule.get("read_files") or []) for p in named):
            raise Deny(f"a run may read only {rule.get('read_files')} of the widget")
        return
    only_keys("publish_files", tool_input, {"slug", "files", "base_version", "label", "mode"})
    if tool_input.get("mode", "patch") != "patch":
        raise Deny("a run may only patch the widget's data file, never replace the widget")
    files = tool_input.get("files")
    if not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict):
        raise Deny("a run publishes exactly one file, the widget's data file")
    only_keys("the published file", files[0], {"as", "path", "uri"})
    want = Path(os.path.realpath(ROOT)) / str(rule.get("file"))
    raw = files[0].get("path")
    if files[0].get("as") != rule.get("publish_as") or not isinstance(raw, str) or repo_path(raw, cwd) != want:
        raise Deny(f"a run may publish only {rule.get('file')}, as {rule.get('publish_as')}")


def check_main(data: dict, policy: dict) -> None:
    tool = data.get("tool_name")
    if not isinstance(tool, str) or not tool:
        raise Deny("hook input has no tool_name")
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        raise Deny("hook input has no tool_input object")
    cwd = data.get("cwd")
    if role() == "context":
        check_context(data)
        return
    if tool in ("Agent", "Task"):
        check_spawn(tool_input, policy)
    elif tool == "mcp__claude-code-remote__fire_trigger":
        check_trigger(tool_input)
    if role() != "run":
        return
    if tool in ("Read", "Grep", "Glob"):
        raw = tool_input.get("file_path") or tool_input.get("path") or ""
        if isinstance(raw, str) and raw.startswith("/proc"):
            raise Deny("runs may not read /proc (fire tokens)")
        check_raw_history_read(tool, tool_input, cwd)
    elif tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        raw = tool_input.get("file_path") or tool_input.get("notebook_path")
        if not isinstance(raw, str) or is_protected(repo_path(raw, cwd)):
            raise Deny(f"runs may not write protected paths ({raw})")
        code_only = (load_json_policy("app.json").get("app_db") or {}).get("code_only") or []
        if code_folder(repo_path(raw, cwd), code_only):
            raise Deny(f"only code writes the files that go to the app ({raw})")
    elif tool == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str):
            raise Deny("Bash without a command")
        check_raw_history_bash(command, cwd)
        check_run_bash(command, cwd)
    elif tool == "Artifact":
        check_widget_publish(tool_input, cwd)
    elif tool == "PushNotification":
        check_push(tool_input)
    elif tool == "ArtifactData":
        check_old_app_tool(tool_input, cwd)
    elif tool in (ARTIFACTS + "db_list", ARTIFACTS + "db_write_files", ARTIFACTS + "db_write"):
        check_app_db(tool, tool_input, cwd)
    elif tool in (ARTIFACTS + "list_files", ARTIFACTS + "read_file", ARTIFACTS + "publish_files"):
        check_widget_files(tool, tool_input, cwd)
    elif tool.startswith("mcp__Claude_Docs__"):
        check_docs_fallback(tool, tool_input)
        if tool == "mcp__Claude_Docs__read":
            return  # read-only, doc id checked; every other Docs tool falls to the list below
    allowed = load_json_policy("main_tools.json").get("allowed")
    if not isinstance(allowed, list) or tool not in allowed:
        raise Deny(f"{tool} is not on the run role's main-session tool list (ops/policy/main_tools.json)")


def decide(data: object) -> str | None:
    """Return a deny reason, or None for no decision."""
    try:
        if not isinstance(data, dict):
            raise Deny("hook input is not a JSON object")
        policy = load_policy()
        seat = seat_name(data.get("agent_type"))
        if seat is None:
            check_main(data, policy)
        elif isinstance(seat, str) and seat:
            check_seat(seat, data, policy)
        else:
            raise Deny("agent_type is not a seat name")
    except Deny as exc:
        return str(exc)
    except Exception as exc:  # fail closed
        return f"seat policy failed ({type(exc).__name__}); denied to be safe"
    return None


def log_denial(data: object, reason: str) -> None:
    """Record the denial in the audit log (PostToolUse never sees denied calls). Never raises."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import audit_log

        audit_log.append(data, "denied", reason)
    except Exception:
        pass


def log_checked(data: object) -> None:
    """"""
    try:
        if str(data.get("tool_name")).startswith(ARTIFACTS) and role() == "run":
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import audit_log

            audit_log.append(data, "checked")
    except Exception:
        pass


def main() -> int:
    try:
        data = json.loads(sys.stdin.read())
    except Exception:
        data = None
    reason = decide(data)
    if reason is None:
        log_checked(data)
        return 0
    log_denial(data, reason)
    print(f"Bluebird seat policy: {reason}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
