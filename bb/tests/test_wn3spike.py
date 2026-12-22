"""S13 spike code runs end to end against a fake bucket (offline, synthetic store)."""
import json
import urllib.error
import urllib.parse
from datetime import datetime, timezone

from bb import config, net, wn3spike
from bb.tests import wn3_synth as syn


class FakeSession:
    def __init__(self, files, created):
        self.files, self.created = files, created

    def get(self, url, range_header=None, *, cache=True, **kw):
        if "/storage/v1/b/" in url and "/o/" in url.split("?")[0]:
            obj = urllib.parse.unquote(url.split("/o/", 1)[1].split("?")[0])
            key = syn.ROOT[: -len("weathernext_3_0_0_statistics/zarr")] + obj
            if key not in self.files:
                raise urllib.error.HTTPError(url, 404, "nf", {}, None)
            return json.dumps({"size": str(len(self.files[key]))}).encode()
        if "/storage/v1/b/" in url:
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            prefix, start = q["prefix"][0], q.get("startOffset", [""])[0]
            names = {k[len(syn.ROOT) - len("weathernext_3_0_0_statistics/zarr"):]
                     for k in self.files}   # object names inside the bucket
            subs, items = set(), []
            for n in sorted(names):
                if not n.startswith(prefix) or n < start:
                    continue
                rest = n[len(prefix):]
                if "/" in rest:
                    subs.add(prefix + rest.split("/", 1)[0] + "/")
                else:
                    items.append({"name": n, "size": "1", "timeCreated": self.created, "updated": self.created})
            return json.dumps({"prefixes": sorted(subs), "items": items}).encode()
        get = syn.getter_for(self.files)
        try:
            return get(url, range_header)
        except FileNotFoundError:
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)


def test_spike_runs_and_records(tmp_path, monkeypatch):
    init = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    files, _ = syn.build(init, real_layout=True)
    fake = FakeSession(files, "2026-12-08T19:50:00Z")       # 7 h 50 min after init: on time
    monkeypatch.setattr(net, "Session", lambda *a, **k: fake)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    rep = wn3spike.run("s20261208T230000Z", tmp_path / "spikes", now=datetime(2026, 12, 8, 23, tzinfo=timezone.utc))
    assert rep["auth"]["ok"] and rep["layout"]["ok"], rep
    assert rep["layout"]["nn_values"] == ["01"]
    nm = rep["newest_main"]
    assert nm["ok"], nm
    assert nm["probe"]["problems"] == [] and nm["probe"]["chunks"] == 3 and nm["probe"]["lead_h"] == 12
    assert len(rep["newest_meta"]["chunk_mb_compressed"]) == 12
    assert rep["arrival"]["runs"][0]["late_vs_target_min"] == 5.0
    assert rep["pass"] == {"auth_no_billing": True, "reads_point": True, "arrival_within_30_min": True}
    assert not rep["archive"]["ok"] and "fixture" not in rep   # archive not in the fake bucket: recorded, not fatal
    assert json.loads((tmp_path / "spikes/s20261208T230000Z/s13.json").read_text())["spike"] == "S13"


def test_step_timeout_is_recorded_and_saved(monkeypatch):
    import time as _t
    monkeypatch.setattr(wn3spike, "STEP_LIMIT_S", 1)
    saved = []
    rep = {}
    wn3spike._step(rep, "slow", lambda: _t.sleep(3), save=lambda: saved.append(dict(rep)))
    assert rep["slow"]["ok"] is False and "longer than 1 s" in rep["slow"]["error"]
    assert saved and "slow" in saved[0]


def test_huge_chunk_is_refused_before_fetching():
    import pytest
    from bb import zarr3
    meta = {"zarr_format": 3, "node_type": "array", "shape": [360, 3600, 7200], "data_type": "float32",
            "chunk_grid": {"name": "regular", "configuration": {"chunk_shape": [2, 3600, 7200]}},
            "codecs": [{"name": "bytes"}], "fill_value": "NaN"}
    calls = []
    a = zarr3.Array("https://x/a", meta, lambda u, r=None: calls.append(u) or b"")
    with pytest.raises(zarr3.ZarrError, match="over the"):
        a.read((0, 10, 10))
    assert calls == []
