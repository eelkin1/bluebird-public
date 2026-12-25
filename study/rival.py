"""The rival the forecasters must beat: ordinary trained code that reads the same numbers.
It learns from all sixty airports, and as a live system would (`past_only`): it is trained afresh for every week, on earlier mornings alone, and only
those whose last outcome was in before that week's first page was cut. A second version (`past_only=False`) may also learn from later weeks, two-week block by
two-week block with a week kept clear on both sides; no live system could, so it is a clue and a check, never a verdict.
Two methods are averaged: a regression (for highs and lows with an allowance of its own for each airport, which helped on the first study's
mornings and hurt for rain), and scikit-learn's boosted trees."""
import io
import lzma
from datetime import date

import numpy as np
from figures import GROUPS, HUMAN, REPORTS, WATER, window
from lib import CFG, DATA, when
from outcomes import airport, happened

LATER = ("blend_13", "blend_19")                 # the Blend's later runs: rivals of their own, never something to learn from
QS = (10, 50, 90)


def load(kind) -> dict:
    z = np.load(io.BytesIO(lzma.decompress((DATA / "table" / f"{kind}.npz.xz").read_bytes())))
    T = {"X": {c: z["X"][i].astype(float) for i, c in enumerate(z["cols"].tolist())}, "stamp": z["stamp"], "place": z["place"], "days": z["days"].astype(int)}
    y = np.full(len(T["days"]), np.nan)
    for i, (s, p, d) in enumerate(zip(T["stamp"].tolist(), T["place"].tolist(), T["days"].tolist())):
        a, b, _ = window(kind, when(s).replace(hour=0, minute=0), d)
        v = happened(kind, airport(p), a, b)
        y[i] = np.nan if v is None else v
    T["line"] = {"rain": .01, "heavy": .25}.get(kind)
    T["y"], T["day"] = y, np.array([date(int(s[:4]), int(s[4:6]), int(s[6:8])).toordinal() for s in T["stamp"].tolist()])
    return T


def columns(T, human, reports, groups=()) -> list[str]:
    drop = (() if human else HUMAN) + (() if reports else (*REPORTS, "recent_miss"))
    return [c for c in T["X"] if c not in drop and not any(w in c for w in LATER) and not any(c.startswith(g) and g not in groups for g in GROUPS)]


def kept(kind) -> tuple:
    """The groups of new numbers that earned their place on the development mornings (develop.py)."""
    return tuple(CFG["rival"]["kept"]["rain" if kind in WATER else "temps"])


def logit(p):
    p = np.clip(p, .005, .995)
    return np.log(p / (1 - p))


def logistic(X, y, w=1.0):
    b = np.zeros(X.shape[1])
    for _ in range(40):
        m = 1 / (1 + np.exp(-np.clip(X @ b, -30, 30)))
        step = np.linalg.solve((X * (m * (1 - m))[:, None]).T @ X + w * np.eye(X.shape[1]), X.T @ (y - m) - w * b)
        b += step
        if abs(step).max() < 1e-7:
            break
    return b


def airports(T):
    """One column per airport: with the regression's penalty, each airport's own steady error is learned only as far as its record supports."""
    return (T["place"][:, None] == np.unique(T["place"])[None]).astype(float)


def rain_line(T, C, tr, te):
    """A regression on the sources' own chances and amounts, one for each number of days ahead."""
    X, out = T["X"], np.full(len(te), np.nan)
    base = X["blend_new"]
    use = [c for c in ("blend_new", "blend_any", "gefs_wet", "ec_wet", "gefs_tenth", "ec_tenth", "gefs_quarter", "ec_quarter", "gefs_prev_wet", "nws") if c in C]
    amt = [c for c in ("gfs", "hrrr", "blend_water", "gefs_mean", "ec_mean", "aifs") if c in C]
    move = [c for c in ("tr_blend1", "tr_blend2") if c in C]
    F = np.column_stack([np.ones(len(base)), *[logit(np.where(np.isnan(X[c]), base, X[c])) for c in use], *[np.sqrt(np.maximum(np.nan_to_num(X[c]), 0)) for c in amt], *[np.nan_to_num(X[c]) for c in move], X["season_s"], X["season_c"]])
    F = np.nan_to_num(F)
    for d in np.unique(T["days"]):
        a, b = tr[T["days"][tr] == d], T["days"][te] == d
        if len(a) > 300 and b.any():
            out[b] = 1 / (1 + np.exp(-F[te[b]] @ logistic(F[a], (T["y"][a] >= T["line"]).astype(float), 3.0)))
    return out


def rain_trees(T, C, tr, te):
    from sklearn.ensemble import HistGradientBoostingClassifier
    F = np.column_stack([T["X"][c] for c in C])
    m = HistGradientBoostingClassifier(learning_rate=.05, max_iter=160, max_leaf_nodes=12, min_samples_leaf=150, l2_regularization=5, max_features=.5, early_stopping=False, random_state=1)
    return m.fit(F[tr], T["y"][tr] >= T["line"]).predict_proba(F[te])[:, 1]


