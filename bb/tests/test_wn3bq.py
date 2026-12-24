"""BigQuery path for WeatherNext 3 (S13b): SQL building, subscribe and queries (offline)."""
import json
import urllib.error
from datetime import datetime, timezone

import pytest

from bb import config, wn3bq
from bb.tests.wn3_synth import FakeSession

LISTING = "projects/123456/locations/us/dataExchanges/weathernext_3_abc/listings/weathernext_3_0_0_stats"
CFG = dict(config.load("wn3")["bigquery"], listing=LISTING)
INIT = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)


def test_parse_listing_from_console_link():
    link = ("https://console.cloud.google.com/bigquery/analytics-hub/exchanges/" + LISTING + "?project=x")
    assert wn3bq.parse_listing(link) == LISTING
    assert wn3bq.parse_listing(f"  {LISTING}\n") == LISTING
    with pytest.raises(ValueError):
        wn3bq.parse_listing("https://console.cloud.google.com/bigquery")


def test_point_sql_is_bounded_and_guarded():
    sql = wn3bq.point_sql("station", 35.8776, -78.7875, INIT, ["station_head_temperature_2m_p50"],
                          max_hours=48, cfg=CFG)
    assert "`example-models.weathernext3.weathernext_3_0_0_0p05deg`" in sql
    assert "t.init_time = TIMESTAMP('2026-12-08 12:00:00+00')" in sql   # one partition
    assert "ST_DWITHIN" in sql and "ST_INTERSECTS(t.geography_polygon" in sql
    assert "f.hours <= 48" in sql
    for bad in ["x; DROP TABLE y", "a b", "t.c", "c`"]:
        with pytest.raises(ValueError):
            wn3bq.point_sql("station", 0, 0, INIT, [bad], cfg=CFG)


def test_inits_sql_range_and_hour():
    sql = wn3bq.inits_sql("surface", 35.9, -78.8, datetime(2025, 1, 1, tzinfo=timezone.utc),
                          datetime(2025, 3, 1, tzinfo=timezone.utc), ["total_cloud_cover_p50"],
                          hour_utc=12, max_hours=192, cfg=CFG)
    assert "0p1deg" in sql and "EXTRACT(HOUR FROM t.init_time) = 12" in sql
    assert "t.init_time >= TIMESTAMP('2025-01-01 00:00:00+00')" in sql
    assert "t.init_time < TIMESTAMP('2025-03-01 00:00:00+00')" in sql


