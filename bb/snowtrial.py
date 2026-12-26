"""The snow and ice trial's morning, step by step (ops/prereg/snow-forecasters.md).

    python -m bb.snowtrial next --run RUN [--day YYYY-MM-DD]     does the next piece of work and prints one JSON instruction

Code decides the order and does all the work; the session only starts the sealed forecasters when told (ops/run-steps/snow-trial.md).
`do` is `again` (more to do: run the same command again), `spawn` (start the forecasters named, then run it again) or `done`.
Each call stays under nine minutes. What happened is kept in out/snow/<morning>/state.json, so a crashed call starts where it stopped.
Everything is saved on the trial's own branch (bb/snowbranch.py). Nothing here writes to main or to the live app.
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from bb import canada, config, output, snowask, snowbranch, snowchance, snowfreeze, snowpage, snowpictures

HOME = config.ROOT / "out" / "snow"
CALL_S = 480
FREEZE_S = 330             # a slow source starts nothing new after this, leaving time for what is under way


def cfg() -> dict:
    return config.load("snowtrial")


def today(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(ZoneInfo(cfg()["cutoff"]["tz"])).date()


class Morning:
    def __init__(self, day: date, run: str):
        self.day, self.run, self.dir = day, run, HOME / f"{day:%Y%m%d}"
        c = cfg()
        self.real = day == today() and date.fromisoformat(str(c["first"])) <= day <= date.fromisoformat(str(c["last"]))
        self.under = "" if self.real else "practice/"            # practice is never where a score could find it
        self.path = self.dir / "state.json"
        self.state = json.loads(self.path.read_text()) if self.path.exists() else {"day": str(day), "run": run, "done": {}, "tries": {}}

    def keep(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        output.atomic_write(self.path, json.dumps(self.state, indent=1).encode())


# ----- the steps: each does its work and returns None when finished, or an instruction to print -------------------------------
def save_canada(m: Morning) -> dict | None:
    name = f"canada/{canada.path(canada.run_of(m.day)).name}"
    if name in snowbranch.names("canada/"):
        m.state["canada"] = 1.0                  # an earlier run of the same day saved it, and a saved file is never changed
        return None
    p, share = canada.save(m.day, limit_s=CALL_S)
    if p is None:
        return {"do": "again", "note": f"Canadian ensemble {share:.0%} saved so far"}
    snowbranch.add({name: p.read_bytes()}, f"Canadian ensemble {m.day}")
    m.state["canada"] = round(share, 3)
    return None


def add_new(files: dict[str, bytes], message: str) -> None:
    """Save on the trial's branch what isn't there yet; an earlier run's file always stands."""
    there = set(snowbranch.names())
    if new := {k: v for k, v in files.items() if k not in there}:
        snowbranch.add(new, message)


def freeze(m: Morning) -> dict | None:
    """Every source read side by side, each kept as soon as it is in. One that fails twice is left out and named."""
    raw = m.dir / "raw"
    failed = m.state.setdefault("sources", {})
    under = f"{m.under}raw/{m.day:%Y%m%d}/"
    if not raw.exists() and (have := snowbranch.names(under)):       # an earlier run of this morning froze them: those stand
        for n, b in snowbranch.read(have).items():
            raw.mkdir(parents=True, exist_ok=True)
            output.atomic_write(raw / n.rsplit("/", 1)[1], b)
        return None
    waiting: list[str] = []
    todo = [n for n in snowfreeze.SOURCES if not (raw / f"{n}.json.xz").exists() and failed.get(n, {}).get("tries", 0) < 2]

    def one(name: str) -> None:
        try:
            kw = {"geps": {"saved": saved, "limit_s": FREEZE_S}, "ecmwf": {"parts": m.dir / "parts", "limit_s": FREEZE_S}}.get(name, {})
            snowfreeze.keep(raw / f"{name}.json.xz", snowfreeze.source(name, m.day, **kw))
            failed.pop(name, None)
        except snowfreeze.More as more:
            waiting.append(str(more))
        except Exception as exc:                 # one lost source never stops the others
            traceback.print_exc(file=sys.stderr)
            failed[name] = {"tries": failed.get(name, {}).get("tries", 0) + 1, "why": f"{type(exc).__name__}: {exc}"[:200]}
    def saved(f: str) -> bytes | None:
        return snowbranch.read([f])[f] if f in snowbranch.names("canada/") else None

    with ThreadPoolExecutor(len(todo) or 1) as pool:
        list(pool.map(one, todo))
    if waiting:
        return {"do": "again", "note": "; ".join(waiting)}
    if any(v["tries"] < 2 for v in failed.values()):
        return {"do": "again", "note": f"to read again: {', '.join(failed)}"}
    add_new({f"{under}{p.name}": p.read_bytes() for p in sorted(raw.glob("*.json.xz"))}, f"Snow trial {m.day}: the frozen inputs")
    return None


