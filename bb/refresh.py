"""One evening-ladder refresh: tonight's number from the newest guidance, no seats (level 4.1
segment 4; Product Document section 19 "Code-only refreshes"; JC-101).

The night-1 model was backtested at two issuances, 16:22 and 21:34 (btfit.ISSUANCES; the 21:34
one adds x_obs, KRDU's lowest report since 18:00). A refresh:

1. picks the model issuance: 21:34 from 21:34 local on (the 9:45 pm check and later refreshes),
   16:22 before it;
2. reads the guidance as of the refresh time (the newest NBM, GEFS and ECMWF runs available then,
   through the backtest's own fetchers, labelled with the model issuance) and the newest
   WeatherNext run the model was scored with (`gracerun.wn3_live`); from 21:34, today's 18Z run
   through model S18 when it is in the cache (JC-104 verdict), S12 logged beside it;
3. computes q at the shift start through `gracecard.live_q`, shipped variant first with the same
   fallbacks as `bb grace` (S -> B -> A); at 21:34 without the KRDU reading it falls back to the
   16:22 model, named as PARTIAL;
4. rebuilds Number A from the new cold path and the afternoon run's other paths (ice, snow, NWS,
   other), read from tonight's `kville_grace_a` ledger line: those come from 6-hourly products the
   afternoon run already read;
5. returns p_raw for `bb.ladder.decide`, which applies "nothing announced by now" and the flip.

`compute` is pure given raw rows and models; `fetch` is the network part (not unit-tested).
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import btfit, config, grace, gracecard, gracerun

LATE = "21:34"
EARLY = gracerun.ISSUANCE


def model_issuance(night: date, now: datetime, tz: str = "America/New_York") -> str:
    """21:34 from 21:34 local on the night's date (and after midnight), else 16:22."""
    local = now.astimezone(ZoneInfo(tz))
    late = datetime.combine(night, time(21, 34), tzinfo=ZoneInfo(tz))
    return LATE if local >= late else EARLY


class Models:
    """The night-1 models at both backtested issuances (each fitted on every backtest winter)."""

    def __init__(self, base: gracerun.Models | None = None, inp=None):
        from bb import btecall
        inp = inp or btecall.Inputs()
        self.base = base or gracerun.Models(inp=inp)
        self.variants = self.base.variants
        self.coef = self.base.coef
        self.by_iss = {EARLY: self.base.by_variant}
        self.by_iss[LATE] = {v: {"shift_start": self.base._fit_night1("shift_start", inp, v, LATE)}
                             for v in self.variants}
        # S18 (JC-104): the 21:34 stacked model with x_wn3 from the 18Z run, fitted on the 18Z archive
        self.s18 = None
        if "S" in self.variants and config.load("wn3")["kville"].get("ladder_18z") and not btfit.wn3_purged():
            from bb import btwn3_18z
            st = btwn3_18z.load_18z(None)
            if st:
                self.s18 = self.base._fit_night1("shift_start", inp, "S", LATE, station=st)


@dataclass
class Result:
    night: str
    issuance: str            # the model issuance actually used
    variant: str | None
    q_s: float | None
    p_raw: float | None      # Number A, unconditioned (0-1); None = gap
    paths: dict = field(default_factory=dict)
    partial: list[str] = field(default_factory=list)
    model_runs: list[dict] = field(default_factory=list)
    wn3_run: str | None = None   # "18Z" / "12Z" / "06Z": the WeatherNext run inside the number
    shadow_q: dict = field(default_factory=dict)   # from 21:34: {"s12": q, "s18": q} (JC-104), logged only

    def as_dict(self) -> dict:
        return {"night": self.night, "issuance": self.issuance, "variant": self.variant,
                "q_s": None if self.q_s is None else round(self.q_s, 4),
                "p_raw": None if self.p_raw is None else round(self.p_raw, 4),
                "paths": {k: round(v, 4) for k, v in self.paths.items()}, "partial": self.partial,
                "model_runs": self.model_runs, "wn3_run": self.wn3_run,
                "shadow_q": {k: None if v is None else round(v, 4) for k, v in self.shadow_q.items()}}


def _q(models: Models, iss: str, raw: dict, night: str) -> tuple[float | None, str | None]:
    nights = {night: gracerun.stub_night(date.fromisoformat(night), models.base.cfg)}
    for v in models.variants:
        q = gracecard.live_q(models.by_iss[iss][v]["shift_start"], raw["nbm"], raw["ens"], raw.get("obs", {}),
                             nights, night, iss, "shift_start", variant=v, wn3=raw.get("wn3"))
        if q is not None:
            return q, v
    return None, None


