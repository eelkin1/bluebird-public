"""V1 The Column: what will fall at the spot and why, in one plain line, written by code.

Every number in the line comes from the scene's own column (the HRRR cell over the spot) and bb.sounding's
diagnosis of it; the page only shows the words. Heights are above the ground; temperatures are the air's
(the diagnosis works in wet-bulb, which decides melting, and says so in `steps`).

explain(column) -> {"falls", "line", "doubt", "steps", "cloud_layers", "freezing_m"}
  falls         HRRR's own ground call for the hour ("snow", "rain", "sleet", "freezing rain" or "none")
  line          the one sentence a newcomer reads
  doubt         set when HRRR's ground call and its own column disagree, else ""
  steps         short facts top to bottom (cloud, melting, refreezing, ground), for the panel
  cloud_layers  [{base_m, top_m}] above ground, where the drawn cloud is (cloud or snow >= the scene's floor)
  thin_layers   [{base_m, top_m, cover}] where HRRR's own cloud cover has cloud too thin to have a listed weight
  freezing_m    heights above ground where the wet-bulb crosses 0 °C
"""
from __future__ import annotations

from bb import units

CLOUD_KGKG = 1e-5       # the page's own "cloud here" floor (column3d.js q1e5), kept equal
T0 = 273.15
HIGH_M = 6000.0         # the page's "High" layer starts here (column3d.js MID)


def _h(m: float) -> str:
    n, unit = units.render(max(0.0, m), "height").split(" ", 1)
    return f"{int(n):,} {unit}"


def _t(k: float | None) -> str:
    return units.render(k, "temperature")


def cloud_layers(profile: list[dict]) -> list[dict]:
    """Contiguous levels with cloud or snow at or above the drawn floor, as heights above the ground."""
    if not profile:
        return []
    z0 = profile[0]["z_m"]
    out, cur = [], None
    for r in profile:
        wet = max(r.get("cloud") or 0.0, r.get("snow") or 0.0) >= CLOUD_KGKG
        if wet:
            z = round(r["z_m"] - z0, 1)
            if cur is None:
                cur = {"base_m": z, "top_m": z}
                out.append(cur)
            cur["top_m"] = z
        else:
            cur = None
    return out


