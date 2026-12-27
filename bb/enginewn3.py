"""The engine's second version, which also reads WeatherNext 3, run silently each morning (ops/prereg/engine-wn3-live.md). Nothing the desk says reads it.

    uv run --frozen --with scikit-learn==1.10.0 python -m bb.enginewn3 morning     after bb.enginerun morning: its numbers for the scored towns -> second/<day>
    ... python -m bb.enginewn3 score                                               it beside the engine, on settled mornings, and the pass mark

The recipe is the one that passed on past mornings (data/town/engine_wn3.py), taught on the engine's own lessons with WeatherNext 3's columns beside
them. It speaks for the towns the engine is scored in, from the inputs the engine saved that morning, and bb.enginerun settles both together. Where
WeatherNext 3 is late, missing or odd it says what the engine said, as it would have to if it were live.
"""

from __future__ import annotations

import io
import json
import math
import sys
import time
from datetime import UTC, date, datetime

import numpy as np

from bb import config, engine, enginestore, towntemp
from bb import enginerun as E

KINDS, TEMPS = E.KINDS, E.TEMPS


def recipe():
    """The town test's scoring module and the WeatherNext test's, as they stand."""
    _, Q = E.recipe()
    import engine_wn3 as V
    return Q, V


# ----- WeatherNext 3's columns ---------------------------------------------------------------------------------------------------
class Saved:
    """Every saved morning of WeatherNext 3, by its date: the past ones (two files each) and the live ones."""

    def __init__(self, files: dict[str, bytes]):
        self.of: dict = {}
        for n, b in files.items():
            d = datetime.strptime(n.split("/")[-1][:8], "%Y%m%d").toordinal()
            self.of.setdefault(d, []).append(np.load(io.BytesIO(b)))

    def __contains__(self, day: int) -> bool:
        return day in self.of

    def columns(self, V, kind: str, day: np.ndarray, days: np.ndarray, town: np.ndarray) -> dict:
        """The new inputs, a value a row; unknown where a morning or a number of days ahead isn't there."""
        wet = kind not in TEMPS
        out = {c: np.full(len(day), np.nan) for c in V.WN3[wet]}
        for a in np.unique(day):
            for d in np.unique(days[k := np.flatnonzero(day == a)]):
                z = next((z for z in self.of.get(int(a), ()) if f"high_p50_{d}" in z.files), None)
                if z is not None:
                    r = k[days[k] == d]
                    for c, v in V.wn3_of(z, wet, kind, int(d)).items():
                        out[c][r] = v[town[r]]
        return out


def towns_of(T: dict, first_live: int, teach: list[int], lat: np.ndarray) -> np.ndarray:
    """Each lesson's town in bb.towntemp's list. The past mornings hold that number; the live ones hold a place among the towns that teach."""
    live = T["day"] >= first_live
    out = T["place"].astype(int)
    out[live] = np.array(teach)[out[live]]
    if np.nanmax(np.abs(T["X"]["lat"] - lat[out]), initial=0) > .01:
        raise ValueError("the lessons' towns aren't the ones WeatherNext 3 was read at")
    return out


def odd(kind: str, T: dict, new: dict) -> str | None:
    """WeatherNext 3 against the Blend, averaged over a morning, somewhere it never was in the lessons: a changed unit, say. By the engine's own limits."""
    a, b = ("wn_mean", "blend_water") if kind not in TEMPS else ("wn_50", "blend_07_50")

    def gist(X, k):
        x, y = np.nanmean(X[a][k]), np.nanmean(X[b][k])
        return x - y if kind in TEMPS else math.log((x + 1e-3) / (y + 1e-3))
    for d in np.unique(new["days"]):
        rows = np.flatnonzero((T["days"] == d) & ~np.isnan(T["X"][a]) & ~np.isnan(T["X"][b]))
        now = np.flatnonzero((new["days"] == d) & ~np.isnan(new["X"][a]) & ~np.isnan(new["X"][b]))
        if not len(rows) or not len(now):
            continue
        was = [gist(T["X"], rows[T["day"][rows] == q]) for q in np.unique(T["day"][rows])]
        v, r = gist(new["X"], now), E.room(kind, a)
        if not min(was) - r <= v <= max(was) + r:
            return f"WeatherNext 3's numbers look wrong ({kind}, {d} days ahead)"
    return None


# ----- the morning -----------------------------------------------------------------------------------------------------------------
def says(Q, V, kind: str, T: dict, new: dict, day: int) -> np.ndarray:
    """bb.enginerun.says with the methods that read the new columns; without any it gives the engine's own numbers (bb/tests/test_enginewn3.py)."""
    wet, n, m = kind not in TEMPS, len(T["y"]), len(new["days"])
    X = {c: np.concatenate([T["X"][c], new["X"].get(c, np.full(m, np.nan))]) for c in T["X"]}
    one = {"X": X, "y": np.concatenate([T["y"], np.full(m, np.nan)]), "days": np.concatenate([T["days"], new["days"]]), "place": np.full(n + m, "any"), "line": {"rain": .01, "heavy": .25}.get(kind)}
    C = V.columns(one, kind, False)
    Q.R.airports = lambda t: Q.with_ground(t, C)
    ok = ~np.isnan(T["y"]) & ~np.isnan(T["X"]["blend_new" if wet else "blend_07_50"]) & (T["day"] < day - E.cfg()["run"]["gap_days"])
    if kind == "low":
        ok &= T["cap"] > T["X"]["blend_07_90"] + 1
    return V.says(one, C, np.flatnonzero(ok), np.arange(n, n + m), wet)


