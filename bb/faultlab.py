"""`bb.drill` plays a run's steps with the weather part faked. This plays the real thing: today's real run, on real weather,
in a copy of the repository, with one source or job broken. What the copy can't do, by construction:

- reach GitHub: its `origin` is a repository on this disk, and git there may only use local files;
- reach the app, a scheduled task, the alert server or a phone: every request goes through ops/faultlab/shim, which lets
  through only reads of weather sources, and no password or token is passed in. The app is a file, `app.json`;
  a push is a line in `pushes`.

    python -m bb.faultlab build --lab DIR --app FILE        # FILE: a saved listing of the app's cards
    python -m bb.faultlab play --lab DIR --id NAME --job hourly|morning|afternoon|ladder|briefing [--case CASE] [--now UTC] [--fault SOURCE=KIND ...]
                               [--no-app] [--no-git] [--cut N] [--unset NAME]
                               [--fresh HOURS] [--records-at UTC]
    python -m bb.faultlab sources

SOURCE is a name in config/faultlab.yaml; KIND is 403, 429, 503, hang, reset, html, empty or nodata. Each play starts from the same
copy and leaves DIR/plays/NAME: `play.json` (every instruction, seconds, crashes), `app.json`, `requests.log`, `work/`.
Weather replies are saved in DIR/replies, so every play sees the same weather and a source is asked once.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import config

SHIM = Path(__file__).resolve().parents[1] / "ops" / "faultlab" / "shim"
JOBS = {"hourly": ("w", ["bb.watchdog", "next", "--run"]), "morning": ("m", ["bb.morningnext", "--run"]),
        "afternoon": ("a", ["bb.dispatch", "next", "--name", "afternoon", "--run"]), "ladder": ("a", ["bb.ladder", "next", "--run"])}
JOBS["briefing"] = ("d", ["bb.desk", "next", "--case", "{case}", "--run"])
FOLLOW = {"dispatch-morning.md": "morning", "dispatch-afternoon.md": "afternoon", "dispatch-ladder.md": "ladder"}
BRANCHES = ("main", "wn3-cache", "claude/heartbeat")
RECORDS = ("alerts", "answers", "cases", "data/records", "data/snapshots", "data/yearround", "ledger", "memory", "ops/runs", "ops/smoke", "plans",
           "requests", "watch")
STEP_S = 600                 # a run's own limit on one command


def cfg() -> dict:
    return config.load("faultlab")


def environment(play: Path, lab: Path, python_dir: Path) -> dict:
    """Only what a run needs: nothing that signs in anywhere is copied."""
    keep = ("LANG", "LC_ALL", "HTTPS_PROXY", "https_proxy", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update(PATH=f"{python_dir}:/usr/local/bin:/usr/bin:/bin", HOME=str(play / "home"), PYTHONPATH=str(SHIM), PYTHONDONTWRITEBYTECODE="1",
               BLUEBIRD_ROLE="run", MINUTE_PASSWORD="not-the-real-one", BB_FAULTLAB=str(play), BB_FAULTLAB_SAVED=str(lab), GIT_ALLOW_PROTOCOL="file",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(play / "gitconfig"), GIT_TERMINAL_PROMPT="0")
    return env


def rewind(work: Path, at: datetime, models_h: float = 0) -> None:
    """Today's code over the records as they stood at `at`; with `models_h`, without the model runs, storm tables and skies of the
    hours before it, so the play has them all to fetch."""
    was = _git("rev-list", "-1", f"--before={at:%Y-%m-%dT%H:%M:%SZ}", "HEAD", cwd=work).strip()
    if was and was != _git("rev-parse", "HEAD", cwd=work).strip():
        had = [r for r in RECORDS if _git("ls-tree", was, "--", r, cwd=work)]
        _git("rm", "-r", "-q", "--ignore-unmatch", "--", *RECORDS, cwd=work)
        _git("checkout", was, "--", *had, cwd=work)
    if models_h:
        since = f"{at - timedelta(hours=models_h):%Y-%m-%dT%H:%M:%SZ}"
        for f in (work / "watch" / "models").glob("*/*.jsonl"):
            f.write_text("".join(x + "\n" for x in f.read_text().splitlines() if x and json.loads(x).get("pulled_utc", "") < since))
        stamp = since.replace("-", "").replace(":", "")
        for f in [*(work / "ops/runs/storm").glob("w*"), *(work / "ops/runs/column").glob("w*")]:
            if f.name[1:17] > stamp:
                f.unlink()
    _git("add", "--", *[r for r in RECORDS if (work / r).exists()], cwd=work)
    if _git("status", "--porcelain", cwd=work):
        _git("commit", "-q", "-m", "Lab: the records as they stood", cwd=work)
        _git("push", "-q", "origin", "main", cwd=work)


def _git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def build(lab: Path, app: Path, repo: Path | None = None, main: str = "refs/remotes/origin/main") -> dict:
    """The copy every play starts from: DIR/base/{origin.git, work}, and the app's cards as a file."""
    from bb import appdb
    repo = repo or config.ROOT
    base = lab / "base"
    shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True)
    _git("init", "-q", "--bare", "-b", "main", str(base / "origin.git"))
    _git("fetch", "-q", "--update-shallow", str(repo), *[f"+{main if b == 'main' else f'refs/remotes/origin/{b}'}:refs/heads/{b}" for b in BRANCHES], cwd=base / "origin.git")
    _git("clone", "-q", str(base / "origin.git"), str(base / "work"))
    docs = {d["id"]: {"data": d["data"], "version": d["version"]} for d in appdb.read_pages([app]) if "data" in d}
    (base / "app.json").write_text(json.dumps({"cards": docs, "taps": {}, "requests": {}, "scenes": {}}))
    return {"main": _git("rev-parse", "--short", "main", cwd=base / "origin.git").strip(), "cards": len(docs)}


