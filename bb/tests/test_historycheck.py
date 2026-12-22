""""""

from __future__ import annotations

import json
from datetime import date

from bb import historycheck


def _acis(val_f):
    data = []
    d = date(1996, 1, 1)
    from datetime import timedelta
    while d <= date(2025, 12, 31):
        data.append([d.isoformat(), str(val_f + (3 if d.month == 7 else 0))])
        d += timedelta(days=1)
    return json.dumps({"data": data}).encode()


def test_flags_only_months_off_by_more_than_two_degrees():
    norm = json.dumps([{"DATE": f"{m:02d}", "MLY-TMAX-NORMAL": " 50.0", "MLY-TMIN-NORMAL": " 30.0"}
                       for m in range(1, 13)]).encode()

    def get(u):
        if "ncei" in u:
            return norm
        return _acis(50.5 if "maxt" in u else 30.0)
    res = historycheck.run("KBOS", today=date(2026, 12, 13), getter=get)
    assert res["history_years"] == [1996, 2025] and res["missing_days"] == {"maxt": 0, "mint": 0}
    flags = {r["month"]: r["flag"] for r in res["months"]}
    assert flags[7] and not any(v for m, v in flags.items() if m != 7)
    jan = res["months"][0]
    assert abs(jan["diff_high_f"] - 0.5) < 0.01 and abs(jan["diff_low_f"]) < 0.01
