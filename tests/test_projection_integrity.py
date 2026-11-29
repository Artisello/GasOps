"""Paired closed-day projection identity; deterministic public fixtures only."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json

import pytest

from gasops_app.gas_calendar import closed_gas_day
from gasops_app.italian_network import load_network_assets
from gasops_app.system_status import build_status, StatusPolicy, Measure, Coverage
from gasops_app.operational_snapshot import freeze, remember, reusable, projection_valid, KEY
from gasops_app.operational_reporting import project, capture
from gasops_app.morning_briefing import build
from gasops_app.models import Kind
from types import SimpleNamespace

NOW = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
DAY = closed_gas_day(NOW)
POLICY = StatusPolicy()


@pytest.fixture
def pair():
    network = load_network_assets()
    def make(day, value):
        raw = build_status(network, (), {}, NOW, gas_day=day)
        measure = Measure(Decimal(value), "GWh/d", day, "fixture", "Public fixture",
                          retrieved_at=NOW-timedelta(hours=1),
                          status="historical", freshness="fresh",
                          scope="fixture", coverage=Coverage(1,1))
        return freeze(replace(raw, demand_actual=measure), NOW, "live_cache", POLICY)
    return make(DAY, "100"), make(DAY-timedelta(days=1), "90")


def test_prior_change_changes_projection_not_current_id(pair):
    current, previous = pair
    one = project(current, previous, NOW)
    changed = freeze(replace(previous, demand_actual=replace(previous.demand_actual,
                     value=Decimal("91"))), NOW, "live_cache", POLICY)
    two = project(current, changed, NOW)
    assert one["snapshot_id"] == two["snapshot_id"]
    assert one["projection_id"] != two["projection_id"]
    assert one["comparison_provenance"]["previous_snapshot_id"] == previous.snapshot_id
    assert one["indicators"][0]["delta_d1"] == 10
    assert two["indicators"][0]["delta_d1"] == 9
    assert one == project(current, previous, NOW)
    assert projection_valid(json.loads(json.dumps(one)))


@pytest.mark.parametrize("defect", ["policy", "capture", "archive"])
def test_incompatible_pair_rejected(pair, defect):
    current, previous = pair
    if defect == "policy":
        previous = freeze(previous, NOW, "live_cache", StatusPolicy(deviation_pct=40))
    elif defect == "capture":
        previous = freeze(previous, NOW-timedelta(seconds=1), "live_cache", POLICY)
    else:
        previous = freeze(previous, NOW, "bundled_archive", POLICY)
    with pytest.raises(ValueError):
        project(current, previous, NOW)


def test_comparator_publication_after_acquisition_withheld(pair):
    current, previous = pair
    m = previous.demand_actual
    previous = freeze(replace(previous, demand_actual=replace(m, observed_at=m.retrieved_at+
                      timedelta(seconds=1))), NOW, "live_cache", POLICY)
    data = project(current, previous, NOW)
    assert data["indicators"][0]["delta_d1"] is None
    assert data["comparison_provenance"]["inputs"][0]["exact_value"] == "90"


def test_reuse_rejects_mutated_projection_and_changed_policy(pair):
    current, previous = pair
    data = project(current, previous, NOW)
    state = {}
    remember(state, current, data)
    assert reusable(state, DAY, NOW, POLICY) == data
    assert reusable(state, DAY, NOW, StatusPolicy(deviation_pct=40)) is None
    morning = build(data, NOW)
    assert morning["projection_id"] == data["projection_id"]
    assert morning["previous_snapshot_id"] == previous.snapshot_id
    data["indicators"][0]["delta_d1"] = 999
    state[KEY] = json.dumps(data)
    assert not projection_valid(data)
    assert reusable(state, DAY, NOW, POLICY) is None
    assert build(data, NOW) is None
    remember(state, current, data)
    assert KEY not in state


def test_unbound_comparison_not_reused(pair):
    current, previous = pair
    previous = replace(previous, snapshot_id=None, captured_at=None, snapshot_policy_id=None)
    data = project(current, previous, NOW)
    assert data["comparison_provenance"]["binding"] == "unbound"
    state = {}
    remember(state, current, data)
    assert KEY not in state


@pytest.mark.parametrize("defect", ["empty", "unbound", "tampered", "changed_policy"])
def test_cache_miss_without_store_returns_unavailable(pair, defect, monkeypatch):
    from gasops_app import italian_network
    current, previous = pair
    state = {}
    if defect == "unbound":
        previous = replace(previous, snapshot_id=None, captured_at=None, snapshot_policy_id=None)
    data = project(current, previous, NOW)
    if defect != "empty":
        remember(state, current, data)
    if defect == "tampered":
        data["indicators"][0]["delta_d1"] = 999
        state[KEY] = json.dumps(data)
    if defect == "changed_policy":
        state["system_deviation_pct"] = 40
    monkeypatch.setattr(italian_network, "load_network_assets",
                        lambda: pytest.fail("No source reads without store"))
    run = SimpleNamespace(source=SimpleNamespace(kind=Kind.LIVE, archive=False))
    result = capture(run, None, state, NOW)
    assert result["status"] == "unavailable"
    assert "archivio locale" in result["reason"]
    assert "balance" not in result and "indicators" not in result
