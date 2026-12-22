"""The Zarr stores are chunked one lead hour x the whole globe, so a place's hourly series comes
from Google's BigQuery tables instead (one row per grid cell and run, clustered by location).
Only the `example-models` environment reaches BigQuery; its network secret adds the token. Free
through the BigQuery sandbox (1 TB of queries a month); every query carries maximumBytesBilled.

- `parse_listing(text)`: the Analytics Hub listing name from a console link.
- `subscribe(...)`: link the listing into the project as a dataset (once; 409 = already done).
- `point_sql(...)`: the hourly statistics at the cell containing a place, for one run.
- `run_query(...)`: jobs.query over REST; returns rows and bytes processed (dry run supported).
"""
from __future__ import annotations

import json
import re
import urllib.error
from datetime import datetime, timezone

from bb import config, net

BQ = "https://bigquery.googleapis.com/bigquery/v2"
AH = "https://analyticshub.googleapis.com/v1"
LISTING_RE = re.compile(r"projects/[A-Za-z0-9_.:-]+/locations/[A-Za-z0-9_-]+/dataExchanges/[A-Za-z0-9_]+"
                        r"/listings/[A-Za-z0-9_]+")
_IDENT = re.compile(r"^[A-Za-z0-9_-]+$")


def _cfg() -> dict:
    return config.load("wn3")["bigquery"]


def parse_listing(text: str) -> str:
    m = LISTING_RE.search(text or "")
    if not m:
        raise ValueError("no Analytics Hub listing name (projects/.../listings/...) in that text")
    return m.group(0)


class GoogleError(Exception):
    """An HTTP error from BigQuery or Analytics Hub, with Google's reason and message kept
    (S13b run 3 lost them: a bare "400 Bad Request" says nothing)."""

    def __init__(self, code: int, reason: str, message: str):
        super().__init__(f"HTTP {code} {reason}: {message}"[:600])
        self.code, self.reason, self.message = code, reason, message


def _google_error(exc: urllib.error.HTTPError) -> GoogleError:
    try:
        err = json.loads(exc.read() or b"{}").get("error", {})
    except Exception:
        err = {}
    reasons = [e.get("reason", "") for e in err.get("errors", []) if isinstance(e, dict)]
    return GoogleError(exc.code, reasons[0] if reasons else str(err.get("status", "")),
                       str(err.get("message", exc.reason)))


def _post(session: net.Session, url: str, body: dict) -> dict:
    try:
        data = session.request("POST", url, body=json.dumps(body).encode(), cache=False,
                               headers={"Content-Type": "application/json"})
    except urllib.error.HTTPError as exc:
        raise _google_error(exc) from None
    return json.loads(data or b"{}")


