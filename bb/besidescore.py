"""The table for bb.beside: the upgraded code's miss beside Bluebird's own rules', by the rules in ops/prereg/beside.md."""
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
FAMILIES = {"Rain, 0.01 in or more": ("rain",), "Rain, 0.25 in or more": ("heavy",), "Highs and lows": ("high", "low")}
Q = np.array([.1, .5, .9])
NEED, LEADS = .05, (1, 2, 4)
NY = ZoneInfo("America/New_York")
FIRST, LAST, ENOUGH, BY = date(2026, 12, 25), date(2027, 1, 7), 12, time(7, 0)      # the rules' mornings, and saved by when


def miss(kind: str, said, y: float) -> float:
    """A chance's squared miss, or the average quantile score of the 10, 50 and 90% points in F."""
    if kind in ("high", "low"):
        v = np.asarray(said, float)
        return 2 * float(np.mean((y - v) * (Q - (y < v))))
    return (said - (y >= {"rain": .01, "heavy": .25}[kind] - 1e-9)) ** 2


def gain(rows: list[dict], other: str, mine: str = "code") -> float | None:
    """How much smaller the code's miss (or the town version's) is than another's, on the questions both answered."""
    both = [r for r in rows if r["P"].get(other) is not None and r["P"].get(mine) is not None]
    b = sum(miss(r["kind"], r["P"][other], r["y"]) for r in both)
    return None if not b else 1 - sum(miss(r["kind"], r["P"][mine], r["y"]) for r in both) / b


