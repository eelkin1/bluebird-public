"""WPC's snow and ice odds at a point (level 3.3; JC-44 carry-over, JC-50).

Product Document section 12 step 5: "the baseline takes NBM snowfall and ice percentiles and
WPC's probabilities directly". WPC's Probabilistic Winter Precipitation Forecast (PWPF) publishes
one small GRIB2 file per threshold and 24-hour period on its server:

    https://ftp-wpc.ncep.noaa.gov/pwpf/conus_2.5km/2.5kmpwpf_24hr/
        psnow24_ge<in>_<yyyymmddcc>f<hhh>.grb      snow at or above <in> inches
        picez24_ge<in>_<yyyymmddcc>f<hhh>.grb      freezing rain at or above <in> inches

where hhh is the END of the 24-hour period (README_FILE_ABOUT_FILES on that server). Cycles are
00 and 12 UTC. Each file carries a WMO header line before the GRIB message, which is stripped.
Values are probabilities as fractions (0 to 1); anything outside that range is refused.

Thresholds are stored in metres (SI); the inch label is only the file name. The nearest grid
point is used, never interpolated.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bb import config, grib, net, units

BASE = "https://ftp-wpc.ncep.noaa.gov/pwpf/conus_2.5km/2.5kmpwpf_24hr"


class WpcError(ValueError):
    pass


def _cfg() -> dict:
    return config.load("snapshot")["wpc"]


def url(kind: str, label: str, cycle: datetime, fhour: int) -> str:
    stem = {"snow": "psnow24", "ice": "picez24"}[kind]
    return f"{BASE}/{stem}_ge{label}_{cycle:%Y%m%d%H}f{fhour:03d}.grb"


def grib_message(blob: bytes) -> bytes:
    """The GRIB2 message inside a WPC file (a WMO header line precedes it)."""
    i, j = blob.find(b"GRIB"), blob.rfind(b"7777")
    if i < 0 or j < i:
        raise WpcError("no GRIB message in the file")
    return blob[i:j + 4]


def probability(blob: bytes, lat: float, lon: float) -> float:
    pv = grib.point_value(grib_message(blob), lat, lon)
    if not 0.0 <= pv.value <= 1.0:
        raise WpcError(f"probability {pv.value} outside 0-1")
    return round(pv.value, 3)


def cycles(now: datetime, latency_s: float, back: int = 2) -> list[datetime]:
    """Newest first: the cycles that should exist by now (00/12 UTC plus the latency)."""
    t = now - timedelta(seconds=latency_s)
    c = t.replace(hour=12 if t.hour >= 12 else 0, minute=0, second=0, microsecond=0)
    return [c - timedelta(hours=12 * k) for k in range(back + 1)]


def threshold_m(label: str) -> float:
    return round(units.to_si(float(label), "inch", "length"), 5)


def point(lat: float, lon: float, now: datetime, session: net.Session | None = None,
          cfg: dict | None = None, blobs: dict | None = None) -> dict:
    """Snow and ice odds for each 24-hour period in config, from the newest cycle that answers.

    Returns {"cycle_utc", "periods": [{"start_utc", "end_utc", "snow": [{"threshold_m", "label_in",
    "p"}], "ice": [...]}], "gaps": [...]}. A missing file is a gap; a cycle whose first file is
    missing is skipped for the one before it. `blobs` (url -> bytes) lets several places in one
    run share each file: the grid is national, so one download serves every point."""
    cfg = cfg or _cfg()
    s = session or net.default()
    blobs = {} if blobs is None else blobs

    def get(u: str) -> bytes:
        if u not in blobs:
            blobs[u] = s.get(u, cache=False)
        return blobs[u]

    gaps: list[str] = []
    skipped: list[str] = []
    for cyc in cycles(now, float(cfg["latency_s"])):
        first_kind = next(iter(cfg["thresholds_in"]))
        probe = url(first_kind, cfg["thresholds_in"][first_kind][0], cyc, cfg["fhours"][0])
        try:
            get(probe)
        except OSError as e:
            skipped.append(f"wpc {cyc:%Y%m%d%H}: {e}"[:120])
            continue
        except Exception as e:  # noqa: BLE001 - urllib HTTPError (404 before the cycle lands)
            skipped.append(f"wpc {cyc:%Y%m%d%H}: {type(e).__name__}"[:120])
            continue
        periods = []
        for fh in cfg["fhours"]:
            end = cyc + timedelta(hours=fh)
            per = {"start_utc": f"{end - timedelta(hours=24):%Y-%m-%dT%H:%M:%SZ}",
                   "end_utc": f"{end:%Y-%m-%dT%H:%M:%SZ}"}
            for kind, labels in cfg["thresholds_in"].items():
                rows = []
                for lab in labels:
                    u = url(kind, lab, cyc, fh)
                    try:
                        blob = get(u)
                        rows.append({"label_in": lab, "threshold_m": threshold_m(lab),
                                     "p": probability(blob, lat, lon)})
                    except Exception as e:  # noqa: BLE001 - one file must not stop the rest
                        gaps.append(f"wpc {kind} ge{lab} f{fh:03d}: {type(e).__name__}: {e}"[:140])
                per[kind] = rows
            periods.append(per)
        return {"cycle_utc": f"{cyc:%Y-%m-%dT%H:%M:%SZ}", "periods": periods, "gaps": gaps, "skipped": skipped}
    return {"cycle_utc": None, "periods": [], "gaps": skipped + ["wpc: no cycle answered"], "skipped": []}
