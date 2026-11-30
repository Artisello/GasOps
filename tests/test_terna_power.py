from datetime import date,datetime,timedelta,timezone
from decimal import Decimal as D
import pytest
from gasops_app import terna_power as t

DAY=date(2025,10,25)
NOW=datetime(2026,11,18,12,tzinfo=timezone.utc)


def generation(day=DAY,field="Thermal"):
    start,end=t._start(day),t._start(day+timedelta(days=1))
    rows=[]
    for i in range(int((end-start).total_seconds()/3600)):
        local=(start+timedelta(hours=i)).astimezone(t.ROME)
        rows.append({"date":local.strftime("%Y-%m-%d %H:%M:%S"),"date_tz":"Europe/Rome",
                     "date_offset":local.isoformat()[-6:],"actual_generation_GWh":"2","primary_source":field})
    return rows


def payload(rows,key="actual_generation"):
    return {"result":{"status":"Completed"},key:rows}


def test_annual():
    rows=t.annual_rows()
    assert len(rows)==17
    v={r["metric"]:r["value"] for r in rows}
    assert v["gas_gross"]==D("126.9")
    assert v["production_for_consumption"]+v["net_imports"]==v["demand"]


def test_dst_and_missing():
    rows=generation()
    assert len(rows)==25
    out=t.parse_power(payload(rows),"generation",DAY,DAY)
    thermal=next(r for r in out if r["metric"]=="Thermal")
    assert thermal["gwh"]==50 and thermal["expected_slots"]==25
    assert next(r for r in out if r["metric"]=="Wind")["gwh"] is None
    out=t.parse_power(payload(rows[:-1]+generation(field="Wind")),"generation",DAY,DAY)
    assert out[0]["gwh"] is None and out[0]["valid_slots"]==24


def test_conflict_and_invalid_offset():
    rows=generation()
    with pytest.raises(ValueError):
        t.parse_power(payload(rows+[dict(rows[0],actual_generation_GWh="3")]),"generation",DAY,DAY)
    with pytest.raises(ValueError):
        t.parse_power(payload([dict(rows[0],date_offset="+03:00")]),"generation",DAY,DAY)


def test_quarter_hour_conversion():
    d=date(2025,11,1)
    rows=[]
    for i in range(96):
        local=(t._start(d)+timedelta(minutes=15*i)).astimezone(t.ROME)
        rows.append({"date":local.strftime("%Y-%m-%d %H:%M:%S"),"date_tz":"Europe/Rome",
           "date_offset":local.isoformat()[-6:],"bidding_zone":"Italy","total_load_MW":"1000",
           "forecast_total_load_MW":"1100"})
    out=t.parse_power(payload(rows,"total_load"),"load",d,d)
    assert out[0]["gwh"]==24 and out[1]["gwh"]==D("26.4")


def test_pairs_and_bounds():
    rows=[]
    for i in range(7):
        day=DAY+timedelta(days=i)
        slots=t.expected_slot_counts(day,"Thermal")[0]
        rows.append({"gas_day":str(day),"metric":"Thermal","gwh":D(i+1),
                     "valid_slots":slots,"expected_slots":slots})
    gas={r["gas_day"]:float(r["gwh"])*2 for r in rows}
    pairs=t.paired(rows,gas)
    assert t.correlation(pairs)==pytest.approx(1)
    assert t.correlation(pairs[:6]) is None
    assert t.correlation([dict(r,sr_gas_gwh=1) for r in pairs]) is None
    assert t.dates(DAY,DAY,NOW)["dateTo"]=="26/10/2025"
    with pytest.raises(ValueError):
        t.dates(DAY,DAY+timedelta(days=14),NOW)
    with pytest.raises(ValueError):
        t.dates(NOW.date(),NOW.date(),NOW)


def test_no_redirect_or_token_leak(monkeypatch):
    calls=[]
    def fake(method,url,**kwargs):
        calls.append((method,url,kwargs))
        return {"access_token":"abc","token_type":"bearer"}
    monkeypatch.setattr(t,"_json_request",fake)
    assert t.get_token("id","secret")=="abc"
    assert calls[0][1]==t.TOKEN
    assert calls[0][2]["data"]["grant_type"]=="client_credentials"


