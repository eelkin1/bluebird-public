"""Level 2.3 segment 10: nights 2-7 features and the pooled lead-aware model (offline)."""

import numpy as np
import pytest

from bb import btlead, btleadfit

CFG = {"fit": {"logit_clip": [0.01, 0.99], "prior_sd": {"intercept": 1.5, "slope": 1.0}, "max_iter": 50, "tol": 1e-9},
       "lead": {"trend_prior_sd": 0.5, "core_hours_utc": [0, 3, 6]}}


def _raw(night="2024-01-21", lead=3, mean=271.0, sd=1.0, tmins=(272.0, 274.0)):
    rows = [{"night": night, "lead": lead, "issued": "2024-01-19", "product": "core", "cycle": "c", "member": "",
             "valid_utc": f"2024-01-22T0{h}:00Z", "field": f, "value": v}
            for h in (0, 3, 6) for f, v in (("tmp_mean", mean), ("tmp_sd", sd))]
    rows += [{"night": night, "lead": lead, "issued": "2024-01-19", "product": "tmin", "cycle": "c", "member": f"m{i}",
              "valid_utc": "2024-01-22T06:00Z", "field": "tmin6", "value": v} for i, v in enumerate(tmins)]
    rows += [{"night": night, "lead": lead, "issued": "2024-01-19", "product": "qmd", "cycle": "c", "member": "",
              "valid_utc": "x", "field": f"tmin_p{k}", "value": 268.0 + i} for i, k in enumerate((5, 10, 25, 50, 75, 90, 95))]
    rows.append({"night": night, "lead": lead, "issued": "2024-01-19", "product": "qmd", "cycle": "c", "member": "",
                 "valid_utc": "x", "field": "tmin_prob_lt273", "value": 60.0})
    return rows


def test_features_mix_lines_and_need_all_three_instants():
    f = btlead.features(_raw(), cfg=CFG)[0]
    assert f["lead"] == 3 and f["qmd_prob"] == 0.6
    assert f["gefs_frac"] == pytest.approx(0.5)          # 272 K < both lines; 274 K above both
    assert 0.9 < f["core_pmax"] < 1.0
    short = [r for r in _raw() if r["valid_utc"] != "2024-01-22T06:00Z" or r["product"] != "core"]
    assert btlead.features(short, cfg=CFG)[0]["core_pmax"] is None


def _rows(n=600, seed=4):
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        lead = 2 + i % 6
        z = rng.normal(size=3)
        logit = -1 + (2.0 - 0.2 * (lead - 2)) * z[0] + 0.3 * z[1]
        out.append({"night": f"n{i // 6}", "lead": lead, "winter": 2021 + (i // 6) % 6, "week": 0,
                    "x_core": z[0], "x_qmd": z[1], "x_gefs": z[2], "y_s": float(rng.random() < 1 / (1 + np.exp(-logit)))})
    return out


def test_pooled_model_learns_a_falling_core_slope():
    m = btleadfit.Pooled(CFG).fit(_rows(3000), "s")
    b = m.as_dict()["beta"]
    assert b["core"] > 1.0 and b["lead_x_core"] < 0
    assert set(b) == {"intercept", "core", "qmd", "gefs", "lead", "lead_x_core", "lead_x_qmd", "lead_x_gefs"}


def test_lowo_keeps_a_nights_leads_together():
    rows = _rows()
    seen = []
    real = btleadfit.Pooled.fit

    def spy(self, tr, c):
        seen.append({r["night"] for r in tr})
        return real(self, tr, c)

    btleadfit.Pooled.fit = spy
    try:
        preds, models = btleadfit.lowo(rows, "s", CFG)
    finally:
        btleadfit.Pooled.fit = real
    assert len(preds) == len(rows) and sorted(models) == list(range(2021, 2027))
    for w, train in zip(sorted(models), seen):
        assert not train & {r["night"] for r in rows if r["winter"] == w}


def test_lead2_only_predicts_only_lead_2():
    p = btleadfit.lead2_only(_rows(), "s", CFG)
    assert p and all(k[1] == 2 for k in p)