def compute(raw: dict, models: Models, night: date, now: datetime, afternoon: dict | None) -> Result:
    """Tonight's refreshed number. `raw` rows are labelled with the issuance they stand for;
    `afternoon` is tonight's kville_grace_a ledger line (or None)."""
    n = night.isoformat()
    iss = model_issuance(night, now)
    partial: list[str] = []
    q, v = _q(models, iss, raw, n)
    wn3_run = _run_hour(raw.get("wn3"), n) if v == "S" else None
    shadow: dict = {}
    if iss == LATE and models.s18 is not None:
        q18 = _q18(models, raw, n)
        shadow = {"s12": q if v == "S" else None, "s18": q18}
        if q18 is not None:          # S18 counts when today's 18Z is in; else S12, B, A as before
            q, v, wn3_run = q18, "S", "18Z"
    if q is None and iss == LATE:
        why = "no KRDU reading since 6 pm" if not raw.get("obs", {}).get(n) else "late guidance missing"
        partial.append(f"9:45 pm model not usable ({why}); the 4:22 pm model on the newest runs used")
        raw16 = dict(raw, nbm=[dict(r, issuance=EARLY) for r in raw["nbm"]],
                     ens=[dict(r, issuance=EARLY) for r in raw["ens"]])
        iss = EARLY
        q, v = _q(models, iss, raw16, n)
        wn3_run = _run_hour(raw.get("wn3"), n) if v == "S" else None
    if q is None:
        return Result(n, iss, None, None, None, partial=partial + ["temperature guidance missing"],
                      model_runs=gracerun.model_runs(dict(raw, lead=[])))
    if v != models.variants[0]:
        partial.append(f"model {models.variants[0]} missing an input; model {v} used")
    paths = dict((afternoon or {}).get("paths") or {})
    if not afternoon or afternoon.get("status") != "ok":
        partial.append("no afternoon number for tonight: ice, snow, NWS and other paths unknown, counted as 0")
        paths = {"ice": 0.0, "snow": 0.0, "nws": 0.0, "other": 0.0}
    paths["cold"] = gracecard.cold_path(q, models.coef)
    a = grace.number_a(paths, programmed=bool((afternoon or {}).get("programmed")))
    runs = gracerun.model_runs(dict(raw, lead=[]))
    rec = (raw.get("wn3_18z") if wn3_run == "18Z" else raw.get("wn3") or {}).get(n) if wn3_run else None
    if rec and rec.get("init"):
        runs.append({"model": "wn3", "cycle_utc": datetime.strptime(rec["init"], "%Y-%m-%dT%HZ").strftime("%Y-%m-%dT%H:00:00Z")})
    return Result(n, iss, v, q, a["number_a"], paths, partial, runs, wn3_run=wn3_run, shadow_q=shadow)


def _run_hour(rec: dict | None, night: str) -> str | None:
    r = (rec or {}).get(night)
    return f"{r['init'][-3:-1]}Z" if r and r.get("init") else None


def _q18(models: Models, raw: dict, night: str) -> float | None:
    if not (raw.get("wn3_18z") or {}).get(night):
        return None
    nights = {night: gracerun.stub_night(date.fromisoformat(night), models.base.cfg)}
    return gracecard.live_q(models.s18, raw["nbm"], raw["ens"], raw.get("obs", {}), nights, night, LATE,
                            "shift_start", variant="S", wn3=raw["wn3_18z"])


def afternoon_line(night: date, root: Path | None = None) -> dict | None:
    """Tonight's night-1 `kville_grace_a` line from the newest afternoon run's ledger file."""
    root = root or config.ROOT
    d = root / "ledger" / f"{night:%Y/%m/%d}"
    best = None
    for f in sorted(d.glob("a*.jsonl")) if d.is_dir() else []:
        for ln in f.read_text().splitlines():
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if r.get("event") == "kville_grace_a" and r.get("lead") == 1 and r.get("night") == night.isoformat():
                best = r
    return best


def fetch(night: date, now: datetime, hhmm: str, obs_low_k: float | None) -> dict:   # pragma: no cover - network
    """Guidance as of `hhmm` local (the refresh time), labelled with the model issuance."""
    from bb import btecmwf, btens, btnbm
    iss = model_issuance(night, now)
    cfg = copy.deepcopy(config.load("backtest"))
    cfg["nbm"]["issuances"] = [hhmm]
    cfg["ens"]["issuances"] = [hhmm]
    nbm = btnbm.night_rows(night, cfg=cfg)
    ens = btens.night_rows("gefs", night, cfg=cfg)
    try:
        ens += btecmwf.night_rows(night, aws=True)          # the 12Z run; newer runs land after midnight
    except Exception as e:  # noqa: BLE001 - ECMWF missing means the B/A fallback, named
        ens.append({"source": "ecmwf", "kind": "gap", "night": night.isoformat(), "error": str(e)[:120]})
    relabel = lambda rows: [dict(r, issuance=iss) if r.get("issuance") in (hhmm, EARLY) else r for r in rows]
    return {"issued": night.isoformat(), "nbm": relabel(nbm), "ens": relabel(ens),
            "obs": {night.isoformat(): obs_low_k} if obs_low_k is not None else {},
            "wn3": gracerun.wn3_live(night),
            "wn3_18z": gracerun.wn3_live_18z(night) if iss == LATE else {}}