@pytest.mark.parametrize("coverage",[{},{"valid_slots":96,"expected_slots":96},
                                      {"valid_slots":100,"expected_slots":100}])
def test_pairs_exclude_unverified_generation_basis(coverage):
    rows=[{"gas_day":str(DAY+timedelta(days=i)),"metric":"Thermal","gwh":D(i+1),**coverage}
          for i in range(7)]
    gas={r["gas_day"]:float(r["gwh"])*2 for r in rows}
    assert t.paired(rows,gas)==[]
    assert t.correlation(t.paired(rows,gas)) is None


def comparison_fixture():
    first=date(2026,11,15)
    values=[1,3,2,7,5,9,8,12,10,14]
    rows=[{"gas_day":str(first+timedelta(days=i)),"metric":"Thermal",
           "gwh":D(v),"valid_slots":24,"expected_slots":24} for i,v in enumerate(values)]
    power={"first":str(first),"last":rows[-1]["gas_day"],"rows":rows,
           "acquired":"2026-11-30T12:00:00+00:00"}
    gas={"gas":{r["gas_day"]:2*float(r["gwh"]) for r in rows},
         "failed":False,"metadata_warning":False,"acquired":"2026-11-30T12:00:00+00:00"}
    return power,gas


def test_power_gas_review_matches_levels_and_daily_changes():
    power,gas=comparison_fixture()
    result=t.power_gas_review(power,gas)
    assert len(result["pairs"])==result["expected_days"]==10
    assert result["missing_days"]==[]
    assert result["change_n"]==9
    assert result["level_r"]==pytest.approx(1)
    assert result["change_r"]==pytest.approx(1)
    assert not result["predictive_validated"] and not result["publication_verified"]


@pytest.mark.parametrize("defect",["duplicate","incomplete","negative","nan","legacy_quarter","wrong_slots"])
def test_power_gas_review_excludes_bad_thermal_days(defect):
    power,gas=comparison_fixture()
    row=power["rows"][4]
    if defect=="duplicate":power["rows"].append(dict(row))
    elif defect=="incomplete":row["valid_slots"]=23
    elif defect=="negative":row["gwh"]=-1
    elif defect=="nan":row["gwh"]=float("nan")
    elif defect=="legacy_quarter":row.update(valid_slots=96,expected_slots=96)
    else:row.update(valid_slots=23,expected_slots=23)
    result=t.power_gas_review(power,gas)
    assert len(result["pairs"])==9
    assert result["missing_days"]==[row["gas_day"]]
    assert result["change_n"]==7
    assert result["change_r"]==pytest.approx(1)


@pytest.mark.parametrize("field,value",[("failed",True),("metadata_warning",True),("metadata_warning",None)])
def test_shared_power_gas_gate_suppresses_kpi_for_unverified_gas(field,value):
    from gasops_app.advanced_kpis import power_scores
    power,gas=comparison_fixture()
    gas[field]=value
    review=t.power_gas_review(power,gas)
    assert review["reason"]=="gas_source_not_clear"
    assert review["pairs"]==[] and review["level_r"] is None
    score=power_scores({"power":power,"gas":gas})[0]
    assert score.value is None
    assert "fonte ENTSOG da verificare" in score.coverage


def test_power_gas_missing_gas_value_is_not_zero_or_bridged():
    power,gas=comparison_fixture()
    missing=power["rows"][4]["gas_day"]
    gas["gas"].pop(missing)
    review=t.power_gas_review(power,gas)
    assert review["missing_days"]==[missing]
    assert review["change_n"]==7


def test_power_gas_kpi_uses_same_eligible_pairs():
    from gasops_app.advanced_kpis import power_scores
    power,gas=comparison_fixture()
    review=t.power_gas_review(power,gas)
    score=power_scores({"power":power,"gas":gas})[0]
    assert score.value==review["level_r"]
    assert "10/10" in score.coverage
