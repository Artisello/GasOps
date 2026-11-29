"""Offline cross-module acceptance using synthetic provider-shaped payloads.

Populate the actual session cache with synthetic parsed evidence. No provider or LLM calls.
"""
from datetime import date, timedelta, timezone
from decimal import Decimal
import json

import pytest
import requests

from gasops_app import assistant_network, gas_data, italian_network_sources as source
from gasops_app.gas_calendar import gas_day_bounds
from gasops_app.italian_network import load_network_assets, verified_bindings
from gasops_app.operational_sources import parse_agsi, parse_alsi
from gasops_app.system_status import build_status, StatusPolicy
from gasops_app.operational_snapshot import freeze, state_export, quality_export, remember, reusable
from gasops_app.operational_reporting import project
from gasops_app.morning_briefing import build
from gasops_app.measure_qualification import CONSTITUENT_CHRONOLOGY_WARNING

DAY=date(2026,11,28)
POLICY=StatusPolicy()


@pytest.fixture(scope="module")
def network():
    return load_network_assets()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args,**kwargs):
        pytest.fail("No network calls in synthetic qualification acceptance")
    monkeypatch.setattr(requests.sessions.Session,"request",forbidden)


def now_for(day):
    return gas_day_bounds(day)[1]+timedelta(hours=6)


def points(network, category="entry", direction="entry"):
    ids={i.id for i in network.infrastructure if i.category==category}
    return tuple(b for b in verified_bindings(network)
                 if b.infrastructure_id in ids and b.direction==direction
                 and (category!="entry" or b.external_id.startswith("ITP-")))


def raw_row(b,day,value,now,**kw):
    start,stop=gas_day_bounds(day)
    return dict(operatorKey=b.operator_id,pointKey=b.external_id,directionKey=b.direction,
                indicator="Physical Flow",unit="kWh/d",periodType="day",
                periodFrom=start.isoformat(),periodTo=stop.isoformat(),value=value,
                id="fixture:"+b.point_direction+":"+str(day),flowStatus="Confirmed",
                lastUpdateDateTime=(now-timedelta(hours=3)).isoformat(),**kw)


def snapshot(b,day,now,value,*,published=None,acquired=None,extra=()):
    at=acquired or now-timedelta(hours=2)
    row=raw_row(b,day,value,now)
    if published is not None:row["lastUpdateDateTime"]=published.isoformat()
    rows=[row,*extra]
    page=source.parse_point_page(json.dumps({"operationalData":rows,
        "meta":{"offset":0,"count":len(rows),"total":len(rows)}}),b,day,day,at)
    reasons=source.point_partial_reasons({0:page},page["records"])
    return source.Snapshot(b.point_direction,page["records"],day,day,at,
                           partial=bool(reasons),partial_reasons=reasons,
                           page_manifest=source.page_manifest({0:page}),acquisition_mode="fresh_sequence")


def pair(network,snaps,state,day,now):
    previous=day-timedelta(days=1)
    current=freeze(build_status(network,snaps,state,now,gas_day=day),now,"live_cache",POLICY)
    prior=freeze(build_status(network,snaps,state,now,gas_day=previous),now,"live_cache",POLICY)
    report=project(current,prior,now)
    export=json.loads(state_export(current))
    quality=json.loads(quality_export(current))
    morning=build(report,now)
    assert export["snapshot_id"]==quality["snapshot_id"]==report["snapshot_id"]==morning["snapshot_id"]
    assert report["projection_id"]==morning["projection_id"]
    assert export["indicator_qualifications"]==quality["indicator_qualifications"]
    for row in report["indicators"]:
        assert row["qualification"]==export["indicator_qualifications"][row["id"]]
    assert export["source_coverage"]==quality["source_coverage"]=={
        "valid":report["balance"]["valid"],"expected":report["balance"]["expected"]}
    assert not report["balance"]["reconcilable"] and report["events"]["active_event_count"] is None
    assert export["cross_source_reconciliation"]==report["cross_source_reconciliation"]
    assert export["operational_priorities"]==report["operational_priorities"]
    return current,report,morning


def entry(report,morning):
    row=next(r for r in report["indicators"] if r["id"]=="entry")
    brief=next(r for r in morning["indicators"] if r["source_id"]==row["source_id"])
    return row,brief


def ask(monkeypatch,network,snaps,state,day,now):
    # Populate the actual session cache; the source context is also used by
    # source-health diagnostics and must not be globally replaced by a stub.
    saved=state.get(gas_data.MAP_STATE,{})
    local={**state,gas_data.MAP_STATE:{**saved,"snapshots":{str(i):s for i,s in enumerate(snaps)}}}
    return assistant_network.collect_network(None,local,now,"Flussi alle frontiere italiane",day=day)


