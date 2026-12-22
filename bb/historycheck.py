"""`bb history` gives a starting number from the station's last `years` complete years (ACIS). This compares that
record's monthly mean daily high and low with NCEI's official 1991-2020 normals for the same station, and lists
any month more than `flag_f` °F off with a likely cause. Reported, never decides.

    python -m bb.historycheck KBOS        # writes reports/yearround_history_<st>.{json,md}
"""

from __future__ import annotations

import json
import sys
from datetime import date

from bb import config, history, net

NCEI = ("https://www.ncei.noaa.gov/access/services/data/v1?dataset=normals-monthly-1991-2020&stations={ghcn}"
        "&format=json&dataTypes=MLY-TMAX-NORMAL,MLY-TMIN-NORMAL")
GHCN = {"KBOS": "USW00014739", "KRDU": "USW00013722"}
FLAG_F = 2.0


def k_to_f(k: float) -> float:
    return (k - 273.15) * 9 / 5 + 32


def monthly_means(daily: dict[str, float | None]) -> dict[int, float]:
    by: dict[int, list[float]] = {}
    for d, v in daily.items():
        if v is not None:
            by.setdefault(int(d[5:7]), []).append(k_to_f(v))
    return {m: round(sum(v) / len(v), 2) for m, v in sorted(by.items())}


def normals(text: str) -> dict[int, tuple[float, float]]:
    return {int(r["DATE"]): (float(r["MLY-TMAX-NORMAL"]), float(r["MLY-TMIN-NORMAL"])) for r in json.loads(text)}


def compare(hi: dict[int, float], lo: dict[int, float], norm: dict[int, tuple[float, float]]) -> list[dict]:
    rows = []
    for m in range(1, 13):
        nh, nl = norm[m]
        rows.append({"month": m, "history_high_f": hi.get(m), "normal_high_f": nh,
                     "diff_high_f": None if hi.get(m) is None else round(hi[m] - nh, 2),
                     "history_low_f": lo.get(m), "normal_low_f": nl,
                     "diff_low_f": None if lo.get(m) is None else round(lo[m] - nl, 2)})
    for r in rows:
        r["flag"] = any(x is not None and abs(x) > FLAG_F for x in (r["diff_high_f"], r["diff_low_f"]))
    return rows


def run(st: str, today: date | None = None, getter=None) -> dict:
    today = today or date.today()
    years = int(config.load("events")["history"]["years"])
    y1 = today.year - 1
    y0 = y1 - years + 1
    sid = config.place(st.lower())["acis"]
    get = getter or (lambda u: net.default().get(u, None, cache=False))
    hi = history.parse(get(history.acis_url(sid, "maxt", date(y0, 1, 1), date(y1, 12, 31))).decode(), "maxt")
    lo = history.parse(get(history.acis_url(sid, "mint", date(y0, 1, 1), date(y1, 12, 31))).decode(), "mint")
    norm = normals(get(NCEI.format(ghcn=GHCN[st])).decode())
    rows = compare(monthly_means(hi), monthly_means(lo), norm)
    return {"station": st, "history_years": [y0, y1], "acis_id": sid, "normals": "NCEI 1991-2020 monthly, " + GHCN[st],
            "missing_days": {"maxt": sum(v is None for v in hi.values()), "mint": sum(v is None for v in lo.values())},
            "flag_f": FLAG_F, "months": rows}


def main(argv: list[str] | None = None) -> int:
    st = (argv or sys.argv[1:] or ["KBOS"])[0].upper()
    net.reset_default(net.Session(None, use_cache=False))
    res = run(st)
    (config.ROOT / "reports" / f"yearround_history_{st.lower()}.json").write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
