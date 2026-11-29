from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
import pytest
import json

from gasops_app.measure_qualification import classify
from gasops_app.system_status import Measure, Coverage, StatusPolicy, build_status
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.operational_snapshot import freeze,state_export,quality_export
from gasops_app.operational_reporting import project, lines, KEY
from gasops_app.morning_briefing import build
from gasops_app.italian_network import load_network_assets
from gasops_app import assistant_network, gas_data, system_status

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def measure(day=DAY, **changes):
    m=Measure(Decimal("100"),"GWh/d",day,"ENTSOG:fixture","Fixture",
              retrieved_at=NOW-timedelta(hours=1),status="observed",freshness="fresh",
              coverage=Coverage(1,1),scope="fixture")
    return replace(m,**changes)


@pytest.mark.parametrize("changes,reason",[
    ({"observed_at":NOW},"pubblicazione_non_verificata"),
    ({"retrieved_at":None},"acquisizione_non_verificata"),
    ({"unit":"TWh"},"wrong_unit"),
    ({"scope":""},"identity_unverified"),
    ({"coverage":Coverage(1,2)},"coverage_incomplete"),
])
def test_shared_review_blocks_d1_in_report_and_morning(changes,reason):
    network=load_network_assets();policy=StatusPolicy()
    current=freeze(replace(build_status(network,(),{},NOW,gas_day=DAY),
                           demand_actual=measure(**changes)),NOW,"live_cache",policy)
    previous=freeze(replace(build_status(network,(),{},NOW,gas_day=DAY-timedelta(days=1)),
                            demand_actual=measure(DAY-timedelta(days=1))),NOW,"live_cache",policy)
    projection=project(current,previous,NOW)
    row=projection["indicators"][0]
    assert row["qualification"]==classify(current.demand_actual,DAY,NOW,"GWh/d")
    assert row["qualification"]==json.loads(state_export(current))["indicator_qualifications"]["demand"]
    assert row["qualification"]==json.loads(quality_export(current))["indicator_qualifications"]["demand"]
    assert row["qualification"]["state"]=="review" and reason in row["qualification"]["reasons"]
    assert row["delta_d1"] is None
    morning=build(projection,NOW)["indicators"][0]
    assert morning["qualification"]==row["qualification"]
    assert morning["status"]=="Da verificare" and morning["delta_d1"] is None
    assert "Da verificare" in " ".join(lines(SimpleNamespace(assumptions={KEY:projection})))


@pytest.mark.parametrize("explicit",[True,False])
def test_aggregate_assistant_keeps_selected_day_and_failure_diagnostics(monkeypatch,explicit):
    captured={}
    monkeypatch.setattr(assistant_network,"_catalog",lambda:("network",()))
    monkeypatch.setattr(gas_data,"source_context",lambda *a,**kw:{"snapshots":()})
    def fake_build(network,snapshots,state,now,*,gas_day,policy):
        captured.update(day=gas_day,state=state,policy=policy)
        return SimpleNamespace(entry_flow_observed=measure(freshness="stale"),components=())
    monkeypatch.setattr(system_status,"build_status",fake_build)
    state={gas_data.MAP_STATE:{"failures":{"fixture":True}},"system_deviation_pct":40}
    result=assistant_network.collect_network(None,state,NOW,"Flussi alle frontiere italiane",day=DAY if explicit else None)
    assert captured["day"]==DAY and captured["policy"].deviation_pct==40
    assert captured["state"][gas_data.MAP_STATE]["failures"]["fixture"]
    assert result["status"]=="stale" and "values" not in result


def test_aggregate_assistant_retains_qualified_partial_label(monkeypatch):
    monkeypatch.setattr(assistant_network,"_catalog",lambda:("network",()))
    monkeypatch.setattr(gas_data,"source_context",lambda *a,**kw:{"snapshots":()})
    monkeypatch.setattr(system_status,"build_status",lambda *a,**kw:SimpleNamespace(
        entry_flow_observed=measure(coverage=Coverage(1,2)),components=()))
    result=assistant_network.collect_network(None,{},NOW,"Flussi alle frontiere italiane",day=DAY)
    assert result["status"]=="partial" and result["quality_review"]
    assert result["qualification"]["reasons"]==["coverage_incomplete"]


@pytest.mark.parametrize("changes",[{"unit":"TWh"},{"observed_at":NOW},{"retrieved_at":None}])
def test_aggregate_assistant_never_exposes_hard_invalid_values(monkeypatch,changes):
    monkeypatch.setattr(assistant_network,"_catalog",lambda:("network",()))
    monkeypatch.setattr(gas_data,"source_context",lambda *a,**kw:{"snapshots":()})
    monkeypatch.setattr(system_status,"build_status",lambda *a,**kw:SimpleNamespace(
        entry_flow_observed=measure(**changes),components=()))
    result=assistant_network.collect_network(None,{},NOW,"Flussi alle frontiere italiane",day=DAY)
    assert result["status"]=="unavailable" and "values" not in result
    assert not result["qualification"]["qualified"]
