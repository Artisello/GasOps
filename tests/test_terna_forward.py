from datetime import datetime,date,timedelta,timezone
import pandas as pd
import pytest
from gasops_app.terna_forward import parse,merge,paired,join_forward,REQUIRED,STATE,outlook
from gasops_app.entsog import _start

DAY=date(2026,11,19)
NOW=datetime(2026,11,18,12,tzinfo=timezone.utc)

def payload(kind):
    from gasops_app.data import ROME
    rows=[]
    for t in pd.date_range(_start(DAY),_start(DAY+timedelta(days=1)),freq="h",inclusive="left"):
        local=t.astimezone(ROME)
        for zone in sorted(REQUIRED):
            rows.append({"reference_date":local.strftime("%Y-%m-%d %H:%M:%S"),"offset":"+01:00","date_tz":"Europe/Rome",
                         "session_type":"MSD1","zone":zone,"load_MW":"1000" if kind=="load" else "100",
                         "prevision_date":"2026-11-18 09:00:00","publication_date":"2026-11-18"})
    return {"result":{"status":"Completed"},"forecast_load":rows}


def test_full_coverage_and_partial_proxy():
    l=parse(payload("load"),"load",DAY,DAY,NOW)
    w=parse(payload("wind"),"wind",DAY,DAY,NOW)
    assert l[0]["gwh"]==168 and w[0]["gwh"]==pytest.approx(16.8)
    b={"acquired":NOW.isoformat(),"first":str(DAY),"last":str(DAY),"session":"MSD1","rows":l+w}
    assert paired(b)[0]["load_minus_wind_gwh"]==pytest.approx(151.2)
    assert merge([], [b,b], NOW)==[b]
    assert outlook({STATE:[b]},NOW)["n"]==1
    p=payload("wind");p["forecast_load"].pop()
    assert parse(p,"wind",DAY,DAY,NOW)==[]
    p=payload("load");p["forecast_load"].append({**p["forecast_load"][0],"load_MW":"500"})
    assert parse(p,"load",DAY,DAY,NOW)==[]


def test_forward_cutoff_and_no_backfill_leakage():
    b={"acquired":NOW.isoformat(),"first":str(DAY),"last":str(DAY),"session":"MSD1",
       "rows":parse(payload("load"),"load",DAY,DAY,NOW)+parse(payload("wind"),"wind",DAY,DAY,NOW)}
    d=pd.DataFrame({"origin":[pd.Timestamp("2026-11-18")]},index=[pd.Timestamp(DAY)])
    result,cols=join_forward(d,[b],pd.Timestamp("2026-11-20"))
    assert result[cols].notna().all(axis=None)
    late={**b,"acquired":"2026-11-18T15:01:00+00:00"}
    result,cols=join_forward(d,[late],pd.Timestamp("2026-11-20"))
    assert result[cols].isna().all(axis=None)


def test_partial_outlook_remains_visible_without_proxy():
    b={"acquired":NOW.isoformat(),"first":str(DAY),"last":str(DAY),"session":"MSD1","rows":parse(payload("load"),"load",DAY,DAY,NOW)}
    fact=outlook({STATE:[b]},NOW)
    assert fact["points"]==[{"day":str(DAY),"load":168.0}]
    assert paired(b)==[]


def test_forecast_missing_zone_and_publication_evidence():
    p=payload("wind")
    missing_zone=sorted(REQUIRED)[0]
    p["forecast_load"]=[r for r in p["forecast_load"] if r["zone"]!=missing_zone]
    p["forecast_load"][0]["prevision_date"]="invalid-provider-timestamp"
    evidence={}
    assert parse(p,"wind",DAY,DAY,NOW,evidence=evidence)==[]
    assert evidence["rejected_by_reason"]["publication_timestamp"]==1
    assert evidence["days"][0]["valid_slots_by_zone"][missing_zone]==0
    assert evidence["days"][0]["expected_slots_per_zone"]==24
    assert not evidence["days"][0]["complete"]
    import json
    assert "invalid-provider-timestamp" not in json.dumps(evidence)


