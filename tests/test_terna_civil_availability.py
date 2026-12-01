from datetime import date,datetime,timedelta,timezone
import json
import pytest
from gasops_app import terna_civil_availability as c,terna_forward as f
from gasops_app.terna_wind_native import WIND_MW_BASIS_V1

DAY=date(2026,12,1)
NOW=datetime(2026,12,1,18,24,tzinfo=timezone.utc)

def preview(kind,day,at=NOW,**changes):
    row={"civil_day":str(day),kind+"_gwh":100,"slots_per_zone":96,"zones":7}
    if kind=="wind":row.update(quantity_basis=WIND_MW_BASIS_V1,issue_timestamp_verified=False,reference_exact_match=False)
    else:row["minutes"]=15
    row.update(changes)
    return {"acquired":at.isoformat(),"rows":[row]}

def record(kind,outcome="partial"):
    return {c.SERVICES[kind]:{"outcome":outcome,"http_status":200,
                             "reason_code":"no_observation" if outcome=="failed" else None}}

def select(state,kind,day,now=NOW):
    return next(r for r in c.rows(state,now) if r["kind"]==kind and r["civil_day"]==str(day))

def test_independent_service_days_survive_reversed_acquisition_order():
    state={}
    tomorrow=DAY+timedelta(days=1)
    c.remember(state,tomorrow,tomorrow,NOW,record("wind"),{"wind":preview("wind",tomorrow)},now=NOW)
    at=NOW+timedelta(minutes=1)
    c.remember(state,DAY,DAY,at,record("load"),{"load":preview("load",DAY,at)},now=at)
    assert select(state,"load",DAY,at)["display_state"]=="available"
    assert select(state,"wind",tomorrow,at)["display_state"]=="available"
    assert select(state,"load",tomorrow,at)["display_state"]=="unavailable"
    assert select(state,"wind",DAY,at)["display_state"]=="unavailable"
    assert select(state,"wind",tomorrow,at)["acquired"]==NOW.isoformat()
    assert f.STATE not in state

def test_failed_retry_keeps_prior_copy_but_never_redates_it():
    state={}
    c.remember(state,DAY,DAY,NOW,record("load"),{"load":preview("load",DAY)},now=NOW,selected=("load",))
    at=NOW+timedelta(minutes=1)
    c.remember(state,DAY,DAY,at,record("load","failed"),{},now=at,selected=("load",))
    row=select(state,"load",DAY,at)
    assert row["display_state"]=="previous_copy"
    assert row["acquired"]==NOW.isoformat() and row["checked_at"]==at.isoformat()
    assert row["reason_code"]=="no_observation"
    later=NOW+timedelta(hours=24,seconds=1)
    row=select(state,"load",DAY,later)
    assert row["display_state"]=="unavailable" and "value_gwh" not in row
    assert len(c.rows(state,later))==1

@pytest.mark.parametrize("changes",[{"zones":6},{"slots_per_zone":72},{"wind_gwh":float("nan")},
                                   {"quantity_basis":"unknown"},{"issue_timestamp_verified":True}])
def test_bad_wind_preview_not_retained(changes):
    state={}
    c.remember(state,DAY,DAY,NOW,record("wind"),{"wind":preview("wind",DAY,**changes)},now=NOW,selected=("wind",))
    row=select(state,"wind",DAY)
    assert row["display_state"]=="unavailable" and "value_gwh" not in row

def test_wrong_day_future_or_duplicate_preview_not_retained():
    for item in (preview("load",DAY+timedelta(days=1)),preview("load",DAY,NOW+timedelta(seconds=1)),
                 {"acquired":NOW.isoformat(),"rows":preview("load",DAY)["rows"]*2}):
        state={}
        c.remember(state,DAY,DAY,NOW,record("load"),{"load":item},now=NOW,selected=("load",))
        assert select(state,"load",DAY)["display_state"]=="unavailable"

def test_selected_service_update_does_not_change_other_service():
    state={}
    c.remember(state,DAY,DAY,NOW,{**record("wind"),**record("load")},
               {k:preview(k,DAY) for k in ("load","wind")},now=NOW)
    old=select(state,"wind",DAY)
    at=NOW+timedelta(minutes=1)
    c.remember(state,DAY,DAY,at,record("load","failed"),{},now=at,selected=("load",))
    assert select(state,"wind",DAY,at)==old

def test_single_service_probe_requests_only_selected_endpoint(monkeypatch):
    monkeypatch.setattr(f,"get_token",lambda *a:"fixture")
    calls=[]
    def request(method,url,**kw):
        calls.append(url)
        return {"result":{"status":"Completed"},"forecast_load":[]}
    monkeypatch.setattr(f,"_json_request",request)
    report,previews=f.probe_next_civil("id","secret",DAY,NOW,lambda:NOW,selected=("wind",))
    assert calls==[f.WIND] and not previews
    assert report["requested_services"]==["wind"]
    assert set(report["services"])=={"Wind Production Forecast"}
    assert report["services"]["Wind Production Forecast"]["reason_code"]=="no_observation"
    assert not report["archive_modified"]

def test_same_timestamp_conflicting_copy_is_not_displayed():
    state={}
    for value in (100,200):
        c.remember(state,DAY,DAY,NOW,record("load"),{"load":preview("load",DAY,load_gwh=value)},now=NOW,selected=("load",))
    row=select(state,"load",DAY)
    assert row["outcome"]=="conflicting_copy" and "value_gwh" not in row