def start(m: Morning) -> dict | None:
    """Bluebird's own chances from the frozen inputs, saved before anyone else answers."""
    name = f"{m.under}mornings/{m.day:%Y%m%d}/start.json"
    if name in snowbranch.names():
        b = snowbranch.read([name])[name]
        output.atomic_write(m.dir / "start.json", b)
        m.state["doubt"] = sum(r["doubt"] for r in json.loads(b)["rows"])
        return None
    raw = {p.name.split(".")[0]: snowfreeze.load(p) for p in (m.dir / "raw").glob("*.json.xz")}
    rows = snowchance.chances(m.day, raw)
    if all(r["start"] is None for r in rows):
        raise OSError("fewer than two ensembles: no starting chances")
    d = {"morning": f"{m.day:%Y%m%d}", "made": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}", "cutoff": f"{snowfreeze.cutoff(m.day):%Y-%m-%dT%H:%M:%SZ}",
         "sources": {k: {"run": v["run"], "posted": v["posted"]} for k, v in raw.items()}, "rows": rows}
    b = json.dumps(d, indent=None, separators=(",", ":")).encode()
    output.atomic_write(m.dir / "start.json", b)
    m.state["doubt"] = sum(r["doubt"] for r in rows)
    add_new({name: b}, f"Snow trial {m.day}: starting chances")
    return None


# ----- the forecasters --------------------------------------------------------------------------------------------------------
def rows_of(m: Morning) -> list[dict]:
    return json.loads((m.dir / "start.json").read_text())["rows"]


def inputs(m: Morning) -> dict:
    return {n: snowfreeze.load(m.dir / "raw" / f"{n}.json.xz") for n in snowfreeze.SOURCES if (m.dir / "raw" / f"{n}.json.xz").exists()}


def evidence(m: Morning) -> dict | None:
    """The words, soundings and storm tracks behind the page, for the airports in doubt; the same cut-off."""
    rows, p, t = rows_of(m), m.dir / "raw" / "evidence.json.xz", m.dir / "raw" / "tracks.json.xz"
    if not snowpage.asked(rows):
        return None
    if not p.exists():
        snowfreeze.keep(p, snowpage.gather(m.day, rows))
        return {"do": "again", "note": "words and soundings frozen"}
    if not t.exists():
        try:
            snowfreeze.keep(t, snowpictures.tracks(m.day, inputs(m)))
        except Exception as exc:                 # the pictures lose their maps, the morning goes on
            traceback.print_exc(file=sys.stderr)
            m.state["tracks"] = f"{type(exc).__name__}: {exc}"[:200]
            snowfreeze.keep(t, {})
    add_new({f"{m.under}raw/{m.day:%Y%m%d}/{f.name}": f.read_bytes() for f in (p, t)}, f"Snow trial {m.day}: the frozen words and tracks")
    return None


def yesterday(m: Morning) -> dict:
    """{(airport, date): the chance the code gave a morning ago for the same day}."""
    n = f"{m.under}mornings/{m.day - timedelta(days=1):%Y%m%d}/start.json"
    if n not in snowbranch.names():
        return {}
    return {(r["place"], r["date"]): r["start"] for r in json.loads(snowbranch.read([n])[n])["rows"] if r["ahead"] == 2}


def pages(m: Morning) -> dict | None:
    rows = rows_of(m)
    if not snowpage.asked(rows):
        return None
    raw, e, T = inputs(m), snowfreeze.load(m.dir / "raw" / "evidence.json.xz"), snowfreeze.load(m.dir / "raw" / "tracks.json.xz")
    files, Q = snowpage.build(m.day, rows, raw, e, yesterday(m))
    snowask.write(m.dir, files, snowpictures.draw(rows, raw, e, T))
    output.atomic_write(m.dir / "questions.json", json.dumps(Q, indent=1).encode())
    under = f"{m.under}mornings/{m.day:%Y%m%d}/"
    add_new({f"{under}pages.tar.xz": snowask.bundle(m.dir), f"{under}questions.json": (m.dir / "questions.json").read_bytes()}, f"Snow trial {m.day}: the pages")
    return None


def begins(day: date) -> datetime:
    """When the first day forecast begins anywhere: midnight standard time in the easternmost zone."""
    return min(snowfreeze.window(day + timedelta(days=1), p[5])[0] for p in cfg()["places"])