@pytest.mark.parametrize("kind",["load","wind"])
def test_forecast_complete_quarter_hour_grid(kind):
    from gasops_app.data import ROME
    p=payload(kind)
    rows=[]
    for r in p["forecast_load"]:
        t=datetime.fromisoformat(r["reference_date"])
        for minute in (0,15,30,45):
            rows.append(dict(r,reference_date=(t+timedelta(minutes=minute)).strftime("%Y-%m-%d %H:%M:%S")))
    p["forecast_load"]=rows
    evidence={}
    out=parse(p,kind,DAY,DAY,NOW,evidence=evidence)
    assert out[0]["minutes"]==15 and out[0]["slots"]==96
    assert out[0]["gwh"]==pytest.approx(168 if kind=="load" else 16.8)
    assert evidence["days"][0]["complete"]
    assert evidence["accepted_zone_slots"]==672


def test_rejected_subhour_value_cannot_downgrade_to_hourly():
    p=payload("load")
    r=dict(p["forecast_load"][0],reference_date="2026-11-19 06:15:00",load_MW="bad")
    p["forecast_load"].append(r)
    evidence={}
    assert parse(p,"load",DAY,DAY,NOW,evidence=evidence)==[]
    assert evidence["days"][0]["minutes"]==15
    assert evidence["rejected_by_reason"]["invalid_value"]==1


def test_probe_exports_schema_failure_as_http_200(monkeypatch):
    from gasops_app import terna_diagnostics as diag,terna_power as power
    monkeypatch.setattr(power,"get_token",lambda *a:"test-token")
    monkeypatch.setattr(power,"_json_request",lambda *a,**k:{
        "result":{"status":"Completed"},"unknown_provider_key":[{"secret_value":"private"}]})
    r=diag.probe("id","secret","Wind Production Forecast",now=NOW)
    assert r["status"]=="HTTP 200"
    assert r["forecast_diagnostic"]["schema"]=="missing_or_invalid_array"
    assert r["forecast_diagnostic"]["other_array_count"]==1
    assert "unknown_provider_key" not in str(r) and "secret_value" not in str(r)


def test_acquire_retains_http_200_schema_failure_and_other_valid_service(monkeypatch):
    from gasops_app import terna_forward as f
    monkeypatch.setattr(f,"get_token",lambda *a:"test-token")
    monkeypatch.setattr(f,"_json_request",lambda method,url,**kw:payload("load") if url==f.LOAD else {
        "result":{"status":"Completed"}})
    evidence={}
    batch,notes=f.acquire("id","secret",DAY,DAY,NOW,lambda:NOW,service_records=evidence)
    assert len(batch["rows"])==1 and batch["rows"][0]["metric"]=="load"
    assert notes
    assert evidence["Wind Production Forecast"]["http_status"]==200
    assert evidence["Wind Production Forecast"]["forecast_diagnostic"]["schema"]=="missing_or_invalid_array"
    assert evidence["Load Forecast"]["forecast_diagnostic"]["days"][0]["complete"]


def civil_load(day=DAY,days=1):
    """Match the live 672-row response: seven zones, 96 civil slots."""
    from gasops_app.data import ROME
    from datetime import time
    start=datetime.combine(day,time.min,ROME).astimezone(timezone.utc)
    end=datetime.combine(day+timedelta(days=days),time.min,ROME).astimezone(timezone.utc)
    rows=[]
    for t in pd.date_range(start,end,freq="15min",inclusive="left"):
        local=t.astimezone(ROME)
        for zone in sorted(REQUIRED):
            rows.append({"reference_date":local.strftime("%Y-%m-%d %H:%M:%S"),
                "offset":local.isoformat()[-6:],"date_tz":"Europe/Rome",
                "session_type":"MSD1","zone":zone,"load_MW":"1000"})
    return {"result":{"status":"Completed"},"forecast_load":rows}


def test_civil_day_is_not_complete_gas_day():
    from gasops_app.terna_forward import missing_next_civil_tail
    evidence={}
    assert parse(civil_load(),"load",DAY,DAY,NOW,evidence=evidence)==[]
    assert evidence["received"]==672
    assert evidence["rejected_by_reason"]=={"outside_window":168}
    assert evidence["civil_days"][0]["complete"]
    day=evidence["days"][0]
    assert set(day["valid_slots_by_zone"].values())=={72}
    assert set(day["next_civil_day_valid_by_zone"].values())=={0}
    assert missing_next_civil_tail(evidence,DAY)


