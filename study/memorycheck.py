"""Do the models remember the study's own days? Each is asked for the high of 200 of its place-days with no weather data at all."""
import json
import random
import urllib.request
from datetime import date, datetime, timedelta

import answers
import ask
import numpy as np
from lib import CFG, DATA, read, write

SYSTEM = "You are asked what you remember. You have no tools. Answer with one JSON object and nothing else."
ASK = """For each airport and date, give the day's high temperature in F. If you remember the actual weather of that day, use it. If you don't, give your best guess for the place and time of year.
Answer {"1": 71, "2": 80, ...} with every number from 1 to %d.

"""


def items() -> list[tuple[str, str]]:
    out = set()
    for p in ask.stage_pages(1):
        day = (datetime.strptime(p["stamp"][:8], "%Y%m%d").date() + timedelta(days=1)).isoformat()
        out |= {(s, day) for s in answers.key(p["id"])["places"]}
    return random.Random(CFG["seed"]).sample(sorted(out), min(200, len(out)))


def run():
    I = items()
    body = ASK % len(I) + "\n".join(f"{i}. K{p}, {date.fromisoformat(d).day} {date.fromisoformat(d):%B %Y}" for i, (p, d) in enumerate(I, 1))
    for name, model in CFG["models"].items():
        f = DATA / "memory" / f"{name}.json"
        if f.exists():
            continue
        res = next(x for x in reversed(ask.run(SYSTEM, body, model, "low")) if x.get("type") == "result")
        d = ask.read_json(str(res.get("result") or "")) or {}
        try:
            v = [float(d[str(i)]) for i in range(1, len(I) + 1)]
        except (KeyError, TypeError, ValueError):
            print(f"  memory check, {name}: no whole answer ({str(res.get('result'))[:120]}). Run this again later.", flush=True)
            continue
        write(f, {"model": model, "highs": v})
        print(f"  memory check, {name}: answered", flush=True)


def rest(v, normal):
    """What is left of v when a straight line on the normal high is taken out. Taking the normal itself from both sides would link two sets of pure guesses."""
    F = np.column_stack([np.ones(len(v)), normal])
    return v - F @ np.linalg.lstsq(F, v, rcond=None)[0]


def score():
    """The link between what each model said and what happened, once the normal high for the place and date is taken out of both."""
    I, seen = items(), {}
    for p in {p for p, _ in I}:
        body = {"sid": "K" + p, "sdate": min(d for _, d in I), "edate": max(d for _, d in I), "elems": [{"name": "maxt"}, {"name": "maxt", "normal": "1"}]}
        r = urllib.request.Request("https://data.rcc-acis.org/StnData", json.dumps(body).encode(), {"Content-Type": "application/json"})
        for d, hi, normal in json.loads(urllib.request.urlopen(r, timeout=60).read())["data"]:
            seen[p, d] = hi, normal
    rng, out = np.random.default_rng(1), {}
    k = [i for i, x in enumerate(I) if x in seen and not {"M", ""} & set(seen[x])]
    hi, normal = (np.array([float(seen[I[i]][j]) for i in k]) for j in (0, 1))
    for name in CFG["models"]:
        f = DATA / "memory" / f"{name}.json"
        if f.exists():
            said, real = rest(np.array(read(f)["highs"])[k], normal), rest(hi, normal)
            c = float(np.corrcoef(said, real)[0, 1])
            out[name] = {"n": len(k), "link": c, "luck": float(np.mean([np.corrcoef(rng.permutation(said), real)[0, 1] >= c for _ in range(4000)]))}
    write(DATA / "memory-score.json", out)