def ask(m: Morning) -> dict | None:
    """Start both forecasters, take what the hook saved, and ask once more where an answer is missing or broken."""
    rows, A = rows_of(m), m.state.setdefault("asked", {})
    if not snowpage.asked(rows):
        m.state["answers"] = "nothing in doubt, so nobody was asked"
        return None
    under, there = f"{m.under}mornings/{m.day:%Y%m%d}/", set(snowbranch.names())
    Q = json.loads((m.dir / "questions.json").read_text())
    if f"{under}answers.json" in there:
        m.state["answers"] = "already in from an earlier run"
        return None
    now, again = datetime.now(UTC), []
    if m.real and now >= begins(m.day):
        raise TimeoutError("the first day forecast has begun")
    for seat, sub in snowask.SEATS.items():
        a = A.setdefault(sub, {"tries": 0})
        if a.get("ok") or a.get("lost"):
            continue
        if a["tries"]:
            r = snowask.reply(seat, datetime.fromisoformat(a["at"]))
            try:
                if r is None:
                    raise ValueError("no hand-back")
                a |= {"ok": True, "handed_back": r["at"], "sha256": r["sha256"], "text": r["text"], **snowask.parse(r["text"], str(m.day), Q)}
                continue
            except ValueError as exc:
                a["why"] = [*a.get("why", []), str(exc)[:200]]
                if a["tries"] >= 2:
                    a["lost"] = True
                    continue
        again.append(seat)
    if again:
        for seat in again:
            A[snowask.SEATS[seat]] |= {"tries": A[snowask.SEATS[seat]]["tries"] + 1, "at": now.isoformat()}
        snowask.open_for(HOME, f"{m.day:%Y%m%d}")
        return {"do": "spawn", "spawn": [{"seat": s, "prompt": f"out/snow/{m.day:%Y%m%d}/{snowask.SEATS[s]}/page.md"} for s in again]}
    if not A["words"].get("ok"):
        raise LookupError("no usable answer from the forecaster the verdict is on: " + "; ".join(A["words"]["why"]))
    b = json.dumps({"morning": str(m.day), "saved": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}", "model": "claude-opus-5-6",
                    **{k: {x: v.get(x) for x in ("answers", "remembered", "handed_back", "sha256", "text", "tries")} if v.get("ok") else {"lost": v["why"]} for k, v in A.items()}}, indent=1).encode()
    if m.real and datetime.now(UTC) >= begins(m.day):
        raise TimeoutError("the first day forecast has begun")
    add_new({f"{under}answers.json": b}, f"Snow trial {m.day}: the answers")
    m.state["answers"] = "both answered" if A["pictures"].get("ok") else "the one with pictures gave no usable answer"
    return None


NEEDS = {"start": "freeze", "evidence": "start", "pages": "evidence", "ask": "pages"}     # a step whose footing failed isn't tried
STEPS = [("freeze", freeze), ("start", start), ("evidence", evidence), ("pages", pages), ("ask", ask), ("canada", save_canada)]


def closing(m: Morning) -> str:
    bad = [f"{k} failed ({v})" for k, v in m.state["done"].items() if v != "ok"]
    c = m.state.get("canada")
    bad += [f"{k} not read ({v['why']})" for k, v in m.state.get("sources", {}).items()]
    n = m.state.get("doubt")
    asked = "" if n is None else f"{n} airport days in doubt; {m.state.get('answers', 'no answers')}; "
    return f"Snow trial {m.day}{'' if m.real else ' (practice)'}: {asked}Canadian ensemble {'not saved' if c is None else f'{c:.0%} saved'}{'; ' + '; '.join(bad) if bad else ''}."


def log(m: Morning) -> dict | None:
    d = {"day": str(m.day), "run": m.run, "practice": not m.real, "closing": closing(m), "done": m.state["done"], "finished": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"}
    snowbranch.add({f"log/{m.day:%Y%m%d}-{m.run}.json": json.dumps(d, indent=1).encode()}, d["closing"][:200], which="log_branch")
    return None


STEPS.append(("log", log))


def advance(m: Morning) -> dict:
    for name, step in STEPS:
        if name in m.state["done"]:
            continue
        if m.state["done"].get(NEEDS.get(name), "ok") != "ok":
            m.state["done"][name] = f"not tried: {NEEDS[name]} failed"
            continue
        if name not in ("canada", "log") and m.day > date.fromisoformat(str(cfg()["last"])):
            continue                             # after the last morning only the Canadian ensemble is saved
        try:
            say = step(m)
        except Exception as exc:                 # one failed step never stops the ones after it
            traceback.print_exc(file=sys.stderr)
            n = m.state["tries"][name] = m.state["tries"].get(name, 0) + 1
            if n >= 2 or isinstance(exc, (TimeoutError, LookupError)):
                m.state["done"][name] = f"{type(exc).__name__}: {exc}"[:200]
            m.keep()
            return {"do": "again", "note": f"{name} failed, try {n}"}
        if say is None:
            m.state["done"][name] = "ok"
            say = {"do": "again", "note": f"{name} done"}
        m.keep()
        return say
    return {"do": "done", "closing": closing(m)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.snowtrial")
    ap.add_argument("what", choices=["next"])
    ap.add_argument("--run", required=True)
    ap.add_argument("--day", type=date.fromisoformat, default=None)
    a = ap.parse_args(argv)
    print(json.dumps(advance(Morning(a.day or today(), a.run))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