def thin_layers(profile: list[dict], cfg: dict | None = None) -> list[dict] | None:
    """Layers with HRRR cloud cover but no drawn cloud weight: thin or patchy cloud. A run of levels touching a drawn
    cloud is that cloud's edge, not a layer. None when the column carries no cover (it wasn't looked at)."""
    if not any("cover" in r for r in profile):
        return None
    lo = float((cfg if cfg is not None else _cfg()).get("thin_min_cover", 0.1))
    z0 = profile[0]["z_m"]
    wet = [max(r.get("cloud") or 0.0, r.get("snow") or 0.0) >= CLOUD_KGKG for r in profile]
    on = [not w and (r.get("cover") or 0.0) >= lo for r, w in zip(profile, wet)]
    out, i = [], 0
    while i < len(profile):
        if not on[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(profile) and on[j + 1]:
            j += 1
        if not (i > 0 and wet[i - 1]) and not (j + 1 < len(profile) and wet[j + 1]):
            out.append({"base_m": round(profile[i]["z_m"] - z0, 1), "top_m": round(profile[j]["z_m"] - z0, 1),
                        "cover": max(r["cover"] for r in profile[i:j + 1])})
        i = j + 1
    return out


def _thin_words(x: dict) -> str:
    """"thin cloud from 22,000 ft to 26,000 ft above the ground, covering about 95% of the sky"."""
    kind = "thin cloud" if x["base_m"] >= HIGH_M else "thin or patchy cloud"
    b, t = _h(x["base_m"]), _h(x["top_m"])
    where = f"near {b}" if b == t else f"from {b} to {t}"
    return f"{kind} {where} above the ground, covering about {5 * round(x['cover'] * 20)}% of the sky"


def _t_at(profile: list[dict], agl: float) -> float | None:
    """The drawn level nearest that height (no interpolation: the profile's own levels)."""
    if not profile:
        return None
    z0 = profile[0]["z_m"]
    return min(profile, key=lambda r: abs(r["z_m"] - z0 - agl))["t_k"]


def _cfg() -> dict:
    from bb import config
    return (config.load("column") or {}).get("why") or {}


def intensity(rate_mm_h: float | None, cfg: dict | None = None) -> str:
    """A word for HRRR's own precipitation rate at the spot (water equivalent), from config/column.yaml why."""
    if rate_mm_h is None:
        return ""
    steps = (cfg if cfg is not None else _cfg()).get("intensity_mm_h") or []
    for top, word in steps:
        if rate_mm_h < float(top):
            return str(word)
    return "heavy"


def _fam(s: str) -> str:
    s = s or ""
    if s.startswith("none"):
        return "none"
    if "mix" in s:
        return "mix"
    return {"freezing drizzle": "freezing rain", "drizzle": "rain"}.get(s, s)


def _types(gt_all: str) -> set[str]:
    return {t.strip() for t in gt_all.split(" and ") if t.strip()}


def explain(col: dict, cfg: dict | None = None) -> dict:
    d = col.get("diagnosis") or {}
    prof = col.get("profile") or []
    gt_all = col.get("ground_type") or "none"
    kinds = _types(gt_all)
    gt = gt_all.split(" and ")[0]          # worst first: the reasoning follows the worst type at the ground
    cl = cloud_layers(prof)
    fz = list(d.get("freezing_levels_m") or [])
    thin = thin_layers(prof, cfg)
    out = {"falls": gt_all, "line": "", "doubt": "", "steps": [], "cloud_layers": cl, "thin_layers": thin or [],
           "freezing_m": fz,
           "intensity": ""}
    if d.get("gap") or not prof:
        out["line"] = "No explanation this hour: the model's column over the spot is incomplete."
        return out

    sfc = d.get("sfc_t_k")
    wn = d.get("warm_nose")
    lay = d.get("layers") or []
    ground_warm = bool(lay) and lay[0]["kind"] == "warm"
    all_cold = bool(lay) and lay[0]["kind"] == "cold" and bool(lay[0].get("reaches_top"))
    # One cloud for the words: bb.sounding's saturated layers (they decide whether ice grows). The drawn cloud
    # (cloud + snow mixing ratio) is named as such in the steps.
    cold_cloud = d.get("sat_min_t_k")
    word = intensity(col.get("prate_mm_h"), cfg) if gt != "none" else ""
    out["intensity"] = word

    # steps, top down: cloud, melting, refreezing, ground
    sky = [(x["base_m"], (_thin_words(x)[:1].upper() + _thin_words(x)[1:])) for x in thin or []] + \
          [(c["base_m"], f"Cloud and snow drawn from {_h(c['base_m'])} to {_h(c['top_m'])} above the ground") for c in cl]
    out["steps"] += [s for _, s in sorted(sky, reverse=True)] or ["No cloud drawn over the spot"]
    if cold_cloud is not None:
        out["steps"].append(f"Coldest saturated air in the cloud: {_t(cold_cloud)} (ice grows below about {_t(T0 - 10.0)})")
    if wn:
        out["steps"].append(f"Warm layer {_h(wn['base_m'])} to {_h(wn['top_m'])}, up to {_t(wn['max_t_k'])}")
        rf = wn["refreeze_layer"]
        out["steps"].append(f"Below-freezing layer {_h(rf['base_m'])} to {_h(rf['top_m'])} ({_h(rf['depth_m'])} deep), "
                            f"down to {_t(rf['min_tw_k'])} wet-bulb")
    elif all_cold:
        # `all_cold` is about the wet-bulb: in dry air snow survives a ground a few degrees above freezing
        out["steps"].append("Below freezing from the ground to the top of the column" if sfc is None or sfc <= T0 else
                            "Cold and dry enough that snow would stay snow, though the air at the ground is above freezing")
    elif fz:
        out["steps"].append(f"Melting line (wet-bulb 32°F) at {_h(max(fz))} above the ground")
    out["steps"].append(f"Ground {_t(sfc)}")

    at_most = {"snow": " (flurries at most)", "rain": " (drizzle at most)"}.get(gt, "") if word == "very light" else ""
    head = gt_all.capitalize() + (f", {word}{at_most}" if word else "")
    grows = f"it grows in cloud as cold as {_t(cold_cloud)} and " if cold_cloud is not None else ""
    if gt == "none":
        if cl:
            out["line"] = (f"Nothing falling: there's cloud from {_h(cl[0]['base_m'])} to {_h(cl[-1]['top_m'])} above "
                           "the ground, but the model has nothing falling from it this hour.")
        elif thin:
            top = max(thin, key=lambda x: x["cover"])
            out["line"] = f"Nothing falling: {_thin_words(top)}" + (", with more at other heights." if len(thin) > 1 else ".")
        elif thin is None:
            out["line"] = "Nothing falling: no thick cloud over the spot this hour (thin cloud wasn't looked at)."
        else:
            out["line"] = "Nothing falling: HRRR has no cloud over the spot this hour."
    elif kinds == {"snow", "rain"} or (gt == "rain" and "snow" in kinds):
        warm = lay[0] if ground_warm else None
        if warm:
            out["line"] = (f"{head}: the lowest {_h(warm['top_m'])} above the ground is just warm enough "
                           f"to melt some flakes but not all "
                           f"(ground {_t(sfc)}).")
        else:
            out["line"] = (f"{head}: the flakes are on the edge of melting near the ground (ground {_t(sfc)}), "
                           "so some land as snow and some as rain.")
    elif gt == "snow":
        if wn and not ground_warm:
            rf = wn["refreeze_layer"]
            out["line"] = (f"{head}: {grows}a weak warm layer {_h(wn['base_m'])} to {_h(wn['top_m'])} above the "
                           f"ground (up to {_t(wn['max_t_k'])}) is too weak to melt it, and the air below is below "
                           f"freezing (ground {_t(sfc)}), so it lands as snow.")
        elif ground_warm:
            out["line"] = (f"{head}: {grows}the air is above freezing only in the lowest {_h(lay[0]['top_m'])} above "
                           f"the ground (ground {_t(sfc)}), too shallow to melt it.")
        else:
            out["line"] = (f"{head}: {grows}the air stays below freezing all the way down (ground {_t(sfc)}), "
                           "so it lands as snow.")
    elif gt == "rain":
        if fz:
            out["line"] = (f"{head}: snow from the cloud melts once it falls below {_h(max(fz))} above the ground, "
                           f"where it's warm enough to melt (ground {_t(sfc)}).")
        else:
            out["line"] = f"{head}: the whole column is above freezing (ground {_t(sfc)})."
    elif gt in ("sleet", "freezing rain"):
        if wn:
            rf = wn["refreeze_layer"]
            melt = (f"snow melts in a warm layer {_h(wn['base_m'])} to {_h(wn['top_m'])} above the ground "
                    f"(up to {_t(wn['max_t_k'])})")
            cold = f"the below-freezing air under it ({_h(rf['depth_m'])} deep, down to {_t(rf['min_tw_k'])})"
            shallow = rf["depth_m"] < _shallow_m()
            why_not = ("too shallow and not cold enough" if shallow and rf["min_tw_k"] > T0 - 3 else
                       "too shallow" if shallow else "not cold enough")
            if kinds >= {"sleet", "freezing rain"}:
                out["line"] = (f"{head}: {melt}; {cold} is on the edge: it refreezes some drops into ice pellets, "
                               f"and the rest freeze on contact with the {_t(sfc)} ground.")
            elif gt == "sleet" and "snow" in kinds:
                out["line"] = (f"{head}: a layer {_h(wn['base_m'])} to {_h(wn['top_m'])} up is barely above freezing "
                               f"(up to {_t(wn['max_t_k'])}), so some flakes melt and refreeze into ice pellets in the "
                               f"cold air below; the rest stay snow.")
            elif gt == "sleet":
                out["line"] = (f"{head}: {melt}, then refreezes into ice pellets in {cold}.")
            else:
                out["line"] = (f"{head}: {melt}; {cold} is {why_not} to refreeze the drops, so they freeze on "
                               f"contact with the {_t(sfc)} ground.")
        else:
            out["line"] = (f"{head}: HRRR calls {gt} at the ground, but its column over the spot shows no "
                           f"clear warm layer aloft (ground {_t(sfc)}).")
    else:
        out["line"] = f"{head} (HRRR's own call; ground {_t(sfc)})."

    # Doubt: HRRR's own ground call against both of code's diagnoses of the same column.
    if gt != "none":
        td, bg = d.get("top_down") or "", ((d.get("bourgouin") or {}).get("type") or "")
        fam_gt = {_fam(k) for k in kinds} | ({"mix"} if len(kinds) > 1 else set())
        alts = []
        for v in (td, bg):
            v = (v or "").replace("/", " and ").replace(" mix", "")
            if v and not v.startswith("none") and v != "unknown" and _fam(v) not in fam_gt and v not in alts:
                alts.append(v)
        if col.get("type_agrees") is False or alts:
            out["doubt"] = (f"Not certain: HRRR's own temperatures over the spot also fit "
                            f"{' or '.join(alts or [td])}.")
    return out


def _shallow_m() -> float:
    from bb import config
    return float((config.load("sounding") or {}).get("meaningful_cold_m", 250))


def _hour(valid: str, tz: str) -> str:
    import datetime as dt
    from zoneinfo import ZoneInfo
    t = dt.datetime.strptime(valid, "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.timezone.utc).astimezone(ZoneInfo(tz))
    return t.strftime("%I %p").lstrip("0").lower()


def period(frames: list[dict], tz: str) -> str:
    """"""
    import datetime as dt
    from zoneinfo import ZoneInfo
    hours = [(f["valid_utc"], ((f.get("column") or {}).get("why") or {})) for f in frames]
    if not hours:
        return ""
    zone = dt.datetime.strptime(hours[0][0], "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.timezone.utc) \
        .astimezone(ZoneInfo(tz)).strftime("%Z")
    runs: list[dict] = []                    # consecutive hours with the same thing falling
    for v, w in hours:
        falls = w.get("falls") or "none"
        if falls == "none":
            continue
        if runs and runs[-1]["falls"] == falls and runs[-1]["next"] == v:
            runs[-1]["last"] = v
        else:
            runs.append({"falls": falls, "first": v, "last": v, "words": []})
        runs[-1]["next"] = _next(v)
        word = (w.get("intensity") or "").split(",")[0]
        if word and word not in runs[-1]["words"]:
            runs[-1]["words"].append(word)
    n = len(hours)
    if not runs:
        return f"Nothing falling over the spot in these {n} hours (HRRR)."
    by: dict[str, list[dict]] = {}
    for r in runs:
        by.setdefault(r["falls"], []).append(r)
    bits = []
    for falls, rs in by.items():
        when = [(f"around {_hour(r['first'], tz)}" if r["first"] == r["last"] else
                 f"{_hour(r['first'], tz)} to {_hour(r['last'], tz)}") for r in rs]
        when = [w.removeprefix("around ") if i else w for i, w in enumerate(when)]
        if len(rs) > 1 and all(r["first"] == r["last"] for r in rs):
            say = "around " + " and ".join(_hour(r["first"], tz) for r in rs)
        else:
            say = " and ".join(when)
        words = sorted({w for r in rs for w in r["words"]}, key=["very light", "light", "moderate", "heavy"].index)
        bits.append(f"{falls.capitalize()} {say} {zone}" + (f", {' to '.join([words[0], words[-1]]) if len(words) > 1 else words[0]}"
                                                         if words else ""))
    bits = [bits[0]] + [b[:1].lower() + b[1:] for b in bits[1:]]
    return "; ".join(bits) + f"; nothing else in these {n} hours (HRRR)."


def _next(valid: str) -> str:
    import datetime as dt
    t = dt.datetime.strptime(valid, "%Y-%m-%dT%H:%MZ") + dt.timedelta(hours=1)
    return t.strftime("%Y-%m-%dT%H:%MZ")
