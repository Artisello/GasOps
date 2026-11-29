from datetime import date,datetime,timedelta,timezone
from decimal import Decimal as D
from dataclasses import replace
import json
import pytest
from gasops_app.system_status import Measure,Coverage,build_status,StatusPolicy
from gasops_app.early_warning import screen
from gasops_app.italian_network import load_network_assets
from gasops_app.operational_snapshot import freeze,state_export
from gasops_app.gas_calendar import gas_day_bounds

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=date(2026,11,28)
PREV=DAY-timedelta(days=1)

def measure(day,value=100,**kw):
    data=dict(value=D(str(value)) if value is not None else None,unit="GWh/d",gas_day=day,
              source_id="fixture",source="fixture",scope="mapped",status="historical",freshness="fresh",
              coverage=Coverage(3,3),retrieved_at=NOW-timedelta(hours=1))
    data.update(kw)
    return Measure(**data)

def row(data,key):
    return next(r for r in data["rows"] if r["id"]==key)

@pytest.mark.parametrize("value,expected",[(130,"high"),(70,"high"),(115,"watch"),(85,"watch"),(114,"normal"),(0,"high")])
def test_signed_exact_d1_and_thresholds(value,expected):
    result=screen(DAY,NOW,{"demand":measure(DAY,value)},{"demand":measure(PREV)},{})
    r=row(result,"demand")
    assert r["state"]==expected and D(r["score"])==D(value)-100
    assert sum(result["counts"].values())==7 and result["counts"]["unknown"]==6
    assert not result["national_balance_reconciled"]

@pytest.mark.parametrize("defect",[
    {"gas_day":DAY-timedelta(days=2)},{"freshness":"partial"},{"freshness":"stale"},{"status":"estimated"},
    {"coverage":Coverage(1,3)},{"source_id":"other"},{"scope":"different"},{"unit":"TWh"},
    {"retrieved_at":NOW+timedelta(seconds=1)},{"value":None},{"value":D("0")},
])
def test_unqualified_or_zero_comparator_never_green(defect):
    result=screen(DAY,NOW,{"demand":measure(DAY)},{"demand":replace(measure(PREV),**defect)},{})
    r=row(result,"demand")
    assert r["state"]=="unknown" and r["score"] is None
    assert r["value"]=="100"  # current observation is qualified, comparison is not

def test_withdrawal_seven_days_only_excludes_target():
    hist={DAY-timedelta(days=i):measure(DAY-timedelta(days=i),100) for i in range(1,8)}
    hist[DAY]=measure(DAY,9999)
    hist[DAY-timedelta(days=8)]=measure(DAY-timedelta(days=8),9999)
    result=screen(DAY,NOW,{"withdrawal":measure(DAY,150)}, {},hist)
    r=row(result,"withdrawal")
    assert r["state"]=="high" and D(r["score"])==D("1.5") and r["baseline_n"]==7
    del hist[DAY-timedelta(days=3)]
    r=row(screen(DAY,NOW,{"withdrawal":measure(DAY,150)}, {},hist),"withdrawal")
    assert r["state"]=="unknown" and r["baseline_n"]==6 and r["score"] is None

def test_dst_and_active_day_withheld():
    day=date(2026,10,24)
    now=gas_day_bounds(day)[1]+timedelta(hours=1)
    current=replace(measure(day),retrieved_at=now)
    previous=replace(measure(day-timedelta(days=1)),retrieved_at=now)
    r=row(screen(day,now,{"demand":current},{"demand":previous},{}),"demand")
    assert r["state"]=="unknown" and r["baseline_issues"][0]["reason"]=="durata_giorno_diversa"
    active=DAY+timedelta(days=1)
    r=row(screen(active,NOW,{"demand":measure(active)},{"demand":measure(DAY)},{}),"demand")
    assert r["state"]=="unknown" and r["reason"]=="giorno_non_concluso"

def test_snapshot_contains_monitor_and_archive_is_excluded():
    p=StatusPolicy()
    status=build_status(load_network_assets(),(),{},NOW,gas_day=DAY,policy=p)
    assert status.early_warning["counts"]["unknown"]==7
    live=freeze(status,NOW,"live_cache",p)
    assert json.loads(state_export(live))["early_warning"]["counts"]["unknown"]==7
    assert freeze(status,NOW,"bundled_archive",p).early_warning=={}

def test_integration_storage_from_existing_gie_window():
    import pandas as pd
    rows=[{"gas_day":DAY-timedelta(days=i),"status":"C","withdrawal_gwh_d":160 if i==0 else 100,
           "stock_twh":100,"injection_gwh_d":0,"flow_review":False,"review":False} for i in range(8)]
    state={"AGSI+_IT":{"result":{"scope":"IT","frame":pd.DataFrame(rows),"acquired":NOW-timedelta(hours=1)}}}
    status=build_status(load_network_assets(),(),state,NOW,gas_day=DAY)
    r=row(status.early_warning,"withdrawal")
    assert r["state"]=="high" and D(r["score"])==D("1.6")
