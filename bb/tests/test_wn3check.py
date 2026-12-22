"""In-season WeatherNext check (prereg section 7): shipped WN3 model vs B on scored nights."""
from bb import wn3check


def _lines(n, p_model, p_b, y=1.0, lead=1, name="S"):
    out = []
    for i in range(n):
        night = f"2027-01-{i + 1:02d}"
        out.append({"kind": "outcome_phys", "night": night, "checkpoint": "s", "y": y})
        for iss, p in ((f"kville_q_{name}", p_model), ("kville_q_B", p_b), ("kville_q_wn3_alone", 0.5)):
            out.append({"kind": "prediction", "event": "kville_grace_q", "issuer": iss, "night": night,
                        "lead": lead, "status": "ok", "p_raw": p, "made_utc": "2027-01-01T21:22:00Z"})
    return out


def test_needs_twenty_nights_before_it_can_be_shown_wrong():
    r = wn3check.check(_lines(19, 0.2, 0.9))["night 1"]
    assert r["n"] == 19 and not r["shown_wrong"] and "needs 20" in wn3check.line("night 1", r)


def test_shown_wrong_when_worse_than_b_after_twenty():
    r = wn3check.check(_lines(20, 0.2, 0.9))["night 1"]
    assert r["shown_wrong"] and r["brier_model"] > r["brier_b"] and "SHOWN WRONG" in wn3check.line("night 1", r)
    ok = wn3check.check(_lines(25, 0.9, 0.2))["night 1"]
    assert not ok["shown_wrong"] and "holding" in wn3check.line("night 1", ok)


def test_nights_2_7_use_c_and_ignore_unscored_nights():
    ls = _lines(5, 0.9, 0.2, lead=3, name="C")
    ls = [x for x in ls if not (x.get("kind") == "outcome_phys" and x["night"] == "2027-01-12")]
    r = wn3check.check(ls)["nights 2-7"]
    assert r["model"] == "C" and r["n"] == 4 and r["brier_wn3_alone"] == 0.25