def temp_parts(T, C):
    """Everything as a distance from the Blend's middle number."""
    X, mid = T["X"], T["X"]["blend_07_50"]
    near = [c for c in ("gefs_10", "gefs_50", "gefs_90", "ec_10", "ec_50", "ec_90", "gefs_prev_50", "nws", "blend_mid_new", "gfs", "hrrr", "blend_07_10", "blend_07_90", "blend_07_mean", "now_t", "aifs") if c in C]
    return mid, {c: X[c] - mid for c in near}, [c for c in C if c not in near and c != "blend_07_50"]


def temp_line(T, C, tr, te):
    """A regression for the middle, then the spread of what it missed by, scaled with the Blend's own spread."""
    mid, D, _ = temp_parts(T, C)
    use = [c for c in ("gefs_50", "ec_50", "nws", "blend_mid_new", "gfs", "hrrr", "blend_07_10", "blend_07_90", "aifs") if c in D]
    move = [c for c in ("tr_blend1", "tr_gfs1", "tr_hrrr1") if c in C]
    F = np.column_stack([np.ones(len(mid)), *[np.nan_to_num(D[c]) for c in use], *[np.nan_to_num(T["X"][c]) for c in move], np.nan_to_num(T["X"]["recent_miss"]) if "recent_miss" in C else np.zeros(len(mid)), T["X"]["season_s"], T["X"]["season_c"], airports(T)])
    wide = np.maximum(T["X"]["blend_07_90"] - T["X"]["blend_07_10"], 2.0) ** .7
    out = np.full((len(te), 3), np.nan)
    for d in np.unique(T["days"]):
        a, b = tr[T["days"][tr] == d], T["days"][te] == d
        if len(a) > 300 and b.any():
            w = np.linalg.solve(F[a].T @ F[a] + 20 * np.eye(F.shape[1]), F[a].T @ (T["y"][a] - mid[a]))
            q = np.quantile((T["y"][a] - mid[a] - F[a] @ w) / wide[a], [k / 100 for k in QS])
            out[b] = (mid[te[b]] + F[te[b]] @ w)[:, None] + wide[te[b]][:, None] * q
    return out


def temp_trees(T, C, tr, te):
    from sklearn.ensemble import HistGradientBoostingRegressor
    mid, D, rest = temp_parts(T, C)
    F = np.column_stack([*D.values(), *[T["X"][c] for c in rest], mid])
    return mid[te][:, None] + np.column_stack([HistGradientBoostingRegressor(loss="quantile", quantile=q / 100, learning_rate=.06, max_iter=110, max_leaf_nodes=10, min_samples_leaf=150, l2_regularization=5, max_features=.5, early_stopping=False, random_state=1)
                                              .fit(F[tr], T["y"][tr] - mid[tr]).predict(F[te]) for q in QS])


def folds(T, days, past_only=False):
    """(training rows, test rows) for each block of the days asked about: a week at a time when only the past may be learned from, else two weeks."""
    ok, L = ~np.isnan(T["y"]) & ~np.isnan(T["X"].get("blend_07_50", T["X"].get("blend_new"))), CFG["rival"]["past_block_days" if past_only else "block_days"]
    first = min(days)
    for k in sorted({(d - first) // L for d in days}):
        a, b = first + k * L, first + (k + 1) * L
        te = np.flatnonzero((T["day"] >= a) & (T["day"] < b))
        gap = CFG["rival"]["past_gap_days" if past_only else "gap_days"]
        tr = np.flatnonzero(ok & ((T["day"] < a - gap) if past_only else ((T["day"] < a - gap) | (T["day"] >= b + gap))))
        if len(te) and len(np.unique(T["day"][tr])) >= CFG["rival"]["least_days"]:
            yield tr, te


def predict(T, kind, days, human=True, reports=True, past_only=False, groups=()) -> dict:
    """{(stamp, place, days ahead): the code's chance, or its 10, 50 and 90% points}, with each method beside the average."""
    C, out = columns(T, human, reports, groups), {}
    for tr, te in folds(T, days, past_only):
        line, trees = ((rain_line, rain_trees) if kind in WATER else (temp_line, temp_trees))
        A, B = line(T, C, tr, te), trees(T, C, tr, te)
        for i, a, b in zip(te, A, B):
            k = (str(T["stamp"][i]), str(T["place"][i]), int(T["days"][i]))
            out[k] = {"code": (a + b) / 2, "code_line": a, "code_trees": b} if kind in WATER else {n: np.sort(v) for n, v in (("code", (a + b) / 2), ("code_line", a), ("code_trees", b))}
    return out