class App:
    """The app's database as a file, with the real one's rule: a write that names an old version is refused, whole call."""

    def __init__(self, play: Path, down: bool = False):
        self.path, self.down, self.db = play / "app.json", down, json.loads((play / "app.json").read_text())

    def listing(self, collection: str, out: Path) -> bool:
        if self.down:
            return False
        out.write_text("".join(json.dumps({"id": k, **v}) + "\n" for k, v in self.db[collection].items()))
        return True

    def write(self, ops: list[dict], work: Path) -> bool:
        if self.down:
            return False
        rows = [(o, *o["path"].split("/", 1)) for o in ops]
        for o, c, k in rows:
            have = self.db[c].get(k)
            if (have or {}).get("version") != o.get("ifVersion"):
                return False
        for o, c, k in rows:
            if o["op"] == "delete":
                self.db[c].pop(k, None)
            else:
                data = o["data"] if "data" in o else json.loads((work / o["file_path"]).read_text())
                self.db[c][k] = {"data": data, "version": o.get("ifVersion", 0) + 1}
        self.path.write_text(json.dumps(self.db))
        return True


class Play:
    def __init__(self, lab: Path, name: str, faults: list[dict], now: datetime, *, no_app=False, no_git=False, cut: int | None = None, unset: list[str] | None = None,
                 models_h: float = 0, at: datetime | None = None, ask_all=False, after: str | None = None):
        """`after`: start where another play ended, as the next hour does."""
        self.lab, self.dir = lab, lab / "plays" / name
        shutil.rmtree(self.dir, ignore_errors=True)
        shutil.copytree(lab / "plays" / after if after else lab / "base", self.dir, symlinks=True)
        for left in ("home", "requests.log", "play.json"):
            f = self.dir / left
            shutil.rmtree(f, ignore_errors=True) if f.is_dir() else f.unlink(missing_ok=True)
        (self.dir / "home").mkdir()
        (self.dir / "gitconfig").write_text("[user]\n name = Lab\n email = lab@example.invalid\n[advice]\n detachedHead = false\n")
        (self.dir / "faults.json").write_text(json.dumps({"faults": faults, "allow": cfg()["allow"],
                                                           "saved_only": [] if ask_all else cfg()["saved_only"]}))
        self.work = self.dir / "work"
        _git("remote", "set-url", "origin", str(self.dir / "origin.git"), cwd=self.work)
        self.env = environment(self.dir, lab, Path(sys.executable).parent)
        for k in unset or []:
            self.env.pop(k, None)
        self.now, self.app, self.cut = now, App(self.dir, no_app), cut
        self.rec = {"id": name, "faults": faults, "now": f"{now:%Y-%m-%dT%H:%M:%SZ}", "steps": [], "pushes": [], "crashes": []}
        for k, v in self.env.items():
            if k.startswith("GIT_"):
                os.environ[k] = v
        if after:
            shutil.rmtree(self.work / "out", ignore_errors=True)          # a session's scratch goes with its container
        else:
            rewind(self.work, at or now, models_h)
        if no_git:                              # main refuses every push, as when GitHub is down for writes
            hook = self.dir / "origin.git" / "hooks" / "pre-receive"
            hook.write_text("#!/bin/sh\necho 'refused by the lab' >&2\nexit 1\n")
            hook.chmod(0o755)

    def py(self, *args: str) -> tuple[int, str, str]:
        try:
            p = subprocess.run([sys.executable, "-m", *args], cwd=self.work, env=self.env, capture_output=True, text=True, timeout=STEP_S)
        except subprocess.TimeoutExpired:
            return 124, "", f"cut off at {STEP_S} s"
        return p.returncode, p.stdout, p.stderr

    def _list(self, collection: str) -> bool:
        f = self.dir / f"page-{collection}.txt"
        return self.app.listing(collection, f) and self.py("bb.appdb", "save", "--collection", collection, str(f))[0] == 0

    def _calls(self, *args: str) -> bool:
        code, out, err = self.py(*args)
        if code:
            self.rec["crashes"].append({"at": args[0], "error": err[-600:]})
            return False
        return all([self.app.write(c, self.work) for c in json.loads(out)["calls"]])

    def act(self, ins: dict) -> list[str]:
        """What a well-behaved session answers. No forecaster is started: a seat that couldn't start is left out."""
        do, yes = ins["do"], lambda ok, good, bad="failed": good if ok else bad
        if do == "write_cards":
            return ["--cards", yes(self._list("cards") and self._calls("bb.sendcards", "--versions", "out/versions.json", "--batch", ins["batch"]), "written")]
        if do in ("list_taps", "list_requests"):
            return [f"--{do[5:]}", yes(self._list(do[5:]), "listed")]
        if do == "write_scenes":
            return ["--scenes", yes(self._calls("bb.appdb", "calls", "--docs", "out/scenes.json", "--collection", "scenes"), "written")]
        if do == "write_files":
            return ["--files", yes(self._list("cards") and self._calls("bb.appdb", "calls", "--docs", "out/charts.json", "--versions", "out/versions.json"), "written")]
        if do == "delete_scenes":
            ok = self._list("scenes")
            code, out, _ = self.py("bb.appdb", "deletes", "--batch", ins["batch"], "--versions", "out/versions_scenes.json")
            return ["--scenes", yes(ok and code == 0 and self.app.write(json.loads(out)["ops"], self.work), "written")]
        if do == "push":
            self.rec["pushes"].append(ins["message"])
            return ["--pushed", "sent"]
        if do == "publish_widget":
            shutil.copy(ins["file_path"], self.dir / "widget.json")
            return ["--widget", "published"]
        if do == "follow":
            job = FOLLOW.get(Path(ins["file"]).name)
            return ["--took-over", yes(bool(job) and self.run(job), "done")]
        if do == "run_background":
            self.background = subprocess.Popen(["bash", "-c", ins["command"].replace("uv run --frozen ", "")], cwd=self.work, env=self.env)
        if do == "wait":
            subprocess.run(["bash", "-c", ins["command"].replace("uv run --frozen ", "")], cwd=self.work, env=self.env, capture_output=True, timeout=STEP_S)
        if do == "write":                       # the Chief's part, filled in as the offline rehearsal does
            from bb import skeleton
            p = self.work / ins["path"]
            p.write_text(skeleton.stand_in_fill(p.read_text()))
        return []

    def frame(self, case: str) -> None:
        """A question already asked, asked again as new: its framing and nothing the first run found."""
        src, dst = self.work / "cases" / case, self.work / "cases" / f"lab-{case}"
        q = json.loads((src / "question.json").read_text().replace(case, dst.name))
        q.pop("release_utc", None)
        dst.mkdir()
        (dst / "question.json").write_text(json.dumps(q, indent=1))
        (dst / "phase.json").write_text(json.dumps({"case": dst.name, "phase": "framed", "tier": q["tier"], "run_id": f"i{self.now:%Y%m%dT%H%M%SZ}", "history": []}))
        self.case = dst.name

    def run(self, job: str) -> bool:
        letter, cmd = JOBS[job]
        cmd = [getattr(self, "case", "") if c == "{case}" else c for c in cmd]
        run = f"{letter}{self.now:%Y%m%dT%H%M%SZ}"
        flags: list[str] = []
        crashed = 0
        for n in range(60):
            if self.cut is not None and n >= self.cut:
                self.rec["cut"] = n
                return False
            t = time.time()
            code, out, err = self.py(*cmd, run, *flags, *([] if job == "briefing" else ["--now", f"{self.now:%Y-%m-%dT%H:%M:%SZ}"]))
            step = {"job": job, "asked": flags, "seconds": round(time.time() - t, 1)}
            self.rec["steps"].append(step)
            try:
                ins = json.loads(out[out.index("{"):])
            except ValueError:
                self.rec["crashes"].append({"at": f"{job} step {n}", "code": code, "error": (err or out)[-1500:]})
                crashed += 1
                if crashed > 1:                # the run step's own rule: once more, then stop
                    return False
                continue
            step["do"] = ins.get("do")
            if ins.get("do") in (None, "done"):
                self.rec["ending"] = ins
                self.rec.setdefault("closing", {})[job] = ins.get("closing") or ins
                return True
            flags = self.act(ins)
            step["answered"] = flags
        return False

    def finish(self) -> dict:
        (self.dir / "play.json").write_text(json.dumps(self.rec, indent=1) + "\n")
        return self.rec