class BQFake(FakeSession):
    """FakeSession (summary bucket) plus BigQuery / Analytics Hub endpoints."""

    def __init__(self, files=None, rows=None, dry_bytes=2_000_000_000, sub_code=None):
        super().__init__(files or {}, "2026-12-08T19:50:00Z")
        self.rows, self.dry_bytes, self.sub_code = rows or [], dry_bytes, sub_code
        self.posts = []
        self.multi_bytes = None  # dry-run estimate for the 3-column station query, if different
        self.strict = False      # the spike must cap each real query at its dry-run estimate

    def get(self, url, range_header=None, *, cache=True, **kw):
        if url.startswith(wn3bq.BQ):
            if url.endswith("/tables"):
                return json.dumps({"tables": [{"tableReference": {"tableId": t}}
                                              for t in CFG["tables"].values()]}).encode()
            fields = [{"name": "hours"}] + [{"name": f"station_head_temperature_2m_{s}"} for s in
                                            ("mean", "p10", "p25", "p50", "p75", "p90")]
            return json.dumps({"type": "TABLE", "numRows": "5", "numBytes": "9",
                               "timePartitioning": {"type": "DAY", "field": "init_time"},
                               "clustering": {"fields": ["geography"]},
                               "schema": {"fields": [{"name": "init_time"}, {"name": "geography"},
                                                     {"name": "forecast", "fields": fields}]}}).encode()
        return super().get(url, range_header, cache=cache, **kw)

    def request(self, method, url, *, body=None, headers=None, cache=True, **kw):
        assert method == "POST" and not cache
        b = json.loads(body)
        self.posts.append((url, b))
        if url.startswith(wn3bq.AH):
            if self.sub_code:
                raise urllib.error.HTTPError(url, self.sub_code, "x", {}, None)
            return b'{"linkedDatasets": ["x"]}'
        assert int(b["maximumBytesBilled"]) <= CFG["max_bytes_billed"] and not b["useLegacySql"]
        if not b["dryRun"] and self.strict:
            est = self.dry_bytes                                    # capped just above the estimate
            assert int(b["maximumBytesBilled"]) == min(CFG["max_bytes_billed"],
                                                       max(int(est * 1.05) + 100_000_000, 20_000_000))
        multi = "_p10" in b["query"] and "_p90" in b["query"]
        if b["dryRun"]:
            return json.dumps({"totalBytesProcessed": str(self.multi_bytes if multi and self.multi_bytes
                                                          else self.dry_bytes)}).encode()
        if "MAX(init_time)" in b["query"]:
            fields, rows = ["newest"], [[str(INIT.timestamp() + 3 * 3600)]]
        else:
            names = ["cell_lat", "cell_lon", "hours"] + [f"station_head_temperature_2m_{s}"
                                                         for s in ("p10", "p50", "p90")]
            keep = [i for i, n in enumerate(names) if i < 3 or n in b["query"]] if "station_head" in b["query"] \
                else list(range(len(names)))
            fields = [names[i] for i in keep]
            rows = [[r[i] for i in keep] for r in self.rows]
        return json.dumps({"jobComplete": True, "totalBytesProcessed": str(self.dry_bytes),
                           "totalBytesBilled": str(self.dry_bytes),
                           "schema": {"fields": [{"name": f} for f in fields]},
                           "rows": [{"f": [{"v": v} for v in r]} for r in rows]}).encode()


def test_subscribe_body_and_409_already():
    s = BQFake()
    out = wn3bq.subscribe(s, LISTING, cfg=CFG)
    url, body = s.posts[0]
    assert url == f"{wn3bq.AH}/{LISTING}:subscribe" and out["subscribed"]
    assert body["destinationDataset"]["datasetReference"] == {"projectId": "example-models", "datasetId": "weathernext3"}
    assert wn3bq.subscribe(BQFake(sub_code=409), LISTING, cfg=CFG) == {"subscribed": True, "already": True}
    with pytest.raises(wn3bq.GoogleError):
        wn3bq.subscribe(BQFake(sub_code=403), LISTING, cfg=CFG)


def test_google_error_keeps_reason_and_message():
    import io
    body = json.dumps({"error": {"code": 400, "message": "Query exceeded limit for bytes billed: 1.",
                                 "errors": [{"reason": "bytesBilledLimitExceeded"}]}}).encode()

    class S:
        def request(self, *a, **k):
            raise urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(body))
    with pytest.raises(wn3bq.GoogleError) as e:
        wn3bq.run_query(S(), "SELECT 1", cfg=CFG)
    assert e.value.reason == "bytesBilledLimitExceeded" and "bytes billed" in str(e.value)


def test_run_query_refuses_cap_above_config():
    with pytest.raises(ValueError):
        wn3bq.run_query(BQFake(), "SELECT 1", cfg=CFG, max_bytes=CFG["max_bytes_billed"] + 1)


def test_run_query_parses_rows_and_dry_run():
    s = BQFake(rows=[["35.9", "-78.8", "1", "270.0", "271.0", "272.0"]])
    dry = wn3bq.run_query(s, "SELECT 1", dry_run=True, cfg=CFG)
    assert dry == {"bytes_processed": 2_000_000_000, "bytes_billed": 0, "complete": True}
    res = wn3bq.run_query(s, "SELECT 1", cfg=CFG)
    assert res["rows"][0]["station_head_temperature_2m_p50"] == "271.0"


def test_table_info_reads_forecast_fields():
    info = wn3bq.table_info(BQFake(), "weathernext_3_0_0_0p05deg", cfg=CFG)
    assert "station_head_temperature_2m_p50" in info["forecast_fields"] and info["clustering"] == ["geography"]
    with pytest.raises(ValueError):
        wn3bq.table_info(BQFake(), "a/../b", cfg=CFG)