@pytest.mark.parametrize("day,hours",[(date(2026,12,4),24),(date(2026,3,29),23),(date(2026,10,25),25)])
def test_automatic_recovery_keeps_civil_only_response_without_extra_fetch_or_model_promotion(monkeypatch,day,hours):
    from gasops_app import terna_recovery as recovery,terna_forward as f,terna_history
    from gasops_app import terna_civil_availability as civil
    from gasops_app.briefing_market_sources import CACHE
    now=datetime.combine(day,datetime.min.time(),timezone.utc)+timedelta(hours=12)
    monkeypatch.setattr(terna_history,"sync_private",lambda *a:([],"unavailable"))
    monkeypatch.setattr(f,"get_token",lambda *a:"fixture")
    calls=[]
    def request(method,url,**kw):
        calls.append((url,kw["params"]))
        return civil_load(day) if url==f.LOAD else {"result":{"status":"Completed"}}
    monkeypatch.setattr(f,"_json_request",request)
    result=recovery.acquire("fixture","fixture",("forward",),clock=lambda:now)
    assert [url for url,_ in calls]==[f.LOAD,f.WIND]
    assert all(p=={"dateFrom":day.strftime("%d/%m/%Y"),
                   "dateTo":(day+timedelta(days=2)).strftime("%d/%m/%Y"),"sessionType":"MSD1"} for _,p in calls)
    assert not result["items"]  # A civil day cannot fill the missing 00–06 tail.
    assert result["attempts"]["forward"]["outcome"]=="partial"
    assert result["attempts"]["forward"]["civil_preview_available"]
    assert result["attempts"]["forward"]["service_diagnostics"]["Wind Production Forecast"]["reason_code"]=="schema_missing_field"
    state={}
    recovery.apply(state,result,now)
    rows=civil.rows(state,now)
    load=next(r for r in rows if r["kind"]=="load" and r["civil_day"]==str(day))
    assert load["display_state"]=="available" and load["value_gwh"]==7*hours
    assert load["slots_per_zone"]==hours*4
    assert not any("value_gwh" in r for r in rows if r!=load)
    assert f.STATE not in state and "forward" not in state.get(CACHE,{})
    # A later schema failure retains the original acquisition, without a zero.
    later=now+timedelta(hours=1)
    monkeypatch.setattr(f,"_json_request",lambda *a,**kw:{"result":{"status":"Completed"}})
    failed=recovery.acquire("fixture","fixture",("forward",),clock=lambda:later)
    assert failed["attempts"]["forward"]["outcome"]=="failed"
    recovery.apply(state,failed,later)
    load=next(r for r in civil.rows(state,later) if r["kind"]=="load" and r["civil_day"]==str(day))
    assert load["display_state"]=="previous_copy" and load["acquired"]==now.isoformat()
    assert load["value_gwh"]==7*hours
    expired={}
    recovery.apply(expired,result,now+timedelta(hours=25))
    assert civil.STATE not in expired


def test_manual_extension_requires_complete_replacement_not_splicing(monkeypatch):
    from gasops_app import terna_forward as f
    monkeypatch.setattr(f,"get_token",lambda *a:"test-token")
    calls=[]
    def request(method,url,**kw):
        calls.append((url,kw["params"]["dateTo"]))
        if url==f.WIND:return payload("wind")
        return civil_load(days=2 if kw["params"]["dateTo"]=="21/11/2026" else 1)
    monkeypatch.setattr(f,"_json_request",request)
    diagnostics={}
    batch,notes=f.acquire("id","secret",DAY,DAY,NOW,lambda:NOW,
                          service_records=diagnostics,extend_boundary=True)
    assert calls==[(f.LOAD,"20/11/2026"),(f.LOAD,"21/11/2026"),(f.WIND,"20/11/2026")]
    assert len(batch["rows"])==2 and not notes
    assert next(r for r in batch["rows"] if r["metric"]=="load")["gwh"]==168
    assert diagnostics["Load Forecast"]["forecast_diagnostic"]["boundary_retry"]["outcome"]=="complete"
    calls.clear()
    batch,notes=f.acquire("id","secret",DAY,DAY,NOW,lambda:NOW)
    assert len(calls)==2 and len(batch["rows"])==1 and notes


