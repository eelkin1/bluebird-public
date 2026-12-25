"""Chooses what the trained code reads, on the development mornings alone (settings.yaml, stage 0). The mornings of the real test are never opened here.
    STUDY_DATA=... uv run --frozen --with scikit-learn==1.10.0 python study/develop.py

The rule, written before the first run of this program:
- Every test is walk-forward: trained afresh each week on development mornings more than five days back, at least 20 of them, and scored on all sixty airports, one to four days ahead.
- Rain (0.01 in and 0.25 in) and temperatures (highs and lows) choose separately. A group's gain is the average of the two gains, each in percent of the miss without the group.
- Each group of new numbers is added alone to the present code. It is kept if it gains, and gains in at least 90 of 100 redraws of whole weeks.
- The kept groups are then used together. Any one of them that the rest does better without is taken out, worst first, until none is.
- What is left must beat the present code in 90 of 100 redraws, or the present code stays."""
import concurrent.futures as cf
import os
import sys

import numpy as np
import rival
from figures import GROUPS, WATER
from grade import QS
from lib import DATA, plan, write

FAMILY = {"rain": ("rain", "heavy"), "temps": ("high", "low")}


def score(job):
    """{(morning's day number, airport, days ahead): the code's miss}."""
    kind, groups = job
    assert {m["kind"] for m in plan()["mornings"] if m["stamp"] in set(rival.load(kind)["stamp"].tolist())} == {"practice"}, "only development mornings may be here"
    T = rival.load(kind)
    P, out = rival.predict(T, kind, sorted(set(T["day"].tolist())), past_only=True, groups=groups), {}
    for i, k in enumerate(zip(T["stamp"].tolist(), T["place"].tolist(), T["days"].tolist())):
        y = T["y"][i]
        if k not in P or np.isnan(y) or k[2] < 1:
            continue
        p = P[k]["code"]
        out[int(T["day"][i]), k[1], k[2]] = float((p - (y >= T["line"])) ** 2) if kind in WATER else float(2 * np.mean([max(q * (y - v), (q - 1) * (y - v)) for q, v in zip(QS, p)]))
    return job, {k: v for k, v in out.items() if v == v}


def gain(S, kinds, new, old) -> tuple[float, float, list[float]]:
    """(average gain in percent, share of redraws of whole weeks in which it gains, the gain for each kind)."""
    rng, parts = np.random.default_rng(20261226), []
    days = sorted({k[0] for kind in kinds for k in S[kind, old]})
    weeks = {d: (d - days[0]) // 7 for d in days}
    n = max(weeks.values()) + 1
    draw = rng.integers(0, n, (4000, n))
    for kind in kinds:
        W = np.zeros((n, 2))
        for k in S[kind, old].keys() & S[kind, new].keys():
            W[weeks[k[0]]] += (S[kind, old][k] - S[kind, new][k], S[kind, old][k])
        B = W[draw].sum(1)
        parts.append((100 * W[:, 0].sum() / W[:, 1].sum(), 100 * B[:, 0] / B[:, 1]))
    return float(np.mean([p[0] for p in parts])), float(np.mean(np.mean([p[1] for p in parts], 0) > 0)), [round(p[0], 2) for p in parts]


def main():
    os.environ["OMP_NUM_THREADS"] = "1"
    S, log = {}, []
    with cf.ProcessPoolExecutor(min(4, os.cpu_count() or 2)) as ex:
        def run(sets):
            todo = [(k, g) for fam, g in sets for k in FAMILY[fam] if (k, g) not in S]
            S.update(ex.map(score, todo))

        def say(fam, name, new, old):
            g, sure, each = gain(S, FAMILY[fam], new, old)
            log.append({"about": fam, "test": name, "new": new, "old": old, "gain": round(g, 2), "sure": round(sure, 3), "each": dict(zip(FAMILY[fam], each))})
            print(f"{fam:6}{name:34}{g:+6.2f}%  better in {sure:.0%} of redraws  {log[-1]['each']}", flush=True)
            return g, sure
        run([(fam, g) for fam in FAMILY for g in ((), *((x,) for x in GROUPS), tuple(GROUPS))])
        keep = {}
        for fam in FAMILY:
            keep[fam] = tuple(g for g in GROUPS if (r := say(fam, f"add {g}", (g,), ()))[0] > 0 and r[1] >= .9)
            say(fam, "add all five", tuple(GROUPS), ())
        for fam in FAMILY:
            while len(keep[fam]) > 1:
                less = [tuple(x for x in keep[fam] if x != g) for g in keep[fam]]
                run([(fam, g) for g in (keep[fam], *less)])
                r = {g: say(fam, f"leave out {(set(keep[fam]) - set(g)).pop()}", g, keep[fam])[0] for g in less}
                best = max(r, key=r.get)
                if r[best] <= 0:
                    break
                keep[fam] = best
            if keep[fam]:
                run([(fam, keep[fam])])
                if say(fam, "all that is kept, " + " ".join(keep[fam]), keep[fam], ())[1] < .9:
                    keep[fam] = ()
    write(DATA / "develop.json", {"keep": keep, "tests": log})
    print("kept:", keep)


if __name__ == "__main__":
    sys.exit(main())
