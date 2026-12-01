from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
from types import SimpleNamespace
import pytest
from gasops_app import gas_market_context as c
from gasops_app.terna_power import GENERATION_BASIS_V1
from gasops_app.terna_acceptance import SNAPSHOT
from gasops_app.briefing_market_sources import CACHE
from gasops_app.system_status import Measure,Coverage,BalanceComponent
from gasops_app.acer_market import LNG
from gasops_app.advanced_kpis import historical_scores

NOW=datetime(2026,12,1,11,tzinfo=timezone.utc)
DAY=date(2026,11,29)
AT=NOW-timedelta(hours=1)

def row(day=DAY,metric="Thermal",value=300):
    return {"gas_day":str(day),"metric":metric,"gwh":value,"valid_slots":96,"expected_slots":96,
            "quantity_basis":GENERATION_BASIS_V1} if metric!="load" else {
            "gas_day":str(day),"metric":metric,"gwh":value,"valid_slots":96,"expected_slots":96}

def power(rows,at=AT):
    return {"rows":rows,"acquired":at.isoformat()}

def test_reuses_acceptance_and_background_captures():
    state={SNAPSHOT:power([row(value=300)]),CACHE:{"power":power([row(value=301)],AT+timedelta(minutes=1))}}
    assert c.power_observation(state,"Thermal",DAY,NOW)["value"]==301
    assert c.power_observation({SNAPSHOT:state[SNAPSHOT]},"Thermal",DAY,NOW)["value"]==300

@pytest.mark.parametrize("defect",["legacy","incomplete","duplicate","future","wrong_metric","invalid_slots"])
def test_unqualified_electricity_not_displayed(defect):
    r=row()
    rows=[r];at=AT
    if defect=="legacy":r.pop("quantity_basis")
    elif defect=="incomplete":r["valid_slots"]=95
    elif defect=="duplicate":rows.append(dict(r))
    elif defect=="future":at=NOW+timedelta(seconds=1)
    elif defect=="wrong_metric":r["metric"]="load_forecast"
    else:r.update(valid_slots=95,expected_slots=95)
    assert c.power_observation({SNAPSHOT:power(rows,at)},"Thermal",DAY,NOW) is None

def test_same_time_conflict_not_chosen():
    state={SNAPSHOT:power([row(value=300)]),CACHE:{"power":power([row(value=301)])}}
    assert c.power_observation(state,"Thermal",DAY,NOW) is None

def test_previous_day_explicit_fallback_only_for_default():
    state={SNAPSHOT:power([row(DAY-timedelta(days=1))])}
    assert c.power_observation(state,"Thermal",DAY,NOW) is None
    item=c.power_observation(state,"Thermal",DAY,NOW,allow_previous=True)
    assert item["day"]==DAY-timedelta(days=1) and item["previous"]

def test_gas_measure_not_electricity_and_not_forecast():
    measure=Measure(Decimal("500"),"GWh/d",DAY,"ENTSOG","ENTSOG",retrieved_at=AT,
                    status="historical",freshness="partial",coverage=Coverage(1,1))
    status=SimpleNamespace(gas_day=DAY,components=(BalanceComponent("power","Power","outflow",measure),))
    assert c.gas_power_measure(status,NOW)["value"]==500
    assert c.gas_power_measure(status,NOW)["review"]
    from dataclasses import replace
    status.components=(BalanceComponent("power","Power","outflow",replace(measure,status="estimated")),)
    assert c.gas_power_measure(status,NOW) is None

def test_acer_latest_field_independent_and_historical_cutoff():
    result=LNG(({"date":"2026-11-27","eu":Decimal("80"),"benchmark":Decimal("3")},
                {"date":"2026-11-30","eu":Decimal("81"),"benchmark":None}),AT,"fixture","download ufficiale")
    assert c.acer_observation((result,),"eu",NOW)["day"]==date(2026,11,30)
    assert c.acer_observation((result,),"benchmark",NOW)["day"]==date(2026,11,27)
    assert c.acer_observation((result,),"eu",NOW,last=DAY)["value"]==80
    scores={r.code:r for r in historical_scores(result,NOW)}
    assert scores["lng"].period=="2026-11-30"
    assert scores["lng_spread"].period=="2026-11-27"

def test_civil_preview_only_today_and_correct_basis():
    from gasops_app.terna_wind_native import WIND_MW_BASIS_V1
    today=NOW.date()
    item={"acquired":AT.isoformat(),"rows":[{"civil_day":str(today),"wind_gwh":72,
           "zones":7,"slots_per_zone":96,"quantity_basis":WIND_MW_BASIS_V1}]}
    state={"terna_civil_wind_preview_v1":item}
    assert c.civil_preview(state,"wind",today,NOW)["value"]==72
    assert c.civil_preview(state,"wind",DAY,NOW) is None
    item["rows"][0]["quantity_basis"]="unknown"
    assert c.civil_preview(state,"wind",today,NOW) is None


def test_panel_keeps_gas_first_and_respects_terna_access(monkeypatch):
    from contextlib import nullcontext
    from gasops_app import gas_market_context_page as page
    cards=[];tables=[]
    monkeypatch.setattr(page,"st",SimpleNamespace(subheader=lambda *a:None,
        expander=lambda *a:nullcontext(),dataframe=lambda rows,**kwargs:tables.append(rows),
        caption=lambda *a:None,markdown=lambda *a:None))
    monkeypatch.setattr(page,"kpi_grid",lambda rows:cards.extend(rows))
    monkeypatch.setattr(page,"info",lambda *a:None)
    monkeypatch.setattr(page,"cached_lng",lambda *a:None)
    measure=Measure(Decimal("500"),"GWh/d",DAY,"ENTSOG","ENTSOG",retrieved_at=AT,
                    status="historical",freshness="fresh",coverage=Coverage(1,1))
    status=SimpleNamespace(gas_day=DAY,components=(BalanceComponent("power","Power","outflow",measure),))
    result=LNG(({"date":"2026-11-30","eu":Decimal("81")},),AT,"fixture","download ufficiale")
    state={SNAPSHOT:power([row()]),"acer_lng_result_v1":result}
    page.panel(status,state,None,NOW,current=True,terna_allowed=True)
    assert [r[0] for r in cards]==["Gas per centrali elettriche","Prezzo GNL europeo"]
    assert [r[2] for r in cards]==["GWh gas/d","€/MWh"]
    assert any("Produzione termoelettrica" in r["Indicatore"] and r["Unità"]=="GWh elettrici" for table in tables for r in table)
    cards.clear();tables.clear()
    page.panel(status,state,None,NOW,current=True,terna_allowed=False)
    assert [r[0] for r in cards]==["Gas per centrali elettriche","Prezzo GNL europeo"]
    assert not any("Produzione termoelettrica" in r["Indicatore"] for table in tables for r in table)