def test_incomplete_extended_response_not_combined(monkeypatch):
    from gasops_app import terna_forward as f
    monkeypatch.setattr(f,"get_token",lambda *a:"test-token")
    def request(method,url,**kw):
        if url==f.WIND:return payload("wind")
        if kw["params"]["dateTo"]=="20/11/2026":return civil_load()
        return civil_load(DAY+timedelta(days=1))
    monkeypatch.setattr(f,"_json_request",request)
    evidence={}
    batch,_=f.acquire("id","secret",DAY,DAY,NOW,lambda:NOW,
                      service_records=evidence,extend_boundary=True)
    assert [r["metric"] for r in batch["rows"]]==["wind"]
    assert evidence["Load Forecast"]["forecast_diagnostic"]["boundary_retry"]["outcome"]=="incomplete"


def test_alternate_wind_envelope_requires_exact_documented_record_contract():
    p=payload("wind")
    p["unexpected_envelope"]=p.pop("forecast_load")
    evidence={}
    result=parse(p,"wind",DAY,DAY,NOW,evidence=evidence)
    assert result[0]["gwh"]==pytest.approx(16.8)
    assert evidence["schema"]=="alternate_array_documented_records"
    assert "unexpected_envelope" not in repr(evidence)
    p["unexpected_envelope"][0].pop("load_MW")
    p["unexpected_envelope"][0]["wind_MW"]="100"
    evidence={}
    with pytest.raises(ValueError):parse(p,"wind",DAY,DAY,NOW,evidence=evidence)
    assert evidence["alternate_known_field_counts"]["wind_MW"]==1
    assert evidence["schema"]=="missing_or_invalid_array"


def test_missing_value_subhour_does_not_downgrade_forecast_grid():
    p=payload("load")
    r=dict(p["forecast_load"][0],reference_date="2026-11-19 06:15:00")
    r.pop("load_MW")
    p["forecast_load"].append(r)
    evidence={}
    assert parse(p,"load",DAY,DAY,NOW,evidence=evidence)==[]
    assert evidence["days"][0]["minutes"]==15
    assert evidence["missing_fields"]["load_MW"]==1


def test_wind_schema_shape_reports_only_safe_metadata_not_values():
    p=payload("wind")
    rows=p.pop("forecast_load")
    for row in rows:
        row.pop("load_MW")
        row.pop("prevision_date")
        row["forecastWindProductionMW"]="123.456789"
        row["publication_time"]="2026-11-18 09:00:00"
        row["secret_value"]="PRIVATE_FIXTURE"
    rows.append(dict(rows[0],zone="Italy"))
    rows.append(dict(rows[0],zone="unmapped-private-zone"))
    p["unknown_provider_key"]=rows
    evidence={}
    with pytest.raises(ValueError):parse(p,"wind",DAY,DAY,NOW,evidence=evidence)
    shape=evidence["alternate_schema_shape"]
    assert shape["fields"]["forecastWindProductionMW"]=={"present":len(rows),"types":{"string":len(rows)}}
    assert shape["fields"]["publication_time"]["present"]==len(rows)
    assert shape["zone_label_counts"]["national_label"]==1
    assert shape["zone_label_counts"]["unmapped"]==1
    assert all(shape["zone_label_counts"][z]==24 for z in REQUIRED)
    assert shape["redacted_field_occurrences"]==len(rows)
    import json
    serialized=json.dumps(evidence)
    for prohibited in ("PRIVATE_FIXTURE","secret_value","unknown_provider_key","123.456789",
                       "2026-11-18 09:00:00","unmapped-private-zone"):
        assert prohibited not in serialized
    assert evidence["schema"]=="missing_or_invalid_array"