def subscribe(session: net.Session, listing: str, cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    body = {"destinationDataset": {
        "datasetReference": {"projectId": cfg["project"], "datasetId": cfg["dataset"]},
        "location": cfg["location"]}}
    try:
        return {"subscribed": True, "response": _post(session, f"{AH}/{parse_listing(listing)}:subscribe", body)}
    except GoogleError as exc:
        if exc.code == 409:
            return {"subscribed": True, "already": True}
        raise


def list_tables(session: net.Session, cfg: dict | None = None) -> list[str]:
    cfg = cfg or _cfg()
    url = f"{BQ}/projects/{cfg['project']}/datasets/{cfg['dataset']}/tables"
    return [t["tableReference"]["tableId"] for t in json.loads(session.get(url, cache=False)).get("tables", [])]


def table_info(session: net.Session, table: str, cfg: dict | None = None) -> dict:
    """Schema and size of one linked table (metadata only, no query bytes)."""
    cfg = cfg or _cfg()
    if not _IDENT.match(table):
        raise ValueError(f"bad table name {table!r}")
    t = json.loads(session.get(f"{BQ}/projects/{cfg['project']}/datasets/{cfg['dataset']}/tables/{table}",
                               cache=False))
    fields = t.get("schema", {}).get("fields", [])
    fc = next((f for f in fields if f.get("name") == "forecast"), {})
    return {"top_fields": [f["name"] for f in fields],
            "forecast_fields": [f["name"] for f in fc.get("fields", [])],
            "partitioning": t.get("timePartitioning") or t.get("rangePartitioning"),
            "clustering": (t.get("clustering") or {}).get("fields"),
            "num_rows": int(t.get("numRows", 0) or 0), "num_bytes": int(t.get("numBytes", 0) or 0),
            "type": t.get("type")}


def _check_cols(columns: list[str]) -> None:
    for c in columns:
        if not _IDENT.match(c):
            raise ValueError(f"bad column name {c!r}")


def _where_point(lat: float, lon: float, cfg: dict) -> str:
    lat, lon = float(lat), float(lon)
    return (f"ST_DWITHIN(t.geography, ST_GEOGPOINT({lon:.5f}, {lat:.5f}), {int(cfg['near_m'])}) "
            f"AND ST_INTERSECTS(t.geography_polygon, ST_GEOGPOINT({lon:.5f}, {lat:.5f}))")


def inits_sql(table_kind: str, lat: float, lon: float, start: datetime, end: datetime, columns: list[str],
              hour_utc: int | None = None, max_hours: int | None = None, cfg: dict | None = None) -> str:
    """SQL for every run with start <= init_time < end (optionally only one init hour) at a place."""
    cfg = cfg or _cfg()
    _check_cols(columns)
    table = f"`{cfg['project']}.{cfg['dataset']}.{cfg['tables'][table_kind]}`"
    cols = ", ".join(f"f.{c}" for c in columns)
    s, e = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    hour = f" AND EXTRACT(HOUR FROM t.init_time) = {int(hour_utc)}" if hour_utc is not None else ""
    hours = f" AND f.hours <= {int(max_hours)}" if max_hours else ""
    return (f"SELECT t.init_time, f.hours, {cols} FROM {table} AS t, t.forecast AS f "
            f"WHERE t.init_time >= TIMESTAMP('{s:%Y-%m-%d %H:%M:%S}+00') "
            f"AND t.init_time < TIMESTAMP('{e:%Y-%m-%d %H:%M:%S}+00'){hour} "
            f"AND {_where_point(lat, lon, cfg)}{hours} ORDER BY t.init_time, f.hours")


def newest_init_sql(table_kind: str, since: datetime, cfg: dict | None = None) -> str:
    cfg = cfg or _cfg()
    table = f"`{cfg['project']}.{cfg['dataset']}.{cfg['tables'][table_kind]}`"
    return (f"SELECT MAX(init_time) AS newest FROM {table} "
            f"WHERE init_time >= TIMESTAMP('{since.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S}+00')")


def point_sql(table_kind: str, lat: float, lon: float, init: datetime, columns: list[str],
              max_hours: int | None = None, cfg: dict | None = None) -> str:
    """SQL for the hourly forecast at the cell containing (lat, lon) for one run. Inputs are
    numbers and column names checked against a strict pattern, so nothing untrusted reaches SQL."""
    cfg = cfg or _cfg()
    _check_cols(columns)
    table = f"`{cfg['project']}.{cfg['dataset']}.{cfg['tables'][table_kind]}`"
    init = init.astimezone(timezone.utc)
    cols = ", ".join(f"f.{c}" for c in columns)
    hours = f" AND f.hours <= {int(max_hours)}" if max_hours else ""
    return (f"SELECT ST_Y(t.geography) AS cell_lat, ST_X(t.geography) AS cell_lon, f.hours, {cols} "
            f"FROM {table} AS t, t.forecast AS f "
            f"WHERE t.init_time = TIMESTAMP('{init:%Y-%m-%d %H:%M:%S}+00') "
            f"AND {_where_point(lat, lon, cfg)}{hours} "
            f"ORDER BY f.hours")


def run_query(session: net.Session, sql: str, *, dry_run: bool = False, cfg: dict | None = None,
              timeout_ms: int = 120000, max_bytes: int | None = None) -> dict:
    """jobs.query. BigQuery checks maximumBytesBilled against its pre-run estimate, which for these
    clustered tables is an upper bound (the whole partition's columns), so callers pass the dry
    run's estimate as `max_bytes`; it can never exceed the config cap."""
    cfg = cfg or _cfg()
    cap = int(cfg["max_bytes_billed"])
    if max_bytes is not None and int(max_bytes) > cap:
        raise ValueError(f"max_bytes {int(max_bytes)} is above the config cap {cap}")
    body = {"query": sql, "useLegacySql": False, "dryRun": dry_run, "timeoutMs": timeout_ms,
            "maximumBytesBilled": str(int(max_bytes if max_bytes is not None else cap)), "useQueryCache": True}
    r = _post(session, f"{BQ}/projects/{cfg['project']}/queries", body)
    out = {"bytes_processed": int(r.get("totalBytesProcessed", 0) or 0),
           "bytes_billed": int(r.get("totalBytesBilled", 0) or 0), "complete": r.get("jobComplete", dry_run)}
    if not dry_run:
        fields = [f["name"] for f in r.get("schema", {}).get("fields", [])]
        out["rows"] = [{k: c.get("v") for k, c in zip(fields, row.get("f", []))} for row in r.get("rows", [])]
    return out
