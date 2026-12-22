"""BUFKIT model soundings (IEM archive): parse to SI.

A BUFKIT file holds one sounding per forecast hour (blocks starting `STID =`, each with
`STIM =` hours since init, station indices, then the profile in SNPARM order, values wrapped
over lines) and, after `STN YYMMDD/HHMM`, an hourly surface table. -9999 means missing.
Profiles convert to SI here: hPa -> Pa, degC -> K, knots -> m/s.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

MISSING = -9999.0
KT = 0.514444

_PROFILE_SI = {
    "PRES": ("pres_pa", lambda v: v * 100.0),
    "TMPC": ("t_k", lambda v: v + 273.15),
    "TMWC": ("tw_k", lambda v: v + 273.15),
    "DWPC": ("td_k", lambda v: v + 273.15),
    "THTE": ("theta_e_k", lambda v: v),
    "DRCT": ("wdir_deg", lambda v: v),
    "SKNT": ("wspd_ms", lambda v: v * KT),
    "OMEG": ("omega_pa_s", lambda v: v),
    "CFRL": ("cloud_frac_pct", lambda v: v),
    "HGHT": ("z_m", lambda v: v),
}
_SURFACE_SI = {  # only the fields K-ville uses; others are kept raw with their BUFKIT names
    "PMSL": ("mslp_pa", lambda v: v * 100.0),
    "T2MS": ("t2m_k", lambda v: v + 273.15),
    "TD2M": ("td2m_k", lambda v: v + 273.15),
    "LCLD": ("low_cloud_pct", lambda v: v),
    "MCLD": ("mid_cloud_pct", lambda v: v),
    "HCLD": ("high_cloud_pct", lambda v: v),
}


def _num(tok: str) -> float | None:
    v = float(tok)
    return None if v == MISSING else v


def _time(tok: str) -> datetime:
    return datetime.strptime(tok, "%y%m%d/%H%M").replace(tzinfo=timezone.utc)


def parse(text: str) -> dict:
    m = re.search(r"SNPARM\s*=\s*([A-Z0-9;]+)", text)
    if not m:
        raise ValueError("not a BUFKIT file (no SNPARM)")
    snparm = m.group(1).split(";")
    split = text.find("STN YYMMDD/HHMM")
    if split < 0:
        raise ValueError("no surface section")
    sound_txt, surf_txt = text[:split], text[split:]

    soundings = []
    for block in re.split(r"(?=STID\s*=)", sound_txt)[1:]:
        t = re.search(r"TIME\s*=\s*(\d{6}/\d{4})", block)
        stim = re.search(r"STIM\s*=\s*(-?\d+)", block)
        st = re.search(r"STID\s*=\s*(\S+)", block)
        if not (t and stim and st):
            raise ValueError("sounding block missing STID/TIME/STIM")
        # Profile values start after the header line(s) naming every SNPARM field in order.
        head = re.search(r"\s+".join(snparm), block)
        if not head:
            raise ValueError(f"STIM {stim.group(1)}: profile header not found")
        toks = block[head.end():].split()
        if len(toks) % len(snparm):
            raise ValueError(f"STIM {stim.group(1)}: {len(toks)} values not a multiple of {len(snparm)}")
        levels = []
        for i in range(0, len(toks), len(snparm)):
            row = {}
            for name, tok in zip(snparm, toks[i:i + len(snparm)]):
                v = _num(tok)
                key, fn = _PROFILE_SI.get(name, (name.lower(), lambda x: x))
                row[key] = None if v is None else round(fn(v), 3)
            levels.append(row)
        soundings.append({"station": st.group(1), "valid_utc": _time(t.group(1)),
                          "fhour": int(stim.group(1)), "levels": levels})

    toks = surf_txt.split()
    n = next(i for i, tok in enumerate(toks) if re.fullmatch(r"\d+", tok))
    names = toks[:n]
    data = toks[n:]
    if len(data) % len(names):
        raise ValueError(f"surface table: {len(data)} values not a multiple of {len(names)}")
    surface = []
    for i in range(0, len(data), len(names)):
        rec = dict(zip(names, data[i:i + len(names)]))
        row = {"valid_utc": _time(rec["YYMMDD/HHMM"])}
        for name, tok in rec.items():
            if name in ("STN", "YYMMDD/HHMM"):
                continue
            v = _num(tok)
            key, fn = _SURFACE_SI.get(name, (name, lambda x: x))
            row[key] = None if v is None else round(fn(v), 3)
        surface.append(row)
    return {"snparm": snparm, "soundings": soundings, "surface": surface}
