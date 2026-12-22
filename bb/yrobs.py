"""Year-round observations for level 4.4a (Y-c; ops/prereg/4.4a-yearround.md section 1; JC-141).

- IEM ASOS daily summaries (max/min °F as IEM publishes them), 1995-2025, KRDU, KBOS, KHYA, KEWR:
  the climate lines (1995-2023) and the history check. Stored as IEM gives them (gzip CSV).
- NWS CLI daily high/low (°F, the official climate day) for the test years at KBOS, KRDU, KEWR:
  the truth. Stored as JSON rows {station, valid, high, low}.

Conversion to kelvin happens where values are used (bb.yrdata), never here. Nothing is scored.

    python -m bb.yrobs [--only asos|cli]
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import urllib.parse
from pathlib import Path

from bb import config, net


def _cfg() -> dict:
    return config.load("yearround")["obs"]


def out_dir() -> Path:
    return config.ROOT / _cfg()["dir"]


def asos_url(station: str, cfg: dict | None = None) -> str:
    c = cfg or _cfg()
    sid, network = c["asos"][station]
    y0, y1 = c["asos_years"]
    q = {"network": network, "stations": sid, "year1": y0, "month1": 1, "day1": 1,
         "year2": y1, "month2": 12, "day2": 31, "format": "csv"}
    return f"{c['asos_url']}?{urllib.parse.urlencode(q)}"


def cli_url(station: str, year: int, cfg: dict | None = None) -> str:
    c = cfg or _cfg()
    return f"{c['cli_url']}?{urllib.parse.urlencode({'station': station, 'year': year})}"


def pull(session=None, out: Path | None = None, only: str | None = None) -> dict:
    c = _cfg()
    out = out or out_dir()
    out.mkdir(parents=True, exist_ok=True)
    session = session or net.Session(run_id=None, use_cache=False)
    rep: dict = {"asos": {}, "cli": {}}
    if only in (None, "asos"):
        for st in c["asos"]:
            text = session.get(asos_url(st, c), timeout=120).decode()
            lines = text.strip().splitlines()
            if not lines or not lines[0].startswith("station,day,max_temp_f,min_temp_f"):
                raise ValueError(f"{st}: unexpected IEM daily header {lines[:1]}")
            (out / f"asos_daily_{st}.csv.gz").write_bytes(gzip.compress(text.encode(), mtime=0))
            rep["asos"][st] = len(lines) - 1
    if only in (None, "cli"):
        for st in c["cli_stations"]:
            rows = []
            for y in range(c["cli_years"][0], c["cli_years"][1] + 1):
                d = json.loads(session.get(cli_url(st, y, c), timeout=120))
                rows += [{"station": st, "valid": r["valid"], "high": r.get("high"), "low": r.get("low"),
                          "product": r.get("product")} for r in d.get("results", [])]
            rows.sort(key=lambda r: r["valid"])
            (out / f"cli_{st}.json").write_text(json.dumps(rows, separators=(",", ":")) + "\n")
            rep["cli"][st] = len(rows)
    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.yrobs")
    ap.add_argument("--only", choices=["asos", "cli"])
    a = ap.parse_args(argv)
    print(json.dumps(pull(only=a.only), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