def fault(text: str) -> dict:
    name, _, kind = text.partition("=")
    s = cfg()["sources"][name]
    return {"source": name, "kind": kind or "503", "hosts": s["hosts"], "has": s.get("has", "")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.faultlab", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--app", type=Path, required=True)
    b.add_argument("--main", default="refs/remotes/origin/main", help="the commit the copy runs as main (a branch with a fix to try)")
    p = sub.add_parser("play")
    p.add_argument("--id", required=True)
    p.add_argument("--job", choices=sorted(JOBS), required=True)
    p.add_argument("--now")
    p.add_argument("--case", help="briefing: the case whose question is asked again")
    p.add_argument("--fault", nargs="*", default=[])
    p.add_argument("--no-app", action="store_true", help="the app's database refuses everything")
    p.add_argument("--after", metavar="PLAY", help="start where that play ended, as the next hour does")
    p.add_argument("--no-git", action="store_true", help="main refuses every push")
    p.add_argument("--cut", type=int, help="the run dies before this step")
    p.add_argument("--fresh", type=float, default=0, metavar="HOURS", help="forget the model runs of these last hours, so they are fetched again")
    p.add_argument("--records-at", help="the records as they stood then, not at --now: the runs since then never happened")
    p.add_argument("--ask-all", action="store_true", help="ask Open-Meteo too: once per build, so later plays have its replies")
    p.add_argument("--unset", nargs="*", default=[], help="settings the run finds missing, e.g. MINUTE_PASSWORD")
    for x in (b, p):
        x.add_argument("--lab", type=Path, required=True)
    sub.add_parser("sources")
    a = ap.parse_args(argv)
    if a.cmd == "sources":
        for k, v in cfg()["sources"].items():
            print(f"{k:14} {v['what']}")
        return 0
    lab = a.lab.resolve()
    if a.cmd == "build":
        print(json.dumps(build(lab, a.app, main=a.main)))
        return 0
    def when(x):
        return datetime.strptime(x, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    now = when(a.now) if a.now else datetime.now(timezone.utc)
    play = Play(lab, a.id, [fault(f) for f in a.fault], now, no_app=a.no_app, no_git=a.no_git, cut=a.cut, unset=a.unset, models_h=a.fresh,
                at=when(a.records_at) if a.records_at else None, ask_all=a.ask_all, after=a.after)
    if a.job == "briefing":
        play.frame(a.case)
    play.run(a.job)
    r = play.finish()
    print(json.dumps({"id": a.id, "seconds": round(sum(s["seconds"] for s in r["steps"])), "steps": [s.get("do") for s in r["steps"]],
                      "crashes": r["crashes"], "pushes": r["pushes"], "closing": r.get("closing")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
