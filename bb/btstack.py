"""    logit p = logit(p_B6) + a + b * z,   z = (x_wn3 - mu) / sd on the training nights

B6 is model B fitted on every winter that has B's inputs (six). (a, b) are MAP (priors N(0, 1.5²),
N(0, 1²)) on the nights that also have x_wn3, with each such night's logit(p_B6) taken from a B6
fitted without that night's winter, so the offset is never in-sample.

`Stacked.predict(X)` takes the matrix of `btfit.inputs("S", iss)` (B's columns, then x_wn3), so it
drops in wherever a btfit.Model predicts.
"""
from __future__ import annotations

import math

import numpy as np

from bb import btfit


def names(iss: str) -> tuple[list[str], list[str]]:
    """(B's inputs, S's inputs) at an issuance; S = B + wn3 (last)."""
    return btfit.inputs("B", iss), btfit.inputs("S", iss)


class Stacked:
    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg

    def fit(self, rows: list[dict], iss: str, c: str) -> "Stacked":
        """`rows`: every winter's rows at this issuance (x_wn3_<c> None where WN3 is absent)."""
        b_names, s_names = names(iss)
        b_rows = btfit.usable(rows, b_names, c)
        y = lambda rs: np.array([r[f"y_{c}"] for r in rs])
        self.base = btfit.Model(self.cfg).fit(btfit.matrix(b_rows, b_names, c), y(b_rows))
        w_rows = btfit.usable(rows, s_names, c)
        if not w_rows:
            raise ValueError("no training night has x_wn3")
        off = np.empty(len(w_rows))
        for v in sorted({r["winter"] for r in w_rows}):
            m = btfit.Model(self.cfg).fit(*(lambda tr: (btfit.matrix(tr, b_names, c), y(tr)))(
                [r for r in b_rows if r["winter"] != v]))
            idx = [i for i, r in enumerate(w_rows) if r["winter"] == v]
            off[idx] = m.logit(btfit.matrix([w_rows[i] for i in idx], b_names, c))
        x = np.array([r[f"x_wn3_{c}"] for r in w_rows], float)
        self.mu, self.sd = float(x.mean()), float(x.std()) or 1.0
        f = (self.cfg or btfit._cfg())["fit"]
        X = np.column_stack([np.ones(len(x)), (x - self.mu) / self.sd])
        self.a, self.b = btfit.fit_map(X, y(w_rows), np.array([f["prior_sd"]["intercept"], f["prior_sd"]["slope"]]),
                                       f["max_iter"], f["tol"], offset=off)
        self.n_base, self.n_wn3 = len(b_rows), len(w_rows)
        return self

    def logit(self, X: np.ndarray) -> np.ndarray:
        X = np.asarray(X, float)
        return self.base.logit(X[:, :-1]) + self.a + self.b * (X[:, -1] - self.mu) / self.sd

    def predict(self, X: np.ndarray) -> np.ndarray:
        return 1 / (1 + np.exp(-self.logit(X)))

    def as_dict(self) -> dict:
        return {"a": round(float(self.a), 6), "b": round(float(self.b), 6), "wn3_mean": round(self.mu, 6),
                "wn3_sd": round(self.sd, 6), "base_nights": self.n_base, "wn3_nights": self.n_wn3}


def lowo_models(rows: list[dict], iss: str, c: str, cfg: dict | None = None) -> dict[int, Stacked]:
    """One S per WN3 winter, fitted with that winter left out of everything (B6 included)."""
    _, s_names = names(iss)
    winters = sorted({r["winter"] for r in btfit.usable(rows, s_names, c)})
    return {w: Stacked(cfg).fit([r for r in rows if r["winter"] != w], iss, c) for w in winters}


def fit(variant: str, rows: list[dict], iss: str, c: str, cfg: dict | None = None):
    """The live/full fit for any night-1 variant: S is stacked, the rest a plain btfit.Model."""
    if variant == "S":
        return Stacked(cfg).fit(rows, iss, c)
    n = btfit.inputs(variant, iss)
    tr = btfit.usable(rows, n, c)
    return btfit.Model(cfg).fit(btfit.matrix(tr, n, c), np.array([r[f"y_{c}"] for r in tr]))


def lowo_variant_models(variant: str, rows: list[dict], iss: str, c: str, cfg: dict | None = None) -> dict:
    """{winter: model} for any variant (S via lowo_models; others btfit.lowo_models on usable rows)."""
    if variant == "S":
        return lowo_models(rows, iss, c, cfg)
    n = btfit.inputs(variant, iss)
    return btfit.lowo_models(btfit.usable(rows, n, c), n, c, cfg)


