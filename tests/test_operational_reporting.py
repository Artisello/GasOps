from datetime import datetime,timedelta,timezone
from decimal import Decimal
from types import SimpleNamespace
import json

import pytest

from gasops_app.models import Agent,Kind
from gasops_app.system_status import Measure,Coverage,Attention
from gasops_app.gas_calendar import closed_gas_day
from gasops_app import operational_reporting as report

NOW=datetime(2026,11,28,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def measure(day,source="ENTSOG:SRG:sectors",value=10,**kwargs):
    fields=dict(value=Decimal(str(value)) if value is not None else None,unit="GWh/d",
                gas_day=day,source_id=source,source="ENTSOG",scope="SRG",status="observed",
                freshness="fresh",coverage=Coverage(3,3),retrieved_at=NOW-timedelta(hours=1),
                evidence_ids=("fixture-"+day.isoformat(),))
    fields.update(kwargs)
    return Measure(**fields)


def status(day,*,demand=None,storage=None,alerts=()):
    missing=measure(day,value=None,status="unavailable",freshness="unavailable",coverage=Coverage(0,1))
    return SimpleNamespace(gas_day=day,source_coverage=Coverage(1,9),source_status="partial",
        demand_actual=demand or measure(day),entry_flow_observed=missing,lng_sendout=missing,
        storage_level=storage or missing,components=(),reconcilable=False,
        balance_message="Bilancio non riconciliabile",attention=alerts,
        event_coverage=Coverage(0,16),event_monitoring={"status":"unavailable","documented_count":0})


def run(payload,**kwargs):
    return SimpleNamespace(assumptions={report.KEY:payload},findings=[],results={},
        source=SimpleNamespace(kind=Kind.LIVE,archive=False,refresh_failed=False,grain="daily",name="ENTSOG"),**kwargs)


def test_snapshot_exact_d1_and_serializable_provenance():
    data=report.project(status(DAY,demand=measure(DAY,value=20)),
                       status(DAY-timedelta(days=1)),NOW)
    row=data["indicators"][0]
    assert row["delta_d1"]==10 and row["d1"]["value"]==10
    assert row["evidence_ids"]==["fixture-"+DAY.isoformat()]
    assert data["balance"]["valid"]==1 and not data["balance"]["reconcilable"]
    assert data["events"]["active_event_count"] is None
    assert data["events"]["valid"]==0
    assert json.loads(json.dumps(data,allow_nan=False))==data
    text=" ".join(report.lines(run(data)))
    assert "D−1" in text and "1/9" in text and "non determinabile" in text


@pytest.mark.parametrize("changes",[
    {"source_id":"other"},
    {"scope":"different"},
    {"unit":"TWh"},
    {"coverage":Coverage(2,3)},
    {"freshness":"stale"},
    {"status":"estimated"},
    {"gas_day":DAY-timedelta(days=2)},
])
def test_d1_incompatible_evidence_is_withheld(changes):
    from dataclasses import replace
    previous=DAY-timedelta(days=1)
    data=report.project(status(DAY),status(previous,demand=replace(measure(previous),**changes)),NOW)
    row=data["indicators"][0]
    assert row["delta_d1"] is None and row["d1"] is None


def test_historical_storage_is_labelled_and_not_compared_as_current():
    previous=DAY-timedelta(days=1)
    data=report.project(status(DAY,storage=measure(previous,source="GIE:AGSI+:IT",unit="TWh",
                       status="historical",value=150)),status(previous),NOW)
    storage=data["indicators"][-1]
    assert storage["period"]==previous.isoformat() and storage["delta_d1"] is None
    assert previous.isoformat() in " ".join(report.lines(run(data)))


def test_explicit_closed_day_required():
    with pytest.raises(ValueError):
        report.project(status(DAY-timedelta(days=1)),status(DAY-timedelta(days=2)),NOW)


def test_synthetic_source_cannot_receive_current_snapshot(monkeypatch):
    from gasops_app import italian_network
    monkeypatch.setattr(italian_network,"load_network_assets",lambda:pytest.fail("Unexpected cache read"))
    r=SimpleNamespace(source=SimpleNamespace(kind=Kind.SYNTHETIC,archive=False))
    result=report.capture(r,None,{},NOW)
    assert result["status"]=="unavailable" and "balance" not in result


@pytest.mark.parametrize("offset",[0,1])
def test_capture_uses_one_read_only_window_and_exact_days(monkeypatch,offset):
    day=DAY-timedelta(days=offset)
    from gasops_app import italian_network,gas_data,balancing_cockpit,operational_acquisition,system_status
    seen=[]
    monkeypatch.setattr(italian_network,"load_network_assets",lambda:"network")
    def window(network,bundled,state,now,**kw):
        seen.append(("window",kw["first"],kw["last"]))
        return {"snapshots":[],"interruptions":[]}
    monkeypatch.setattr(gas_data,"source_context",window)
    monkeypatch.setattr(balancing_cockpit,"inventory_state",lambda context,state,day,**kw:dict(state))
    monkeypatch.setattr(operational_acquisition,"journal",lambda store:{})
    from gasops_app import operational_snapshot
    monkeypatch.setattr(operational_snapshot,"freeze",lambda current,*args:current)
    def build(network,snapshots,state,now,*,gas_day,interruptions,**kwargs):
        seen.append(("status",gas_day))
        assert "last_run" not in state
        return status(gas_day)
    monkeypatch.setattr(system_status,"build_status",build)
    state={"last_run":"previous"}
    result=report.capture(run({}),object(),state,NOW,target_day=day)
    assert seen==[("window",day-timedelta(days=34),day),("status",day),("status",day-timedelta(days=1))]
    assert state=={"last_run":"previous"}
    assert result["gas_day"]==day.isoformat()


def test_priority_and_forecast_do_not_claim_outage():
    data=report.project(status(DAY),status(DAY-timedelta(days=1)),NOW)
    r=run(data)
    assert "non inferire assenza" in " ".join(report.priorities(r))
    assert report.forecast_line(r)=="Previsione: non disponibile."
    r.results[Agent.FORECAST]=SimpleNamespace(status="completed",values={"forecast":{"points":[
        {"period":"2026-11-28","estimate":200}],"selection_validation":{
        "status":"evaluated","test_mae":20,"beats_baseline":False,"deterioration":True}}})
    assert "non supera" in report.forecast_line(r)
    assert "riferimento stagionale" in report.priorities(r)[0]


def test_essential_snapshot_keeps_price_period_and_missing_measures():
    from gasops_app.assistant_sources import PRICE
    data=report.project(status(DAY),status(DAY-timedelta(days=1)),NOW)
    r=run(data)
    r.assumptions.update(essential_briefing=True,public_operational_context={
        PRICE:{"status":"available","period":"2026-10-01","unit":"€/MWh","grain":"mese",
               "value":88.3585,"change_pct":12.1}})
    text=" ".join(report.lines(r))
    assert "CMEM,m ARERA: 88,36 €/MWh · 2026-10" in text
    assert "non spot" in text and "+12,1%" in text
    assert "Send-out GNL: non disponibile" in text
    assert "Totale eventi attivi non determinabile" in text
    r.assumptions["public_operational_context"][PRICE]["status"]="stale"
    assert "non recente" in report.price_line(r)


@pytest.mark.parametrize("changes",[
    {"unit":"GWh"},{"grain":"giorno"},{"period":"2026-10-15"},
    {"status":"unavailable"},{"value":float("nan")},
])
def test_essential_price_requires_compatible_monthly_evidence(changes):
    from gasops_app.assistant_sources import PRICE
    r=run({})
    item={"status":"available","period":"2026-10-01","unit":"€/MWh","grain":"mese","value":88.36}
    item.update(changes)
    r.assumptions["public_operational_context"]={PRICE:item}
    assert report.price_line(r)=="CMEM,m ARERA: non disponibile."


def test_essential_price_is_independent_of_daily_snapshot():
    from gasops_app.assistant_sources import MONTHLY
    r=run({"status":"unavailable","gas_day":DAY.isoformat(),"captured_at":NOW.isoformat()})
    r.assumptions.update(essential_briefing=True,public_operational_context={
        MONTHLY:{"price":{"status":"available","period":"2026-10-01","unit":"€/MWh","grain":"mese","value":88.36}}})
    assert "CMEM,m ARERA: 88,36" in " ".join(report.lines(r))
    r.source.kind=Kind.SYNTHETIC
    assert report.price_line(r) is None


@pytest.mark.parametrize("hour",[0,4,5,12,23])
def test_shared_default_is_civil_d_minus_two_across_gas_rollover(hour):
    from gasops_app.gas_calendar import briefing_gas_day,ROME
    from gasops_app.italian_network_page import overview_default_day
    now=datetime(2026,11,30,hour,tzinfo=ROME)
    assert briefing_gas_day(now).isoformat()=="2026-11-28"
    assert overview_default_day(now)==briefing_gas_day(now)


def test_d2_projection_does_not_accept_d1_or_nonconsecutive_comparison():
    from gasops_app.gas_calendar import briefing_gas_day
    day=briefing_gas_day(NOW)
    result=report.project(status(day),status(day-timedelta(days=1)),NOW,target_day=day)
    assert result["gas_day"]==day.isoformat()
    with pytest.raises(ValueError):
        report.project(status(DAY),status(day),NOW,target_day=day)
    with pytest.raises(ValueError):
        report.project(status(day),status(day-timedelta(days=2)),NOW,target_day=day)