def spread(rows: list[dict], n: int = 2000) -> tuple[float, float] | None:
    """The 90% range of the gain over Bluebird's rules when whole mornings are redrawn, three in a row at a time."""
    S = sorted({r["stamp"] for r in rows})
    if len(S) < 6:
        return None
    ix, a, b = {s: i for i, s in enumerate(S)}, np.zeros(len(S)), np.zeros(len(S))
    for r in rows:
        a[ix[r["stamp"]]] += miss(r["kind"], r["P"]["code"], r["y"])
        b[ix[r["stamp"]]] += miss(r["kind"], r["P"]["today"], r["y"])
    k = (np.random.default_rng(1).integers(0, len(S), (n, -(-len(S) // 3), 1)) + np.arange(3)) % len(S)
    k = k.reshape(n, -1)[:, :len(S)]
    lo, hi = np.percentile(1 - a[k].sum(1) / b[k].sum(1), [5, 95])
    return float(lo), float(hi)


def passes(rows: list[dict]) -> bool:
    """The bar for one family: 5% better over everything, and better at each number of days ahead."""
    g = gain(rows, "today")
    return g is not None and g >= NEED and all((gain([r for r in rows if r["days"] == d], "today") or 0) > 0 for d in LEADS)


def checks(M: list[dict], now: datetime) -> dict:
    """The rules' conditions on the mornings themselves. A morning lost altogether is one not saved in time."""
    on = {date(int(m["stamp"][:4]), int(m["stamp"][4:6]), int(m["stamp"][6:8])): m for m in M}
    counted = [d for d, m in on.items() if m["counts"] and d >= FIRST]
    end = max([*counted, min(LAST, now.astimezone(NY).date() - timedelta(days=1))])
    due = [FIRST + timedelta(days=i) for i in range((end - FIRST).days + 1)]
    late = [d for d in due if d not in on or not on[d]["counts"] or on[d]["saved"] > datetime.combine(d, BY, NY)]
    waiting = sum(on[d]["waiting"] for d in counted)
    return {"counted": len(counted), "due": len(due), "late": late, "waiting": waiting, "enough": len(counted) >= ENOUGH, "on_time": len(late) <= 1,
            "over": end >= LAST and len(counted) >= ENOUGH and not waiting}


def verdict(rows: list[dict], c: dict) -> list[str]:
    """Every condition in the rules, one by one, and what they add up to for each family that is judged."""
    late = f" (not: {', '.join(f'{d:%-d %b}' for d in c['late'])})" if c["late"] else ""
    out = ["", "## The verdict" if c["over"] else "## The verdict so far (not final)", "",
           f"- **Enough mornings:** {c['counted']} counted, at least {ENOUGH} needed. {'Yes' if c['enough'] else 'Not yet'}.",
           f"- **On time:** {c['due'] - len(c['late'])} of {c['due']} mornings saved by 7:00 am ET{late}; one miss is allowed. {'Yes' if c['on_time'] else 'No'}.",
           f"- **Settled:** {'every question' if not c['waiting'] else f'{c['waiting']:,} questions still waiting'}.", "",
           "| | 5% better than Bluebird's rules, and ahead 1, 2 and 4 days out | ahead of the plain Blend at the cut-off | recommend switching |", "|---|---|---|---|"]
    for name, kinds in FAMILIES.items():
        R = [r for r in rows if r["kind"] in kinds]
        if R and kinds != ("heavy",):
            bar, blend = passes(R), (gain(R, "blend") or 0) > 0
            say = "too early" if not c["over"] else "yes" if bar and blend and c["on_time"] else "no"
            out.append(f"| {name} | {'yes' if bar else 'no'} | {'yes' if blend else 'no'} | {say} |")
    return out + ["", "A pass shows the live copy works as the study's did. It isn't new proof that the code is better: the 5% bar was set knowing that every past fortnight had cleared it. "
                  "A quarter inch of rain isn't judged. The switch is Owner's."]


def text(rows: list[dict], M: list[dict] = (), now: datetime | None = None) -> str:
    rows = [r for r in rows if r["days"] >= 1]
    S = sorted({r["stamp"] for r in rows})
    if not S:
        return "# The upgraded code beside Bluebird's own numbers\n\nNothing has settled yet.\n"
    pc = lambda g: "" if g is None else f"{100 * g:+.1f}%"
    day = lambda s: f"{date(int(s[:4]), int(s[4:6]), int(s[6:8])):%-d %b}"
    out = ["# The upgraded code beside Bluebird's own numbers", "", f"{len(S)} mornings so far ({day(S[0])} to {day(S[-1])}), {len(rows):,} questions settled at 60 airports. Rules: `ops/prereg/beside.md`. The verdict is at the end.", "",
           "How much smaller the code's miss is (plus is better):", "", "| | than Bluebird's rules | 90% range | 1 day ahead | 2 days | 4 days | than the Blend then | than the Blend's 13Z run | clears the bar |", "|---|---|---|---|---|---|---|---|---|"]
    for name, kinds in FAMILIES.items():
        R = [r for r in rows if r["kind"] in kinds]
        if R:
            c, by = spread(R), [pc(gain([r for r in R if r["days"] == d], "today")) for d in LEADS]
            bar = "not judged" if kinds == ("heavy",) else "yes" if passes(R) else "no"
            out.append(f"| {name} | {pc(gain(R, 'today'))} | {'' if c is None else f'{100 * c[0]:+.0f} to {100 * c[1]:+.0f}%'} | {' | '.join(by)} | {pc(gain(R, 'blend'))} | {pc(gain(R, 'later'))} | {bar} |")
    out += ["", "The town version, at airports it never learned from and without their thermometers:", "", "| | than Bluebird's rules | than the Blend then | than the Blend's 13Z run |", "|---|---|---|---|"]
    for name, kinds in FAMILIES.items():
        R = [r for r in rows if r["kind"] in kinds]
        if R:
            out.append(f"| {name} | " + " | ".join(pc(gain(R, o, "town")) for o in ("today", "blend", "later")) + " |")
    out += ["", "Average miss of the middle number, one day ahead, in °F:", "", "| | code | Bluebird's rules | Blend then | Weather Service |", "|---|---|---|---|---|"]
    for kind in ("high", "low"):
        R = [r for r in rows if r["kind"] == kind and r["days"] == 1 and r.get("nws") is not None and None not in (r["P"].get("blend") or [None])]
        if R:
            m = [np.mean([abs(r["y"] - v(r)) for r in R]) for v in (lambda r: r["P"]["code"][1], lambda r: r["P"]["today"][1], lambda r: r["P"]["blend"][1], lambda r: r["nws"])]
            out.append(f"| {kind} | " + " | ".join(f"{x:.1f}" for x in m) + " |")
    if M:
        out += verdict(rows, checks(M, now))
    return "\n".join(out) + "\n"


def write(rows: list[dict], M: list[dict], now: datetime) -> str:
    t, f = text(rows, M, now), ROOT / "reports" / "beside" / "score.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(t, encoding="utf-8")
    return t
