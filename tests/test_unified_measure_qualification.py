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


def test_partial_srg_day_keeps_two_sectors_without_inventing_total():
    from gasops_app.entsog import Month, FIELDS, combine
    from gasops_app.balancing_cockpit import inventory_state
    from gasops_app.live_sources import BUNDLES, validated_inspection
    from gasops_app.public_data import SourceUnavailable
    from gasops_app.gas_calendar import gas_day_bounds
    previous=DAY-timedelta(days=1)
    values={(previous,f):1 for f in FIELDS}
    values.update({(DAY,"distribution_gwh"):Decimal("10"),(DAY,"industry_gwh"):Decimal("0")})
    month=Month(values,{previous:set(),DAY:{"copertura_parziale"}},NOW,False,False,
                revisions={k:gas_day_bounds(k[0])[1] for k in values},
                publications={k:"provisional" for k in values})
    with pytest.raises(SourceUnavailable):
        combine([month],DAY,DAY)
    state=inventory_state({"inventory":[],"srg":[(previous,DAY,month)],"first":previous,"last":DAY},{},DAY)
    assert "daily" not in state.get(BUNDLES,{})
    documentary=state["srg_documentary_daily"]
    with pytest.raises(ValueError):
        validated_inspection(documentary,NOW,"daily")
    (total,conventional,power),_=system_status._demand(state,DAY,NOW,{},StatusPolicy())
    assert total.value is None and total.coverage==Coverage(2,3)
    assert conventional.value==10 and conventional.coverage==Coverage(2,2)
    assert power.value is None
    assert not classify(total,DAY,NOW,"GWh/d")["qualified"]
    assert not classify(conventional,DAY,NOW,"GWh/d")["qualified"]


def test_kpi_caption_shows_actual_acquisition_and_partial_coverage():
    from gasops_app.system_status_page import kpi_detail
    incomplete=measure(value=None,coverage=Coverage(2,3),status="unavailable",freshness="partial")
    detail=kpi_detail(incomplete,DAY,NOW,classify(incomplete,DAY,NOW,"GWh/d"))
    assert "2/3" in detail and "Totale non disponibile" in detail and "Acq." in detail
    forecast=measure(status="estimated")
    detail=kpi_detail(forecast,DAY,NOW,classify(forecast,DAY,NOW,"GWh/d"),observed_coverage=incomplete.coverage)
    assert "Osservati 2/3" in detail and "Stimato" in detail


def test_kpi_caption_does_not_confuse_provisional_with_stale():
    from gasops_app.system_status_page import kpi_detail
    m=measure(freshness="partial",warnings=("Stato pubblicazione aggregati SRG non confermato",))
    detail=kpi_detail(m,DAY,NOW,classify(m,DAY,NOW,"GWh/d"))
    assert "Pubblicazione non confermata" in detail and "Copia da aggiornare" not in detail
    stale=replace(m,freshness="stale")
    assert "Copia da aggiornare" in kpi_detail(stale,DAY,NOW,classify(stale,DAY,NOW,"GWh/d"))