def speak(Q, V, B: dict, z: dict, W: Saved, teach: list[int], score: list[int], first_live: int) -> tuple[dict, dict]:
    """({kind: its numbers in the scored towns}, {kind: why it only repeats the engine})."""
    day, lat = int(z["day"][0]), np.array([p["lat"] for p in towntemp.places()])
    out, why = {}, {}
    for kind in KINDS:
        code = z[f"{kind}_code"].astype(float)
        out[kind] = code.copy()
        if day not in W:
            why[kind] = "WeatherNext 3 wasn't saved in time"
            continue
        ahead = z[f"{kind}_ahead"].astype(int)
        X = {c: z[f"{kind}_X"][i].astype(float) for i, c in enumerate(z[f"{kind}_cols"].tolist())}
        new = {"days": ahead, "X": X | W.columns(V, kind, np.full(len(ahead), day), ahead, np.array(score)[z[f"{kind}_at"]])}
        T = B[kind]
        T = T | {"X": T["X"] | W.columns(V, kind, T["day"], T["days"], towns_of(T, first_live, teach, lat))}
        if w := odd(kind, T, new):
            why[kind] = w
            continue
        one = lambda v: v if v.ndim == 1 else v[:, 1]                      # noqa: E731
        ok = np.flatnonzero(~np.isnan(one(code)) & ~np.isnan(new["X"][V.WN3[kind not in TEMPS][0]]))
        if len(ok):
            v = says(Q, V, kind, T, {"days": ahead[ok], "X": {c: x[ok] for c, x in new["X"].items()}}, day)
            mid = X["blend_07_50"][ok] if kind in TEMPS else np.zeros(len(ok))
            good = np.array([E.sane(kind, a, b) is None for a, b in zip(v, mid)])
            out[kind][ok[good]] = v[good]
    return out, why


def morning(now: datetime | None = None, save: bool = True) -> str:
    now, t0 = now or datetime.now(UTC), time.monotonic()
    s, w = E.lessons(), enginestore.Store(branch=config.load("wn3history")["branch"])
    tip, name = s.tip(whole=True), f"{now:%Y%m%d}.npz.xz"
    names = s.names("", tip) if tip else []
    mark_ = lambda a: {f"second/{now:%Y%m%d}-{'without' if a['why'] else 'with'}.json": json.dumps(a).encode()}      # noqa: E731
    if f"second/{name}" in names:
        if not enginestore.Store().names(f"second/{now:%Y%m%d}-"):                         # the numbers went out and their mark didn't
            enginestore.Store().add(mark_(json.loads(str(E.unpack(s.read([f"second/{name}"], tip)[f"second/{name}"])["about"]))), f"The second version ran, {now:%d %b %Y}")
        return "already saved; a saved morning is never changed"
    if f"scored/{name}" not in names:
        return "nothing to do: the engine saved no morning today"
    E.threads()
    Q, V = recipe()
    wt = w.tip(whole=True)
    W = Saved(w.read([n for n in w.names("", wt) if n.endswith(".npz")], wt))
    B = E.learn(s.read([n for n in names if n.startswith(("base/", "rows/", "taught/"))], tip))
    first_live = date.fromisoformat(str(config.load("wn3history")["daily"]["from_day"])).toordinal()
    out, why = speak(Q, V, B, E.unpack(s.read([f"scored/{name}"], tip)[f"scored/{name}"]), W, *E.shares(), first_live)
    made = f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"
    b = E.pack({f"{k}_said_wn3": np.round(v, 3).astype("f4") for k, v in out.items()} | {"about": np.array(json.dumps({"made": made, "why": why}))})
    if save:
        s.add({f"second/{name}": b}, f"The second version's morning of {now:%d %b %Y}")
        enginestore.Store().add(mark_({"made": made, "why": why}), f"The second version ran, {now:%d %b %Y}")
    else:
        (E.WORK / "kept/second").mkdir(parents=True, exist_ok=True)
        (E.WORK / "kept/second" / name).write_bytes(b)
    return f"{'saved' if save else 'made, not saved'} {made}, {sum(len(v) for v in out.values())} numbers, {time.monotonic() - t0:.0f} s" + (f"; repeats the engine: {why}" if why else "")