@pytest.mark.parametrize("scenario",["complete","zero","missing","failed","constituent_chronology","tied_conflict"])
def test_raw_entsog_to_snapshot_report_morning_and_assistant(network,monkeypatch,scenario):
    now=now_for(DAY);bindings=points(network)
    assert len(bindings)>=2
    previous=DAY-timedelta(days=1)
    snaps=[snapshot(b,previous,now,1_000_000) for b in bindings]
    for i,b in enumerate(bindings):
        value=0 if scenario=="zero" else None if scenario=="missing" and i==0 else 2_000_000
        # The earliest aggregate publication remains valid, masking the bad
        # later constituent if only the two aggregate timestamps are checked.
        published=now-timedelta(hours=1) if scenario=="constituent_chronology" and i==1 else None
        snaps.append(snapshot(b,DAY,now,value,published=published))
        if scenario=="tied_conflict" and i==0:
            snaps.append(snapshot(b,DAY,now,3_000_000))
    state={}
    if scenario=="failed":
        state[gas_data.MAP_STATE]={"failures":{bindings[0].point_direction:True}}
    current,report,morning=pair(network,snaps,state,DAY,now)
    row,brief=entry(report,morning)
    ai=ask(monkeypatch,network,snaps,state,DAY,now)
    assert ai["gas_day"]==str(DAY)
    assert (CONSTITUENT_CHRONOLOGY_WARNING in current.entry_flow_observed.warnings)==(scenario=="constituent_chronology")
    if scenario in ("complete","zero"):
        expected=0 if scenario=="zero" else 2*len(bindings)
        assert current.entry_flow_observed.value==Decimal(expected)
        assert row["qualification"]["qualified"] and row["delta_d1"]==expected-len(bindings)
        assert brief["status"]=="Qualificato nel perimetro"
        assert ai["status"]=="available" and ai["qualification"]==row["qualification"]
        assert next(iter(ai["values"].values()))["flow_gwh_d"]==expected
    else:
        assert not row["qualification"]["qualified"] and row["delta_d1"] is None
        assert brief["delta_d1"] is None
        assert not ai["qualification"]["qualified"]
        if scenario=="failed":
            assert ai["status"]=="stale" and "values" not in ai
        elif scenario=="constituent_chronology":
            assert current.entry_flow_observed.observed_at<=current.entry_flow_observed.retrieved_at
            assert "constituent_chronology_unverified" in row["qualification"]["reasons"]
            component=next(r for r in current.balance_diagnostics["components"] if r["id"]=="imports")
            assert component["state"]=="review" and "constituent_chronology_unverified" in component["reason_codes"]
            assert ai["status"]=="unavailable" and "values" not in ai
            assert ai["qualification"]==row["qualification"]
        else:
            assert ai["status"]=="partial"
            assert current.entry_flow_observed.value==Decimal(2*(len(bindings)-1))
    state_cache={}
    remember(state_cache,current,report)
    assert reusable(state_cache,DAY,now,POLICY)==report


@pytest.mark.parametrize("day,hours",[(date(2026,3,28),23),(date(2026,10,24),25)])
def test_dst_daily_values_are_qualified_but_d1_comparison_withheld(network,day,hours):
    now=now_for(day);bindings=points(network)
    snaps=[snapshot(b,d,now,2_000_000) for b in bindings for d in (day-timedelta(days=1),day)]
    current,report,morning=pair(network,snaps,{},day,now)
    row,brief=entry(report,morning)
    assert current.hours==hours and row["qualification"]["qualified"]
    assert row["d1_qualification"]["qualified"] and row["delta_d1"] is None
    assert brief["delta_d1"] is None


def test_raw_gie_stock_and_mapped_lng_never_fill_national_gaps(network):
    now=now_for(DAY);prior=DAY-timedelta(days=1)
    at=now-timedelta(hours=2)
    a={"code":"IT","gasDayStart":str(prior),"status":"C","gasInStorage":"90",
       "workingGasVolume":"100","full":"90","injection":"8","withdrawal":"7","netWithdrawal":"-1"}
    l={"code":"IT","gasDayStart":str(DAY),"status":"C","inventory":{"lng":"20","gwh":"130"},
       "dtmi":"50","sendOut":"40","dtrs":"100"}
    wrap=lambda row:json.dumps({"last_page":1,"total":1,"data":[row]})
    state={"AGSI+_IT":{"result":parse_agsi(wrap(a),at,scope="IT")},
           "ALSI_IT":{"result":parse_alsi(wrap(l),at,scope="IT")}}
    b=points(network,"lng")[0]
    current,report,morning=pair(network,[snapshot(b,DAY,now,40_000_000)],state,DAY,now)
    assert current.lng_sendout.value==Decimal(40)
    candidate=next(r for r in report["cross_source_reconciliation"]["rows"] if r["id"]=="lng")
    assert Decimal(candidate["left"]["value"])==Decimal(candidate["right"]["value"])==Decimal(40)
    assert candidate["state"]=="not_comparable" and candidate["delta"] is None
    assert current.storage_level.value==Decimal(90) and current.storage_level.gas_day==prior
    assert current.indicator_qualifications["storage"]["state"]=="wrong_day"
    components={c.id:c.measure for c in current.components}
    assert all(components[k].value is None for k in ("withdrawal","production","linepack"))