def test_wind_shape_does_not_authorize_undocumented_quantity():
    from gasops_app.terna_forward import _wind_shape
    rows=[{"wind_MW":None,"production_MW":123,"zone":"NORD"},
          {"wind_MW":True,"production_MW":"456","zone":"SUD"}]
    shape=_wind_shape(rows)
    assert shape["fields"]["wind_MW"]["types"]=={"null":1,"boolean":1}
    assert shape["fields"]["production_MW"]["types"]=={"number":1,"string":1}
    assert shape["zone_label_counts"]["NORD"]==shape["zone_label_counts"]["SUD"]==1
    assert shape["zone_label_counts"]["missing"]==0


def test_wind_schema_field_limit():
    from gasops_app.terna_forward import _wind_shape
    shape=_wind_shape([{**{f"wind_forecast_{word}":1 for word in
        ("date","time","day","hour","minute","load","power","energy","production","generation",
         "value","amount","volume","quantity","mw","mwh","gw","gwh","kw","kwh","reference","publication",
         "published","issue","issued","datetime","timestamp","offset","tz","timezone","session","type","zone","area")},
        "zone":"NORD"}])
    assert len(shape["fields"])==32
    assert shape["field_limit_reached"]


def test_civil_preview_survives_no_gas_day_without_promoting_rows(monkeypatch):
    from gasops_app import terna_forward as f
    monkeypatch.setattr(f,"get_token",lambda *a:"test-token")
    calls=[]
    def request(method,url,**kw):
        calls.append(url)
        if url==f.LOAD:return civil_load()
        return {"result":{"status":"Completed"},"unknown_array":[{"unknown_field":1}]}
    monkeypatch.setattr(f,"_json_request",request)
    preview={};diagnostics={}
    with pytest.raises(f.TernaBatchError):
        f.acquire("id","secret",DAY,DAY,NOW,lambda:NOW,service_records=diagnostics,
                  extend_boundary=True,civil_preview=preview)
    assert calls==[f.LOAD,f.LOAD,f.WIND]
    assert preview["rows"]==[{"civil_day":str(DAY),"load_gwh":168.0,"slots_per_zone":96,"minutes":15,"zones":7}]
    assert diagnostics["Load Forecast"]["forecast_diagnostic"]["boundary_retry"]["outcome"]=="incomplete"
    import json
    assert "load_gwh" not in json.dumps(diagnostics)


def test_civil_preview_rejects_missing_or_conflicting_slots():
    for defect in ("missing","conflict"):
        p=civil_load()
        if defect=="missing":p["forecast_load"].pop()
        else:p["forecast_load"].append(dict(p["forecast_load"][0],load_MW="9"))
        preview=[]
        assert parse(p,"load",DAY,DAY,NOW,civil_preview=preview)==[]
        assert preview==[]


def test_civil_preview_cannot_fill_missing_gas_day_or_retry_nonboundary(monkeypatch):
    from gasops_app import terna_forward as f
    monkeypatch.setattr(f,"get_token",lambda *a:"test-token")
    calls=[]
    def request(method,url,**kw):
        calls.append(url)
        if url==f.WIND:return payload("wind")
        p=civil_load();p["forecast_load"].pop();return p
    monkeypatch.setattr(f,"_json_request",request)
    preview={};diagnostics={}
    batch,_=f.acquire("id","secret",DAY,DAY,NOW,lambda:NOW,service_records=diagnostics,
                      extend_boundary=True,civil_preview=preview)
    assert calls==[f.LOAD,f.WIND]
    assert [r["metric"] for r in batch["rows"]]==["wind"]
    assert preview["rows"]==[]
    assert diagnostics["Load Forecast"]["forecast_diagnostic"]["boundary_retry"]=={
        "outcome":"not_attempted","reason":"missing_tail_pattern_not_established"}


