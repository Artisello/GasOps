from datetime import date,timedelta,datetime,timezone
from decimal import Decimal as D
from dataclasses import replace
from types import SimpleNamespace
import json
import pytest
from gasops_app.finance import SecurityScenarioCase,StressDatum
from gasops_app.gas_calendar import gas_day_bounds
from gasops_app.winter_security import matrix,qualified_case
from gasops_app.italian_network import load_network_assets,security_entries,Observation
from gasops_app.system_status import build_status

DAY=date(2026,11,27)
START,STOP=gas_day_bounds(DAY)
NOW=STOP+timedelta(hours=4)
POINT="IT-TSO-0001ITP-00093entry"

def fixture():
    values={POINT:100,"lng":20,"storage":10,"production":5,"demand":120,"exports":5,"injection":0}
    return SecurityScenarioCase(gas_day=DAY,reference_time=NOW,entry_keys=(POINT,),
        inputs=tuple(StressDatum(key=k,value=v,source_id="fixture:"+k,period_from=START,period_to=STOP,
                      retrieved_at=NOW-timedelta(hours=1)) for k,v in values.items()))

def row(data,key):return next(r for r in data["rows"] if r["id"]==key)

def remove(case,*keys):return case.model_copy(update={"inputs":tuple(i for i in case.inputs if i.key not in keys)})

def test_combined_contributions_and_existing_model_balance():
    data=matrix(fixture())
    r=row(data,"combined")
    # 12 demand + 15 border + 4 LNG + 2 storage.
    assert r["increment"]==D(33) and r["known_increment"]==D(33)
    assert r["affected_valid"]==r["affected_expected"]==4
    assert r["baseline_balance"]==10 and r["scenario_balance"]==-23
    assert row(data,"cold")["increment"]==12
    assert row(data,"imports")["increment"]==20
    assert row(data,"lng")["increment"]==5
    assert not data["national_balance_certified"]
    json.dumps(data,default=str,allow_nan=False)

def test_missing_production_does_not_hide_qualified_increment_or_create_balance():
    r=row(matrix(remove(fixture(),"production")),"combined")
    assert r["increment"]==33 and r["scenario_balance"] is None and r["baseline_balance"] is None

def test_missing_affected_component_never_zero_or_total():
    r=row(matrix(remove(fixture(),"storage")),"combined")
    assert r["increment"] is None and r["known_increment"]==31
    assert r["status"]=="partial" and r["affected_valid"]==3
    assert next(g for g in r["contributions"] if g["group"]=="stoccaggi")["missing"]==["storage"]
    empty=row(matrix(remove(fixture(),*tuple(i.key for i in fixture().inputs))),"combined")
    assert empty["known_increment"] is None and empty["status"]=="unavailable"

def test_partial_border_perimeter_retains_only_known_subtotal():
    other="IT-TSO-0001ITP-00008entry"
    case=fixture().model_copy(update={"entry_keys":(POINT,other)})
    r=row(matrix(case),"imports")
    assert r["increment"] is None and r["known_increment"]==20
    assert r["affected_valid"]==1 and r["affected_expected"]==2

@pytest.mark.parametrize("classification",["FORECAST","ASSUMPTION"])
def test_no_forecast_or_assumed_baseline(classification):
    case=fixture()
    case=case.model_copy(update={"inputs":tuple(i.model_copy(update={"classification":classification}) for i in case.inputs)})
    with pytest.raises(ValueError):matrix(case)

@pytest.mark.parametrize("publication,partial,failed,expected",[
    ("Confirmed",False,False,True),("Provisional",False,False,False),
    ("Confirmed",True,False,False),("Confirmed",False,True,False)])
def test_qualified_adapter_requires_confirmed_complete_point(publication,partial,failed,expected):
    n=load_network_assets();b=security_entries(n)[0]
    acquired=NOW-timedelta(hours=1)
    o=Observation(b.infrastructure_id,b.point_direction,"Physical Flow",D(100),"GWh/d",START,STOP,DAY,
                  acquired,(STOP+timedelta(hours=1)).isoformat(),"ENTSOG","https://transparency.entsog.eu/",
                  "fixture","valid",publication)
    snap=SimpleNamespace(point_direction=b.point_direction,records=(o,),first=DAY,last=DAY,acquired=acquired,
                         partial=partial,failed=failed)
    status=build_status(n,(snap,),{},NOW,gas_day=DAY)
    case,reasons=qualified_case(n,(snap,),status,NOW)
    assert (b.point_direction in {i.key for i in case.inputs})==expected
    assert (b.point_direction not in reasons)==expected
    assert "production" in reasons


@pytest.mark.parametrize("changes",[{"quality":"stale"},{"response_partial":True},{"complete":False},
    {"observed_at":NOW}])
def test_direct_matrix_withholds_unsuitable_inputs(changes):
    case=fixture()
    case=case.model_copy(update={"inputs":tuple(i.model_copy(update=changes) if i.key=="storage" else i for i in case.inputs)})
    data=matrix(case)
    r=row(data,"combined")
    assert r["increment"] is None and r["known_increment"]==31
    assert data["excluded"]["storage"]=="base_non_qualificata"