# ----- the A2 test -------------------------------------------------------------------------
def _lowo_pair(rows: list[dict], keep: set[str], iss: str, c: str, cfg) -> tuple[dict, dict, dict]:
    """S and B6 predictions on the `keep` nights, each test winter left out of both."""
    b_names, s_names = names(iss)
    test = [r for r in btfit.usable(rows, s_names, c) if r["night"] in keep]
    ps, pb, y = {}, {}, {}
    for w in sorted({r["winter"] for r in test}):
        tr = [r for r in rows if r["winter"] != w]
        te = [r for r in test if r["winter"] == w]
        s = Stacked(cfg).fit(tr, iss, c)
        btr = btfit.usable(tr, b_names, c)
        b6 = btfit.Model(cfg).fit(btfit.matrix(btr, b_names, c), np.array([r[f"y_{c}"] for r in btr]))
        for r, p1, p2 in zip(te, s.predict(btfit.matrix(te, s_names, c)), b6.predict(btfit.matrix(te, b_names, c))):
            ps[r["night"]], pb[r["night"]], y[r["night"]] = float(p1), float(p2), r[f"y_{c}"]
    return ps, pb, y


def _brier(p, y) -> float:
    return float(np.mean((np.asarray(p, float) - np.asarray(y, float)) ** 2))


def evaluate(raw, cfg: dict | None = None, iss: str = "16:22", c: str = "s") -> dict:
    """A2's rule on `raw` (a btwn3.WN3Raw: every winter's rows, x_wn3 at the asked lines)."""
    from bb import btwn3, config
    cfg = cfg or config.load("backtest")
    rows = [r for r in raw.table(cfg=cfg) if r["issuance"] == iss]
    keep = {r["night"] for r in btwn3.common(rows, iss, c)}
    ps, pb, y = _lowo_pair(rows, keep, iss, c, cfg)
    ns = sorted(ps)
    winters = sorted({r["winter"] for r in rows if r["night"] in ps})
    out = {"nights": len(ns), "winters": winters,
           "brier_b6": round(_brier([pb[n] for n in ns], [y[n] for n in ns]), 5),
           "brier_s": round(_brier([ps[n] for n in ns], [y[n] for n in ns]), 5), "by_winter": {}}
    wins = 0
    for w in winters:
        wn = [r["night"] for r in rows if r["winter"] == w and r["night"] in ps]
        bs, bb = _brier([ps[n] for n in wn], [y[n] for n in wn]), _brier([pb[n] for n in wn], [y[n] for n in wn])
        out["by_winter"][str(w)] = {"n": len(wn), "s": round(bs, 5), "b6": round(bb, 5)}
        wins += bs < bb
    # threshold-integrated Brier: single lines, every input (x_wn3 included) at the line
    per: dict[str, list[float]] = {}
    lines_f = cfg["score"]["tib_lines_f"]
    for f in lines_f:
        line = (f - 32) * 5 / 9 + 273.15
        lr = [r for r in raw.table({"h32": line, "h31": line}, w32=1.0, cfg=cfg) if r["issuance"] == iss]
        for r in lr:
            m = r[f"krdu_min_{c}_k"]
            r[f"y_{c}"] = None if m is None else float(m < line - 1e-9)
        s_l, b_l, y_l = _lowo_pair(lr, keep, iss, c, cfg)
        for n in s_l:
            per.setdefault(n, [0.0, 0.0, 0])
            per[n][0] += (s_l[n] - y_l[n]) ** 2
            per[n][1] += (b_l[n] - y_l[n]) ** 2
            per[n][2] += 1
    full = [v for v in per.values() if v[2] == len(lines_f)]
    out["tib_s"] = round(float(np.mean([v[0] / v[2] for v in full])), 5) if full else None
    out["tib_b6"] = round(float(np.mean([v[1] / v[2] for v in full])), 5) if full else None
    need = math.ceil(2 * len(winters) / 3)
    out.update({"s_wins": int(wins), "need_wins": need, "post_hoc": True,
                "s_enters": bool(len(winters) >= 2 and out["brier_s"] < out["brier_b6"]
                                 and full and out["tib_s"] < out["tib_b6"] and wins >= need)})
    return out


def main(argv=None) -> int:
    import argparse
    import json
    import sys
    from bb import btscore, btwn3, config
    ap = argparse.ArgumentParser(prog="python -m bb.btstack")
    ap.add_argument("--write", action="store_true", help="write reports/wn3_a2.json")
    a = ap.parse_args(argv)
    res = evaluate(btwn3.WN3Raw(btscore.Raw(), btwn3.load_station()))
    print(json.dumps(res, indent=1, sort_keys=True))
    if a.write:
        p = config.ROOT / "reports" / "wn3_a2.json"
        p.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
        print(f"wrote {p.relative_to(config.ROOT)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
