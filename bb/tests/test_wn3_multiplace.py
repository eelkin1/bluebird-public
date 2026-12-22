"""Level 4.4a segment 3: one global chunk read serves every fetch place (JC-139)."""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pytest

from bb import wn3
from bb.tests import wn3_synth as syn

INIT = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
VAR = ["station_head_temperature_2m"]
STATS = ["p10", "p50", "p90"]


def _reads(log):
    return [u for u, _ in log if "/station_head_temperature_2m_" in u and "/c/" in u]


def test_two_places_cost_the_same_chunk_reads_as_one():
    files, url = syn.build(INIT, real_layout=True)
    log1, log2 = [], []
    one = wn3.open_point(wn3.open_store(url, syn.getter_for(files, log1)), "krdu", VAR, leads=[12, 13, 14], stats=STATS)
    both = wn3.open_points(wn3.open_store(url, syn.getter_for(files, log2)), ["krdu", "kville"], VAR,
                           leads=[12, 13, 14], stats=STATS)
    assert len(_reads(log1)) == len(_reads(log2)) == 9            # 3 leads x 3 statistics
    for k, v in one.values.items():
        assert both["krdu"].values[k] == pytest.approx(v)
    assert both["kville"].cells["station"] != both["krdu"].cells["station"]
    assert not np.allclose(both["kville"].values["station_head_temperature_2m_p50"],
                           both["krdu"].values["station_head_temperature_2m_p50"])


def test_subset_keeps_only_a_places_own_leads():
    files, url = syn.build(INIT, real_layout=True)
    s = wn3.open_point(wn3.open_store(url, syn.getter_for(files, [])), "krdu", VAR, leads=[11, 12, 13], stats=STATS)
    sub = wn3.subset_leads(s, [11, 13])
    assert list(sub.lead_h) == [11, 13] and sub.partial_stats and sub.cells == s.cells
    assert sub.values["station_head_temperature_2m_p90"] == pytest.approx(s.values["station_head_temperature_2m_p90"][[0, 2]])
    with pytest.raises(LookupError):
        wn3.subset_leads(s, [14])