# ----- the score ----------------------------------------------------------------------------------------------------------------------
def passmark(marks: dict[str, bytes], about: dict[date, dict], today: date) -> dict:
    """{"rain" and "temps": {mornings, due, silent, than_code, than_blend, than_today, passes}, "left_out"}. A morning counts from the first that WeatherNext 3
    reached in time; after that one it missed counts too, with the engine's own numbers. Every date since is walked, so one with nothing at all is listed.
    passes: None while too few mornings are in."""
    c, per, left = E.cfg()["second"], {}, {}
    on_time = lambda d: engine._t(about[d]["made"]) <= E._local(datetime(d.year, d.month, d.day, 12, tzinfo=UTC), c["saved_by"])      # noqa: E731
    start = min((d for d, a in about.items() if not a["why"] and on_time(d)), default=None)
    of = {datetime.strptime(n[7:15], "%Y%m%d").date(): b for n, b in marks.items()}
    every, silent = E.due(start, marks, today) if start else [], {"rain": [], "temps": []}
    for d in every:
        if d not in about or not on_time(d) or d not in of:
            left[str(d)] = "no second version that morning" if d not in about else "saved late" if not on_time(d) else "not scored yet"
            continue
        z = E.unpack(of[d])
        for name, kinds in (("rain", ("rain",)), ("temps", TEMPS)):
            t: dict = {}
            for q in z:
                m = json.loads(str(z[q])) if any(q.startswith(f"{k}_marks_") for k in kinds) else {}
                for k, v in m.items() if "wn3" in m else ():
                    t[k] = t.get(k, 0) + v
            if t.get("n"):
                per.setdefault(name, {})[d] = t
            else:
                silent[name].append(str(d))
    out: dict = {"left_out": left}
    for name in ("rain", "temps"):
        D = per.get(name, {})
        S = {k: sum(t[k] for t in D.values()) for k in ("n", "wn3", "code", "blend", "now", *(("wn3_off", "code_off", "blend_mid_off") if name == "temps" else ()))}
        r = {"mornings": len(D), "passes": None, "due": len(every), "silent": silent[name]}
        if D:
            less = lambda a, b, S=S: round(100 * (1 - S[a] / S[b]), 1) if S[b] else None        # noqa: E731
            r |= {"forecasts": S["n"], "than_code": less("wn3", "code"), "than_blend": less("wn3", "blend"), "than_today": less("wn3", "now")}
            r |= {f"{k}_f": round(S[f"{k}_off"] / S["n"], 2) for k in ("wn3", "code", "blend_mid")} if name == "temps" else {}
            if len(D) >= c[name]["least"]:
                r["passes"] = S["wn3"] <= (1 - c[name]["less_pct"] / 100) * S["code"]
        out[name] = r
    return out


def abouts(s, tip: str | None) -> dict[date, dict]:
    return {datetime.strptime(n[7:15], "%Y%m%d").date(): json.loads(str(E.unpack(b)["about"])) for n, b in s.read(s.names("second/", tip) if tip else [], tip).items()}


def mark(now: datetime) -> dict:
    """`passmark` from the engine's own lessons."""
    s = E.lessons()
    tip = s.tip(whole=True)
    return passmark(s.read(s.names("taught/", tip) if tip else [], tip), abouts(s, tip), now.date())


def score(now: datetime | None = None) -> str:
    now, s = now or datetime.now(UTC), E.lessons()
    about, r, c = abouts(s, s.tip(whole=True)), mark(now), E.cfg()["second"]
    out = [f"The second version, with WeatherNext 3, beside the engine: {len(about)} mornings made."]
    for k, name in (("temps", "Highs and lows"), ("rain", "Any rain")):
        x = r[k]
        if not x["mornings"]:
            out.append(f"- {name}: no scored mornings yet, of {x['due']}.")
            continue
        out.append(f"- {name}: {'too early to say' if x['passes'] is None else 'PASSES' if x['passes'] else 'DOES NOT PASS'} (the mark: {c[k]['less_pct']}% on the engine over {c[k]['least']} mornings). "
                   f"{x['than_code']:+.1f}% on the engine, {x['than_blend']:+.1f}% on the Blend, {x['than_today']:+.1f}% on Bluebird's rules; {x['mornings']} of {x['due']} mornings, {x['forecasts']} forecasts."
                   + (f" Off by {x['wn3_f']} °F, the engine by {x['code_f']}, the newest Blend by {x['blend_mid_f']}." if k == "temps" else "")
                   + (f" The engine itself was silent on {', '.join(x['silent'])}." if x["silent"] else ""))
        out += [v] if (v := E.told("second", k)) else []
    return "\n".join(out + [f"- Left out: {d}, {w}." for d, w in r["left_out"].items()] + [f"- {d}: repeated the engine. {'; '.join(sorted(set(a['why'].values())))}" for d, a in sorted(about.items()) if a["why"]])


def main(argv: list[str]) -> int:
    if argv[:1] == ["morning"]:
        print(morning(save="--dry" not in argv))
    elif argv[:1] == ["score"]:
        print(score())
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
