from datetime import date,timedelta,datetime,timezone
from decimal import Decimal as D
from dataclasses import replace
import json
import pytest
import pandas as pd
from gasops_app.system_status import Measure,Coverage,build_status,StatusPolicy
from gasops_app.italian_network import load_network_assets
from gasops_app.storage_intelligence import analyze,SOURCE,SCOPE,FIELDS
from gasops_app.operational_snapshot import freeze,state_export
from gasops_app.gas_calendar import gas_day_bounds

DAY=date(2026,11,27)
NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)

def fixture(day=DAY,now=NOW):
    values={"stock":D(100),"capacity":D(125),"fill":D(80),"withdrawal":D(120),"injection":D(20)}
    return {d:{k:Measure(v if k!="stock" else v+D(i),FIELDS[k],d,SOURCE,"GIE AGSI+",
             retrieved_at=now-timedelta(hours=1),status="historical",freshness="fresh",scope=SCOPE,
             coverage=Coverage(1,1)) for k,v in values.items()}
            for i in range(8) for d in (day-timedelta(days=i),)}

def test_inventory_and_flow_separated_with_exact_endpoints():
    r=analyze(DAY,NOW,fixture())
    assert r["stock_delta_d1_twh"]=="-1" and r["stock_delta_d7_twh"]=="-7"
    assert r["current"]["fill_calculated_pct"]=="80"
    assert r["net_mean_7d_gwh_d"]=="100" and r["net_days_qualified"]==7
    assert r["current"]["net_withdrawal_calculated_gwh_d"]=="100"
    assert r["linepack"]["physical_delta_gwh"] is None
    json.dumps(r,allow_nan=False)

@pytest.mark.parametrize("changes",[{"freshness":"stale"},{"status":"estimated"},{"scope":"UE"},
    {"unit":"GWh"},{"coverage":Coverage(0,1)},{"retrieved_at":NOW+timedelta(seconds=1)},
    {"gas_day":DAY-timedelta(days=1)}])
def test_bad_current_stock_not_used(changes):
    h=fixture();h[DAY]["stock"]=replace(h[DAY]["stock"],**changes)
    r=analyze(DAY,NOW,h)
    assert r["current"]["values"]["stock"] is None and r["stock_delta_d7_twh"] is None
    assert r["current"]["fill_calculated_pct"] is None
    assert r["net_mean_7d_gwh_d"]=="100"

def test_missing_intermediate_flow_blocks_weekly_mean_not_endpoint_delta():
    h=fixture();del h[DAY-timedelta(days=2)]["injection"]
    r=analyze(DAY,NOW,h)
    assert r["net_days_qualified"]==6 and r["net_mean_7d_gwh_d"] is None
    assert r["stock_delta_d7_twh"]=="-7"

def test_zero_capacity_and_negative_net_no_inferred_limits():
    h=fixture();h[DAY]["capacity"]=replace(h[DAY]["capacity"],value=D(0))
    h[DAY]["injection"]=replace(h[DAY]["injection"],value=D(130))
    r=analyze(DAY,NOW,h)
    assert r["current"]["fill_calculated_pct"] is None
    assert r["current"]["net_withdrawal_calculated_gwh_d"]=="-10"

def test_dst_week_mean_withheld():
    d=date(2026,10,26);now=gas_day_bounds(d)[1]+timedelta(hours=1)
    r=analyze(d,now,fixture(d,now))
    assert r["net_days_qualified"]==7 and r["net_mean_7d_gwh_d"] is None
    assert r["net_mean_reason"]=="durata_giorno_diversa"

def test_integration_exact_day_no_stock_fallback_and_archive():
    rows=[{"gas_day":DAY-timedelta(days=i),"status":"C","stock_twh":100+i,
           "capacity_twh":125,"fill_pct":(100+i)/125*100,"withdrawal_gwh_d":120,
           "injection_gwh_d":20,"review":False,"flow_review":False} for i in range(8)]
    state={"AGSI+_IT":{"result":{"scope":"IT","frame":pd.DataFrame(rows),"acquired":NOW-timedelta(hours=1)}}}
    n=load_network_assets();p=StatusPolicy()
    status=build_status(n,(),state,NOW,gas_day=DAY,policy=p)
    assert status.storage_intelligence["stock_delta_d7_twh"]=="-7"
    live=freeze(status,NOW,"live_cache",p)
    assert json.loads(state_export(live))["storage_intelligence"]["current"]["values"]["stock"]=="100"
    assert freeze(status,NOW,"bundled_archive",p).storage_intelligence=={}
    state["AGSI+_IT"]["result"]["frame"]=pd.DataFrame(rows[1:])
    status=build_status(n,(),state,NOW,gas_day=DAY,policy=p)
    assert status.storage_level.value is not None
    assert status.storage_intelligence["current"]["values"]["stock"] is None
    assert status.storage_intelligence["stock_delta_d1_twh"] is None
