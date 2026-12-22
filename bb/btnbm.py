"""Issuance-time NBM features for the K-ville backtest (level 2.3 segment 3).

For every backtest night and K-ville issuance (16:22, 21:34 local), pick the newest NBM run
that would have been usable then (S6 availability table) and read, at KRDU and the 27708 point:

- core (hourly cycles): 2 m temperature mean and ensemble SD at every hourly valid time from
  18:00 to 06:00 local that the run forecasts (valid > cycle time). Native hourly; nothing is
  interpolated.
- qmd (00/06/12/18Z): the overnight-minimum window's percentiles (config levels), P(min < 273 K)
  and the deterministic minimum. The window must cover 00Z-12Z of the night.

Raw point values go to one CSV per winter (`nbm_<winter>.csv`, long format), so a rerun resumes
and later segments derive features offline. GRIB messages are decoded in memory, never cached.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bb import archive, backtest, config, grib, net, rtmahist

COLS = ["night", "issuance", "product", "cycle", "valid_utc", "field", "point", "value"]


def _cfg() -> dict:
    return config.load("backtest")


def _nocache_get(url: str, rng: str | None) -> bytes:
    return net.default().get(url, rng, cache=False)


def cycles(night: date, issuance: str, mcfg: dict | None = None) -> dict[str, datetime | None]:
    mcfg = mcfg or config.load("models")
    tz = config.load("climo")["night"]["tz"]
    lat = mcfg["availability_guess_h"]
    iss = archive.issuance_utc(night, issuance, tz)
    _, end = archive.night_window_utc(night, tz, 18, 6)
    return {"core": archive.pick_cycle(iss, 1, lat["nbm_core"], end),
            "qmd": archive.pick_cycle(iss, _cfg()["nbm"]["qmd_every_h"], lat["nbm_qmd"], end)}


def core_valid_times(night: date, cycle: datetime, cfg: dict | None = None) -> list[datetime]:
    cfg = cfg or _cfg()
    tz = config.load("climo")["night"]["tz"]
    a, b = archive.night_window_utc(night, tz, *cfg["nbm"]["core_hours_local"])
    t, out = a, []
    while t <= b:
        if t > cycle:
            out.append(t)
        t += timedelta(hours=1)
    return out


def qmd_window_for(cycle: datetime, night: date) -> str:
    """'A-B hour min fcst' covering 00Z-12Z of the night (NBM MinT runs 00Z-18Z)."""
    z0 = datetime(night.year, night.month, night.day, tzinfo=timezone.utc) + timedelta(days=1)
    a = int((z0 - cycle).total_seconds() // 3600)
    if a < 0:
        raise ValueError(f"cycle {cycle} is after the night's 00Z")
    return f"{a}-{a + 18} hour min fcst"


def _url(mcfg: dict, kind: str, c: datetime, f: int) -> str:
    path = mcfg["nbm"]["qmd_path"] if kind == "qmd" else mcfg["nbm_core_path"]
    return f"{mcfg['nbm']['bucket']}/" + path.format(ymd=c.strftime("%Y%m%d"), hh=c.strftime("%H"), fff=f"{f:03d}")


def core_jobs(night, cycle, idx_texts: dict[int, str], mcfg) -> list[tuple]:
    jobs = []
    for f, text in idx_texts.items():
        for e in grib.select(grib.parse_idx(text), "TMP", "2 m above ground"):
            if e.forecast == f"{f} hour fcst" and e.extra in ("", "ens std dev"):
                jobs.append(("core", cycle, "tmp_sd" if e.extra else "tmp_mean", _url(mcfg, "core", cycle, f), e))
    return jobs


def qmd_jobs(night, cycle, idx_text: str, mcfg, cfg) -> list[tuple]:
    window = qmd_window_for(cycle, night)
    pcts = {f"{p}% level": f"tmin_p{p}" for p in mcfg["nbm"]["temperature_percentiles"]}
    prob = f"prob <{cfg['nbm']['qmd_prob_k']}"
    prob_v5 = f"prob <{cfg['nbm']['qmd_prob_k_v5']}"     # NBM v5 labels the threshold 273.15 (JC-22)
    f = int(window.split("-")[1].split()[0])
    jobs, seen = [], set()
    for e in grib.select(grib.parse_idx(idx_text), "TMP", "2 m above ground"):
        if e.forecast != window:
            continue
        x = e.extra.split(":")[0]
        name = pcts.get(x) or ("tmin_prob_lt273" if x == prob else
                               "tmin_prob_lt273p15" if x == prob_v5 else ("tmin_det" if x == "" else None))
        if name and name not in seen:   # some 2023 files repeat fields; keep the first
            seen.add(name)
            jobs.append(("qmd", cycle, name, _url(mcfg, "qmd", cycle, f), e))
    want = len(pcts) + 2
    if len(jobs) != want:
        raise LookupError(f"qmd {cycle:%Y%m%dT%HZ} {window}: {len(jobs)} of {want} fields")
    return jobs


def _idx_with_fallback(kind: str, cycle: datetime, step_h: int, fhours_fn, mcfg, workers, idx_getter, back: int):
    """Index texts for `cycle`, or for an earlier run if any file of it is missing on AWS.

    An earlier run would also have been usable at the issuance, so falling back never uses
    information from after it. Returns (cycle used, {fhour: idx text}) or (None, {}).
    """
    for k in range(back + 1):
        c = cycle - timedelta(hours=step_h * k)
        fh = fhours_fn(c)
        if not fh:
            continue
        try:
            texts = grib.fetch_text_many([_url(mcfg, kind, c, f) + ".idx" for f in fh], workers, idx_getter)
            return c, dict(zip(fh, texts))
        except OSError:
            continue
    return None, {}


def night_rows(night: date, cfg: dict | None = None, mcfg: dict | None = None,
               idx_getter=grib.http_get, msg_getter=_nocache_get, decode=rtmahist.values_at) -> list[dict]:
    """Raw point values for one night; a product with no usable run gets one `gap` row."""
    cfg, mcfg = cfg or _cfg(), mcfg or config.load("models")
    n = cfg["nbm"]
    pts = [config.place(p) for p in n["points"]]
    rows, done_qmd = [], set()
    for iss in n["issuances"]:
        cyc = cycles(night, iss, mcfg)
        jobs = []
        c, texts = _idx_with_fallback(
            "core", cyc["core"], 1,
            lambda c: [int((t - c).total_seconds() // 3600) for t in core_valid_times(night, c, cfg)],
            mcfg, n["workers"], idx_getter, int(n.get("fallback_runs", 2)))
        if c is None:
            rows.append(_gap(night, iss, "core", cyc["core"]))
        else:
            jobs += core_jobs(night, c, texts, mcfg)
        q0 = cyc["qmd"]
        if q0 not in done_qmd:
            done_qmd.add(q0)
            q, qt = _idx_with_fallback(
                "qmd", q0, n["qmd_every_h"],
                lambda c: [int(qmd_window_for(c, night).split("-")[1].split()[0])],
                mcfg, 1, idx_getter, int(n.get("fallback_runs", 2)))
            try:
                if q is None:
                    raise LookupError("no qmd run on AWS")
                jobs += qmd_jobs(night, q, next(iter(qt.values())), mcfg, cfg)
            except LookupError:
                rows.append(_gap(night, iss, "qmd", q0))
        msgs = grib.fetch_messages([(u, e) for *_, u, e in jobs], workers=n["workers"], getter=msg_getter)
        for (prod, cy, field, _, _), msg in zip(jobs, msgs):
            valid, vals = decode(msg, [(p["lat"], p["lon"]) for p in pts])
            for name, (v, _) in zip(n["points"], vals):
                rows.append({"night": night.isoformat(), "issuance": iss, "product": prod,
                             "cycle": cy.strftime("%Y%m%dT%HZ"),
                             "valid_utc": datetime.strptime(valid, "%Y%m%d%H%M").strftime("%Y-%m-%dT%H:%MZ"),
                             "field": field, "point": name, "value": round(float(v), 3)})
    return rows


def _gap(night: date, iss: str, prod: str, cycle: datetime) -> dict:
    return {"night": night.isoformat(), "issuance": iss, "product": prod, "cycle": cycle.strftime("%Y%m%dT%HZ"),
            "valid_utc": "", "field": "gap", "point": "", "value": ""}


def winter_path(winter: int, cfg: dict | None = None):
    return config.ROOT / (cfg or _cfg())["nbm"]["out_dir"] / f"nbm_{winter}.csv"


def to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, COLS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def fetch_winter(winter: int, cfg: dict | None = None, night_fn=night_rows) -> list[dict]:
    rows = []
    for d in [x for x in backtest.night_dates(cfg) if backtest.winter_of(x) == winter]:
        rows += night_fn(d)
    return rows


def write_winter(winter: int, rows: list[dict], cfg: dict | None = None):
    p = winter_path(winter, cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(to_csv(rows))
    return p


def load_winter(winter: int, cfg: dict | None = None) -> list[dict]:
    with open(winter_path(winter, cfg), newline="") as f:
        return [dict(r, value=float(r["value"]) if r["value"] else None) for r in csv.DictReader(f)]


# ----- derived features ------------------------------------------------------------------
SD_FLOOR_K = 0.5   # NBM's ensemble SD can be near zero; a floor keeps Φ from saturating


def _phi(x: float) -> float:
    from math import erf, sqrt
    return 0.5 * (1 + erf(x / sqrt(2)))


def qmd_prob_moved(q: dict, shift_k: float) -> float | None:
    """P(overnight min < qmd_prob_k + shift_k) from NBM qmd: the stored P(min < qmd_prob_k)
    moved by the change in the CDF interpolated from the percentiles (linear in the normal
    quantile, extended past p5/p95 along the end segments). shift 0 returns the stored value."""
    from statistics import NormalDist
    k0 = float(_cfg()["nbm"]["qmd_prob_k"])
    base, k_base = q.get("tmin_prob_lt273"), k0
    if base is None and q.get("tmin_prob_lt273p15") is not None:
        base, k_base = q["tmin_prob_lt273p15"], float(_cfg()["nbm"]["qmd_prob_k_v5"])
    if base is None:
        return None
    base = base / 100
    if shift_k == 0 and k_base == k0:
        return base
    nd = NormalDist()
    # monotone rearrangement: archived percentiles can cross by a rounding step (p95 < p90)
    vals = sorted(q[f"tmin_p{k}"] for k in (5, 10, 25, 50, 75, 90, 95) if q.get(f"tmin_p{k}") is not None)
    zs = [nd.inv_cdf(k / 100) for k in (5, 10, 25, 50, 75, 90, 95) if q.get(f"tmin_p{k}") is not None]
    pts = []
    for x, z in zip(vals, zs):
        if pts and x <= pts[-1][0]:
            continue                      # tied values: keep the lower quantile
        pts.append((x, z))
    xs = [x for x, _ in pts]
    if len(pts) < 2:
        return None

    def F(x):
        i = 0 if x <= xs[0] else len(xs) - 2 if x >= xs[-1] else max(j for j in range(len(xs) - 1) if xs[j] <= x)
        (x0, z0), (x1, z1) = pts[i], pts[i + 1]
        return nd.cdf(z0 + (z1 - z0) * (x - x0) / (x1 - x0))

    return min(max(base + F(k0 + shift_k) - F(k_base), 0.0), 1.0)


def features(rows: list[dict], cfg: dict | None = None, lines: dict | None = None,
             w32: float | None = None) -> list[dict]:
    """One row per (night, issuance, point): raw-to-feature step, no fitting.

    core, per checkpoint c (S, 02:00, 06:00): lowest hourly mean up to c, and the largest
    hourly P(T below the line) up to c from N(mean, max(SD, floor)) with the w32 mixture.
    qmd: overnight-minimum percentiles (K), P(min < 273 K) as a fraction, deterministic min.
    """
    cfg = cfg or _cfg()
    tz = config.load("climo")["night"]["tz"]
    base = backtest.lines_k()
    w32 = float(config.load("kville")["threshold"]["w32"]) if w32 is None else w32
    L = lines or base
    shift = L["h32"] - base["h32"]       # lines moved together (offset spread, threshold sweep)
    groups: dict[tuple, dict] = {}
    for r in rows:
        if r["field"] == "gap":
            continue
        g = groups.setdefault((r["night"], r["issuance"], r["point"]), {"core": {}, "qmd": {}, "cycles": {}})
        g["cycles"][r["product"]] = r["cycle"]
        if r["product"] == "core":
            g["core"].setdefault(r["valid_utc"], {})[r["field"]] = r["value"]
        else:
            g["qmd"][r["field"]] = r["value"]
    # qmd is fetched once per night (shared by both issuances when they use the same run)
    for (night, iss, pt), g in groups.items():
        if not g["qmd"]:
            for (n2, i2, p2), g2 in groups.items():
                if n2 == night and p2 == pt and g2["qmd"]:
                    g["qmd"], g["cycles"]["qmd"] = g2["qmd"], g2["cycles"]["qmd"]
                    break
    out = []
    for (night, iss, pt), g in sorted(groups.items()):
        d = date.fromisoformat(night)
        cps = backtest.checkpoints(d, cfg)
        row = {"night": night, "issuance": iss, "point": pt,
               "core_cycle": g["cycles"].get("core"), "qmd_cycle": g["cycles"].get("qmd")}
        hours = sorted((datetime.strptime(t, "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc), v)
                       for t, v in g["core"].items() if "tmp_mean" in v and "tmp_sd" in v)
        for c in backtest.CPS:
            sel = [v for t, v in hours if t <= cps[c]]
            row[f"core_minmean_{c}_k"] = round(min(v["tmp_mean"] for v in sel), 2) if sel else None
            row[f"core_pmax_{c}"] = round(max(
                w32 * _phi((L["h32"] - v["tmp_mean"]) / max(v["tmp_sd"], SD_FLOOR_K))
                + (1 - w32) * _phi((L["h31"] - v["tmp_mean"]) / max(v["tmp_sd"], SD_FLOOR_K)) for v in sel), 4) if sel else None
        row["core_hours"] = len(hours)
        for k, v in sorted(g["qmd"].items()):
            if k != "tmin_prob_lt273p15":
                row[f"qmd_{k}"] = round(v / 100, 3) if k == "tmin_prob_lt273" else round(v, 2)
        if g["qmd"] and (shift or "tmin_prob_lt273" not in g["qmd"]):
            m = qmd_prob_moved(g["qmd"], shift)
            row["qmd_tmin_prob_lt273"] = None if m is None else round(m, 3)
        out.append(row)
    return out


def write_features(winters: list[int], cfg: dict | None = None):
    cfg = cfg or _cfg()
    feats = []
    for w in winters:
        feats += features(load_winter(w, cfg), cfg)
    cols = list(dict.fromkeys(k for f in feats for k in f))
    p = config.ROOT / cfg["out_dir"] / "features_nbm.csv"
    buf = io.StringIO()
    wr = csv.DictWriter(buf, cols, lineterminator="\n")
    wr.writeheader()
    for f in feats:
        wr.writerow({k: ("" if f.get(k) is None else f[k]) for k in cols})
    p.write_text(buf.getvalue())
    return p, len(feats)
