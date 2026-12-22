"""Nights 2-7 inputs for the K-ville backtest (level 2.3 segment 9; prereg section 11).

For every backtest night N and lead d = 2..7, the issuance is 16:22 local on N - (d - 1) days
(lead 1 is tonight). From the runs usable then (S6 availability table, as for night 1):

- NBM core (newest 16:22-usable hourly run): 2 m mean and ensemble SD at KRDU at 00Z, 03Z and
  06Z of the night (native 3-hourly instants past 48 h; nothing interpolated).
- NBM qmd (12Z): the night's overnight-minimum window, same fields as night 1.
- GEFS (12Z): each of the 31 members' 6-hour TMIN for 00-06Z of the night.

All fetches are grouped by issuance date, so one date's index files serve its six nights.
Raw values go to one CSV per winter of the target night (`data/backtest/lead/`), long format.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone

from bb import archive, backtest, btens, btnbm, config, ens, grib, rtmahist

COLS = ["night", "lead", "issued", "product", "cycle", "member", "valid_utc", "field", "value"]


def _cfg() -> dict:
    return config.load("backtest")


def leads(cfg: dict | None = None) -> list[int]:
    a, b = (cfg or _cfg())["lead"]["leads"]
    return list(range(a, b + 1))


def pairs(cfg: dict | None = None) -> dict[date, list[tuple[date, int]]]:
    """{issuance date: [(night, lead)]} for every backtest night and lead."""
    out: dict[date, list[tuple[date, int]]] = {}
    for n in backtest.night_dates(cfg):
        for d in leads(cfg):
            out.setdefault(n - timedelta(days=d - 1), []).append((n, d))
    return out


def instants(night: date, cfg: dict | None = None) -> list[datetime]:
    z = datetime(night.year, night.month, night.day, tzinfo=timezone.utc) + timedelta(days=1)
    return [z + timedelta(hours=h) for h in (cfg or _cfg())["lead"]["core_hours_utc"]]


def gefs_window(night: date, cfg: dict | None = None) -> tuple[datetime, datetime]:
    a, b = (cfg or _cfg())["lead"]["gefs_tmin_utc"]
    z = datetime(night.year, night.month, night.day, tzinfo=timezone.utc) + timedelta(days=1)
    return z + timedelta(hours=a), z + timedelta(hours=b)


def _row(night, lead, issued, product, cycle, member, valid, field, value) -> dict:
    return {"night": night.isoformat(), "lead": lead, "issued": issued.isoformat(), "product": product,
            "cycle": cycle.strftime("%Y%m%dT%HZ") if cycle else "", "member": member, "valid_utc": valid,
            "field": field, "value": value}


def _gap(night, lead, issued, product, cycle) -> dict:
    return _row(night, lead, issued, product, cycle, "", "", "gap", "")


def date_rows(issued: date, targets: list[tuple[date, int]], cfg: dict | None = None, mcfg: dict | None = None,
              idx_getter=grib.http_get, msg_getter=btnbm._nocache_get,
              nbm_decode=rtmahist.values_at, gefs_decode=grib.point_value) -> list[dict]:
    """Raw values for every (night, lead) issued on `issued`; a missing product -> a gap row."""
    cfg, mcfg = cfg or _cfg(), mcfg or config.load("models")
    lc, n = cfg["lead"], cfg["nbm"]
    krdu = config.place(lc["point"])
    iss = lc["issuance"]
    cyc = btnbm.cycles(issued, iss, mcfg)
    rows, jobs = [], []

    # NBM core: one run for the date, every target's instants
    want = {t: (night, lead) for night, lead in targets for t in instants(night, cfg)}
    c, texts = btnbm._idx_with_fallback(
        "core", cyc["core"], 1, lambda c: sorted(int((t - c).total_seconds() // 3600) for t in want),
        mcfg, n["workers"], idx_getter, int(n["fallback_runs"]))
    if c is None:
        rows += [_gap(night, lead, issued, "core", cyc["core"]) for night, lead in targets]
    else:
        for f, text in texts.items():
            night, lead = want[c + timedelta(hours=f)]
            for e in grib.select(grib.parse_idx(text), "TMP", "2 m above ground"):
                if e.forecast == f"{f} hour fcst" and e.extra in ("", "ens std dev"):
                    jobs.append((night, lead, "nbm", "core", c, "", "tmp_sd" if e.extra else "tmp_mean",
                                 btnbm._url(mcfg, "core", c, f), e))

    # NBM qmd: the 12Z run, one window per target night
    for night, lead in targets:
        q, qt = btnbm._idx_with_fallback(
            "qmd", cyc["qmd"], n["qmd_every_h"],
            lambda c, night=night: [int(btnbm.qmd_window_for(c, night).split("-")[1].split()[0])],
            mcfg, 1, idx_getter, int(n["fallback_runs"]))
        try:
            if q is None:
                raise LookupError("no qmd run on AWS")
            for _, cy, field, u, e in btnbm.qmd_jobs(night, q, next(iter(qt.values())), mcfg, cfg):
                jobs.append((night, lead, "nbm", "qmd", cy, "", field, u, e))
        except LookupError:
            rows.append(_gap(night, lead, issued, "qmd", cyc["qmd"]))

    # GEFS: each member's TMIN window ending 06Z of each target night
    g0 = btens.cycle_at("gefs", issued, iss)
    s = ens._src("gefs")
    every = 24 // len(s["cycles"])
    for night, lead in targets:
        a, b = gefs_window(night, cfg)
        got = False
        for k in range(int(cfg["ens"]["fallback_runs"]) + 1):
            g = g0 - timedelta(hours=every * k)
            f = int((b - g).total_seconds() // 3600)
            want_fc = f"{int((a - g).total_seconds() // 3600)}-{f} hour min fcst"
            try:
                texts = grib.fetch_text_many([ens.url("gefs", g, f, m) + ".idx" for m in s["members"]],
                                             n["workers"], idx_getter)
            except OSError:
                continue
            mj = []
            for m, text in zip(s["members"], texts):
                hit = [e for e in grib.parse_idx(text) if e.var == s["period_min"]["var"]
                       and e.level == s["period_min"]["level"] and e.forecast == want_fc]
                if hit:
                    mj.append((night, lead, "gefs", "tmin", g, m, "tmin6", ens.url("gefs", g, f, m), hit[0]))
            if len(mj) == len(s["members"]):
                jobs += mj
                got = True
                break
        if not got:
            rows.append(_gap(night, lead, issued, "tmin", g0))

    msgs = _fetch_or_none([(u, e) for *_, u, e in jobs], n["workers"], msg_getter)
    # a product whose index listed a message that the archive can't serve is a gap for that
    # (night, lead), never a partial set of members or fields
    bad = {(j[0], j[1], j[3]) for j, m in zip(jobs, msgs) if m is None}
    for night, lead, prod in sorted(bad):
        rows.append(_gap(night, lead, issued, prod, next(j[4] for j in jobs if (j[0], j[1], j[3]) == (night, lead, prod))))
    for (night, lead, src, prod, cy, mem, field, _, _), msg in zip(jobs, msgs):
        if (night, lead, prod) in bad:
            continue
        if src == "nbm":
            valid, vals = nbm_decode(msg, [(krdu["lat"], krdu["lon"])])
            v = vals[0][0]
        else:
            pv = gefs_decode(msg, krdu["lat"], krdu["lon"])
            valid, v = pv.valid, pv.value
        rows.append(_row(night, lead, issued, prod, cy, mem,
                         datetime.strptime(valid, "%Y%m%d%H%M").strftime("%Y-%m-%dT%H:%MZ"), field, round(float(v), 3)))
    return rows


def _fetch_or_none(jobs: list[tuple], workers: int, getter) -> list[bytes | None]:
    from concurrent.futures import ThreadPoolExecutor

    def one(job):
        try:
            return grib.fetch_messages([job], workers=1, getter=getter)[0]
        except OSError:
            return None
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return list(pool.map(one, jobs))


def winter_path(winter: int, cfg: dict | None = None):
    return config.ROOT / (cfg or _cfg())["lead"]["out_dir"] / f"lead_{winter}.csv"


def to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, COLS, lineterminator="\n")
    w.writeheader()
    w.writerows(sorted(rows, key=lambda r: (r["night"], int(r["lead"]), r["product"], r["member"], r["valid_utc"], r["field"])))
    return buf.getvalue()


def fetch_winter(winter: int, cfg: dict | None = None, date_fn=date_rows) -> list[dict]:
    rows = []
    for issued, targets in sorted(pairs(cfg).items()):
        mine = [(n, d) for n, d in targets if backtest.winter_of(n) == winter]
        if mine:
            rows += date_fn(issued, mine)
    return rows


def write_winter(winter: int, rows: list[dict], cfg: dict | None = None):
    p = winter_path(winter, cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(to_csv(rows))
    return p


def load_winter(winter: int, cfg: dict | None = None) -> list[dict]:
    with open(winter_path(winter, cfg), newline="") as f:
        return [dict(r, lead=int(r["lead"]), value=float(r["value"]) if r["value"] else None) for r in csv.DictReader(f)]


# ----- derived features (segment 10) -----------------------------------------------------
def features(rows: list[dict], lines: dict | None = None, w32: float | None = None,
             cfg: dict | None = None) -> list[dict]:
    """One row per (night, lead): the largest NBM core P(T below the line) over the night's
    00Z/03Z/06Z instants (SD floored, w32 mixture), NBM qmd P(min < 273 K) moved with the line
    (JC-10), and the share of GEFS members whose 00-06Z TMIN is below the line (w32 mixture).
    Every instant is at or before 01:00 local, so the same inputs serve checkpoints S and 02:00."""
    base = backtest.lines_k()
    L = lines or base
    w32 = float(config.load("kville")["threshold"]["w32"]) if w32 is None else w32
    shift = L["h32"] - base["h32"]
    g: dict[tuple, dict] = {}
    for r in rows:
        if r["field"] == "gap":
            continue
        e = g.setdefault((r["night"], int(r["lead"])), {"core": {}, "qmd": {}, "tmin": [], "issued": r["issued"]})
        if r["product"] == "core":
            e["core"].setdefault(r["valid_utc"], {})[r["field"]] = r["value"]
        elif r["product"] == "qmd":
            e["qmd"][r["field"]] = r["value"]
        else:
            e["tmin"].append(r["value"])
    out = []
    for (night, lead), e in sorted(g.items()):
        row = {"night": night, "lead": lead, "issued": e["issued"]}
        hrs = [v for v in e["core"].values() if "tmp_mean" in v and "tmp_sd" in v]
        row["core_pmax"] = round(max(
            w32 * btnbm._phi((L["h32"] - v["tmp_mean"]) / max(v["tmp_sd"], btnbm.SD_FLOOR_K))
            + (1 - w32) * btnbm._phi((L["h31"] - v["tmp_mean"]) / max(v["tmp_sd"], btnbm.SD_FLOOR_K))
            for v in hrs), 4) if len(hrs) == len((cfg or _cfg())["lead"]["core_hours_utc"]) else None
        q = btnbm.qmd_prob_moved(e["qmd"], shift) if e["qmd"] else None
        row["qmd_prob"] = None if q is None else round(q, 3)
        t = e["tmin"]
        row["gefs_frac"] = round(w32 * sum(v < L["h32"] - 1e-9 for v in t) / len(t)
                                 + (1 - w32) * sum(v < L["h31"] - 1e-9 for v in t) / len(t), 4) if t else None
        out.append(row)
    return out