def test_next_civil_probe_uses_equal_bounds_and_does_not_splice(monkeypatch):
    from gasops_app import terna_forward as f
    monkeypatch.setattr(f,"get_token",lambda *a:"test-token")
    calls=[]
    def request(method,url,**kw):
        calls.append((url,kw["params"]))
        if url==f.LOAD:return civil_load()
        return {"result":{"status":"Completed"},"unknown_array":[{"unknown_field":1}]}
    monkeypatch.setattr(f,"_json_request",request)
    report,previews=f.probe_next_civil("id","secret",DAY-timedelta(days=1),NOW,lambda:NOW)
    assert [url for url,_ in calls]==[f.LOAD,f.WIND]
    assert all(p=={"dateFrom":"19/11/2026","dateTo":"19/11/2026","sessionType":"MSD1"} for _,p in calls)
    assert report["requested_civil_day"]==str(DAY)
    assert not report["archive_modified"] and not report["operational_certification"]
    assert previews["load"]["rows"][0]["load_gwh"]==168
    assert report["services"]["Load Forecast"]["civil_preview_available"]
    assert not report["services"]["Wind Production Forecast"]["civil_preview_available"]
    import json
    assert "load_gwh" not in json.dumps(report)


def test_next_civil_probe_wrong_date_is_not_success(monkeypatch):
    from gasops_app import terna_forward as f
    monkeypatch.setattr(f,"get_token",lambda *a:"test-token")
    monkeypatch.setattr(f,"_json_request",lambda *a,**kw:civil_load(DAY-timedelta(days=1)))
    report,previews=f.probe_next_civil("id","secret",DAY-timedelta(days=1),NOW,lambda:NOW)
    assert not previews
    assert report["services"]["Load Forecast"]["http_status"]==200
    assert not report["services"]["Load Forecast"]["civil_preview_available"]


def test_next_civil_probe_rejects_out_of_horizon_before_auth(monkeypatch):
    from gasops_app import terna_forward as f
    monkeypatch.setattr(f,"get_token",lambda *a:pytest.fail("Unexpected token request"))
    with pytest.raises(ValueError):
        f.probe_next_civil("id","secret",DAY+timedelta(days=2),NOW,lambda:NOW)


@pytest.mark.parametrize("status",[401,429])
def test_next_civil_probe_stops_on_auth_or_quota_error(monkeypatch,status):
    from gasops_app import terna_forward as f
    monkeypatch.setattr(f,"get_token",lambda *a:"test-token")
    calls=[]
    def request(method,url,**kw):
        calls.append(url)
        raise f.TernaHTTPError(status,"Load Forecast")
    monkeypatch.setattr(f,"_json_request",request)
    report,previews=f.probe_next_civil("id","secret",DAY-timedelta(days=1),NOW,lambda:NOW)
    assert calls==[f.LOAD] and not previews
    assert report["services"]["Load Forecast"]["http_status"]==status
    assert report["services"]["Wind Production Forecast"]["outcome"]=="deferred"


def test_quarter_hour_response_cannot_downgrade_sparse_next_day():
    p=civil_load(days=3)
    p["forecast_load"]=[r for r in p["forecast_load"] if
        r["reference_date"][:10]==str(DAY) or r["reference_date"][14:16]=="00"]
    ev={}
    assert parse(p,"load",DAY,DAY+timedelta(days=1),NOW,evidence=ev)==[]
    assert ev["response_minutes"]==15
    assert ev["days"][1]["expected_slots_per_zone"]==96
    assert set(ev["days"][1]["valid_slots_by_zone"].values())=={24}
    assert ev["days"][1]["coverage_state"]=="partial"


def test_empty_msd1_array_is_no_observation_not_invalid_schema():
    from gasops_app.public_data import SourceSchemaError
    ev={}
    with pytest.raises(SourceSchemaError) as err:
        parse({"result":{"status":"Completed"},"forecast_load":[]},"load",DAY,DAY,NOW,evidence=ev)
    assert err.value.diagnostic_code=="no_observation"
    assert ev["availability"]=="no_rows_returned"
    assert ev["schema"]=="empty_array"


def test_empty_day_retains_quarter_hour_response_denominator():
    ev={}
    assert parse(civil_load(),"load",DAY,DAY+timedelta(days=1),NOW,evidence=ev)==[]
    assert ev["days"][0]["coverage_state"]=="missing_next_civil_tail"
    assert ev["days"][1]["coverage_state"]=="not_returned"
    assert ev["days"][1]["expected_slots_per_zone"]==96
