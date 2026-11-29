from datetime import date,timedelta
from decimal import Decimal as D
from dataclasses import replace
import pandas as pd
import pytest
from gasops_app.imbalance_valuation import quantity,manual_reference,value,gme_references
from gasops_app.jarvis_archive import Record,parse_extract,template
from gasops_app.gas_calendar import gas_day_bounds

DAY=date(2026,11,27)
START,STOP=gas_day_bounds(DAY)
NOW=STOP+timedelta(days=2)
def actual(**kw):
    d=dict(family="balance",gas_day=DAY,published_at=STOP+timedelta(hours=1),
           stage="definitive",scope="SRG",metric="system_imbalance_reported",unit="GWh",
           value=D("-12.5"),report_ref="Public report")
    d.update(kw);return Record(**d)
def state(*records):
    return {"jarvis_aggregate_archive_v1":{"records":records}}
def ref(p=80):
    return manual_reference(DAY,DAY,p,"Authorized gas daily index",authorized=True)

def test_signed_value_and_magnitude_not_settlement():
    q=quantity(state(actual()),DAY,NOW,"reported")
    r=value(q,ref())
    assert q["value_mwh"]==D("-12500")
    assert r["signed_eur"]==D("-1000000") and r["magnitude_eur"]==D("1000000")
    assert not r["settlement"]
    assert value(q,ref(-80))["signed_eur"]==D("1000000")

@pytest.mark.parametrize("changes",[{"metric":"balance_reported"},{"metric":"injections"},{"unit":"Sm3"},
    {"published_at":START},{"published_at":NOW+timedelta(seconds=1)},{"gas_day":DAY-timedelta(days=1)},
    {"scope":"OTHER"}])
def test_unqualified_quantity_not_used(changes):
    assert value(quantity(state(actual(**changes)),DAY,NOW,"reported"),ref()) is None

def test_latest_conflict_no_fallback_and_provisional_label():
    a=actual(stage="provisional")
    assert quantity(state(a),DAY,NOW,"reported")["status"]=="declared_provisional"
    assert quantity(state(a,replace(a,value=D(5))),DAY,NOW,"reported")["status"]=="conflict"
    assert quantity(state(a,replace(a,unit="MWh")),DAY,NOW,"reported")["status"]=="conflict"

def test_sas_not_actual_and_latest_missing_not_backfilled():
    frame=pd.DataFrame([{"gas_day":DAY,"published_at":START+timedelta(hours=1),"sas_gwh":-4},
                        {"gas_day":DAY,"published_at":START+timedelta(hours=2),"sas_gwh":None}])
    s={"jarvis_public_snapshot_v1":{"versions":frame}}
    assert quantity(s,DAY,NOW,"expected")["value_mwh"] is None
    assert quantity(s,DAY,NOW,"reported")["value_mwh"] is None
    s["jarvis_public_snapshot_v1"]["versions"]=frame.iloc[:1]
    q=quantity(s,DAY,NOW,"expected")
    assert q["status"]=="declared_expected" and value(q,ref())["signed_eur"]==-320000

def test_exact_price_date_and_authorization():
    assert manual_reference(DAY,DAY,80,"Index") is None
    assert manual_reference(DAY,DAY-timedelta(days=1),80,"Index",authorized=True) is None
    assert manual_reference(DAY,DAY,"NaN","Index",authorized=True) is None
    assert value(quantity(state(actual()),DAY,NOW,"reported"),{**ref(),"day":DAY-timedelta(days=1)}) is None

@pytest.mark.parametrize("label",["CMEM,m","PUN Index","Prezzo mensile gas","Elettricita"])
def test_obvious_incompatible_reference(label):
    assert manual_reference(DAY,DAY,80,label,authorized=True) is None

def test_gme_default_denied_and_exact_available_only():
    item={"kind":"igi","segment":"IGI","origin":"api","first":DAY,"last":DAY,
          "acquired":NOW-timedelta(minutes=20),"rows":[{"FlowDate":str(DAY),"Price":D(80),"Product":"IG Index"}]}
    cache={("igi","IGI"):item}
    assert gme_references(cache,{},DAY,NOW)==[]
    refs=gme_references(cache,{},DAY,NOW,authorized=True)
    assert len(refs)==1 and refs[0]["value"]==80
    item["acquired"]=NOW-timedelta(hours=13)
    assert gme_references(cache,{},DAY,NOW,authorized=True)==[]

def test_import_contract_only_energy_after_close():
    row=f"balance,{DAY},{(STOP+timedelta(hours=1)).isoformat()},definitive,SRG,system_imbalance_reported,GWh,-12.5,Public report"
    raw=(template()+row+"\n").encode()
    assert parse_extract(raw,now=NOW)[0].metric=="system_imbalance_reported"
    for bad in (row.replace(",GWh,",",Sm3,"),row.replace((STOP+timedelta(hours=1)).isoformat(),START.isoformat())):
        with pytest.raises(ValueError):parse_extract((template()+bad+"\n").encode(),now=NOW)
