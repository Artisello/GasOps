"""Regressions for API acquisition -> scoped cache -> gas forecast inputs."""
from copy import deepcopy
from datetime import date,datetime,timedelta,timezone
from threading import Event
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import pytest

from gasops_app import terna_cache as cache,terna_power as power,terna_recovery as recovery
from gasops_app.briefing_market_sources import CACHE
from gasops_app.data_analyst import catalog
from gasops_app.predictive_sources import session_features
from gasops_app.terna_history import STATE,observation_batch,remember_observation,sync_private

NOW=datetime(2026,12,2,12,tzinfo=timezone.utc)
LAST=power.latest_day(NOW)
FIRST=LAST-timedelta(days=13)


def edition(first=FIRST,last=LAST,at=NOW,*,gap=False):
    rows=[]
    for i in range((last-first).days+1):
        day=first+timedelta(days=i)
        for metric in (*power.SOURCES,"load"):
            slots=max(power.expected_slot_counts(day,metric))
            missing=gap and day==last
            rows.append({"gas_day":str(day),"metric":metric,"gwh":None if missing else 10.0,
                         "valid_slots":slots-24 if missing else slots,"expected_slots":slots,
                         **({"quantity_basis":power.GENERATION_BASIS_V1} if metric in power.SOURCES and not missing else {})})
    return {"first":first,"last":last,"acquired":at.isoformat(),"rows":rows,"warning":None,
            "service_diagnostics":{s:{"outcome":"partial" if gap else "acquired","http_status":200}
                                   for s in ("Actual Generation","Total Load")}}


def test_valid_partial_window_reused_with_gaps_and_original_timestamp(monkeypatch):
    monkeypatch.setattr(cache,"enabled",lambda:True)
    instance=cache.ObservedCache()
    calls=[]
    def load(*a,**kw):
        calls.append(1)
        return edition(gap=True)
    first,queried=instance.acquire(load,"fixture-id","fixture-secret",FIRST,LAST,now=NOW)
    assert queried and not cache.complete(first,FIRST,LAST)
    result,queried=instance.acquire(load,"fixture-id","fixture-secret",FIRST,LAST,now=NOW+timedelta(minutes=1))
    assert not queried and len(calls)==1
    assert result==first and result["acquired"]==NOW.isoformat()
    assert all(r["gwh"] is None for r in result["rows"] if r["gas_day"]==str(LAST))
    state={}
    monkeypatch.setattr(recovery,"OBSERVED",instance)
    assert recovery.restore_current(state,"fixture-id","fixture-secret",NOW+timedelta(minutes=30))
    assert state[recovery.ATTEMPTS]["power"]["outcome"]=="partial"
    assert len(state[STATE])==1 and len(state[STATE][0]["rows"])==13*6
    assert state[STATE][0]["acquired_at"]==NOW.isoformat()
    assert not recovery.restore_current(state,"fixture-id","fixture-secret",NOW+timedelta(minutes=31))
    assert instance.current("other-account","fixture-secret",now=NOW) is None


@pytest.mark.parametrize("defect",["duplicate","ambiguous_quantity","incomplete_value","bool_slots","failure"])
def test_malformed_editions_never_enter_shared_cache(defect,monkeypatch):
    monkeypatch.setattr(cache,"enabled",lambda:True)
    item=edition(gap=True)
    row=item["rows"][0]
    if defect=="duplicate":item["rows"].append(deepcopy(row))
    elif defect=="ambiguous_quantity":row.pop("quantity_basis")
    elif defect=="incomplete_value":row["valid_slots"]-=1
    elif defect=="bool_slots":row["valid_slots"]=True
    else:item["service_diagnostics"]["Total Load"].update(outcome="failed",http_status=429)
    assert not cache.reusable(item,FIRST,LAST)
    instance=cache.ObservedCache()
    assert not instance.remember_current("id","secret",item,FIRST,LAST,now=NOW)


def test_optional_historical_load_forecast_does_not_invalidate_observed_load(monkeypatch):
    day=LAST
    raw=[]
    for i in range(96):
        local=(power._start(day)+timedelta(minutes=15*i)).astimezone(power.ROME)
        raw.append({"date":local.strftime("%Y-%m-%d %H:%M:%S"),"date_offset":local.isoformat()[-6:],
                    "date_tz":"Europe/Rome","bidding_zone":"Italy","total_load_MW":"1000"})
    monkeypatch.setattr(power,"get_token",lambda *a:"fixture")
    def request(method,url,**kw):
        if url==power.GEN:raise power.TernaHTTPError(403,"Actual Generation")
        return {"result":{"status":"Completed"},"total_load":raw}
    monkeypatch.setattr(power,"_json_request",request)
    item=power.load_power("id","secret",day,day,now=NOW)
    assert item["service_diagnostics"]["Total Load"]["outcome"]=="acquired"
    assert next(r for r in item["rows"] if r["metric"]=="load")["gwh"]==24
    assert next(r for r in item["rows"] if r["metric"]=="load_forecast")["gwh"] is None


def test_archive_unchanged_replay_and_real_reversions_are_distinct():
    state={}
    a=edition()
    assert remember_observation(state,a,NOW)
    unchanged=edition(at=NOW+timedelta(minutes=1))
    assert not remember_observation(state,unchanged,NOW+timedelta(minutes=1))
    b=deepcopy(unchanged);b["rows"][0]["gwh"]=11
    assert remember_observation(state,b,NOW+timedelta(minutes=1))
    reverted=edition(at=NOW+timedelta(minutes=2))
    assert remember_observation(state,reverted,NOW+timedelta(minutes=2))
    assert len(state[STATE])==3
    assert state[STATE][0]["acquired_at"]==NOW.isoformat()


def test_forecast_catalog_combines_history_and_automatic_cache_and_withholds_conflicts():
    old=edition(FIRST-timedelta(days=1),FIRST-timedelta(days=1),at=NOW-timedelta(days=1))
    state={STATE:[observation_batch(old,NOW)],CACHE:{"power":edition(gap=True)}}
    features=session_features(state,NOW)
    thermal=features["terna_Thermal"].values
    assert len(thermal)==14 and pd.Timestamp(str(LAST)) not in thermal.index
    assert thermal.index.min()==pd.Timestamp(str(FIRST-timedelta(days=1)))
    conflicting=edition(gap=True);conflicting["rows"][0]["gwh"]=99
    state["terna_power_v1"]={"power":conflicting}
    items,_=catalog(state,NOW)
    assert str(FIRST) not in items["terna_Thermal"].values.index
    assert str(FIRST) in items["terna_load"].values.index
    assert str(FIRST) in items["terna_residual_wind_solar"].values.index


def test_archive_future_import_and_mixed_acquisition_residual_not_used():
    old=edition(at=NOW-timedelta(hours=1))
    item=edition()
    item["rows"]=[r for r in item["rows"] if r["metric"]!="Wind"]
    state={STATE:[observation_batch(old,NOW)],CACHE:{"power":item}}
    items,_=catalog(state,NOW)
    assert "terna_residual_wind_solar" not in items
    state={CACHE:{"power":edition(at=NOW+timedelta(seconds=1))}}
    assert not any(k.startswith("terna_") for k in session_features(state,NOW))


def test_private_archive_survives_new_sessions_and_keeps_account_scope(tmp_path,monkeypatch):
    monkeypatch.setenv("GASOPS_STATE_DIR",str(tmp_path))
    monkeypatch.setattr(cache,"enabled",lambda:True)
    history,status=sync_private("id","secret",NOW,edition(gap=True))
    assert status=="available" and len(history)==1
    assert sync_private("id","secret",NOW)==(history,"available")
    assert sync_private("id","secret",NOW,edition(gap=True))==(history,"available")
    assert sync_private("other","secret",NOW)==([],"empty")
    state={}
    recovery.apply(state,{"items":{},"attempts":{},"services":{},"history":history,"history_status":status},NOW)
    assert len(session_features(state,NOW)["terna_Thermal"].values)==13
    path=next(tmp_path.rglob("*.sqlite3"))
    path.write_text("corrupt storage")
    assert sync_private("id","secret",NOW)==([],"unavailable")
    monkeypatch.setattr(cache,"enabled",lambda:False)
    assert sync_private("id","secret",NOW)==([],"disabled")


def test_private_archive_concurrent_unchanged_editions_and_full_store(tmp_path,monkeypatch):
    from gasops_app import terna_history as history
    monkeypatch.setenv("GASOPS_STATE_DIR",str(tmp_path))
    monkeypatch.setattr(cache,"enabled",lambda:True)
    def collect(i):
        at=NOW+timedelta(seconds=i)
        return sync_private("id","secret",at,edition(at=at))
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(collect,range(4)))
    assert all(status=="available" and len(batches)==1 for batches,status in results)
    prior,_=sync_private("id","secret",NOW+timedelta(seconds=5))
    monkeypatch.setattr(history,"MAX_BATCHES",1)
    changed=edition(at=NOW+timedelta(seconds=6));changed["rows"][0]["gwh"]=11.
    assert sync_private("id","secret",NOW+timedelta(seconds=6),changed)==(prior,"unavailable")


def test_matching_sessions_follow_single_worker_without_cross_account_result(monkeypatch):
    started=Event();release=Event();calls=[]
    def acquire(*a,**kw):
        calls.append(1);started.set()
        assert release.wait(5)
        return {"items":{},"attempts":{},"services":{}}
    monkeypatch.setattr(recovery,"acquire",acquire)
    monkeypatch.setattr(recovery,"_BUSY",False)
    monkeypatch.setattr(recovery,"_LAST",None)
    monkeypatch.setattr(recovery,"_ACTIVE",None)
    with ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(recovery,"_POOL",pool)
        first=recovery.submit("id","secret",("power","forward"))
        try:
            assert started.wait(5)
            assert recovery.submit("id","secret",("power",)) is first
            assert recovery.submit("other","secret",("power",)) is None
            assert recovery.submit("id","secret",("power","context")) is None
            assert len(calls)==1
        finally:release.set()
        first.result(timeout=5)


def test_automatic_forward_import_feeds_only_validated_selected_metrics():
    from gasops_app import terna_forward as forward
    target=NOW.date()+timedelta(days=1)
    batch={"acquired":NOW.isoformat(),"first":str(target),"last":str(target),"session":"MSD1",
           "rows":[{"day":str(target),"metric":"load","gwh":30.,"slots":96,"minutes":15}]}
    state={}
    result={"items":{"forward":batch},"attempts":{},"services":{}}
    recovery.apply(state,result,NOW)
    recovery.apply(state,result,NOW+timedelta(minutes=1))
    assert state[forward.STATE]==[batch]
    samples=pd.DataFrame({"origin":[pd.Timestamp(NOW.date())]},index=[pd.Timestamp(target)])
    asof=pd.Timestamp(target)
    both,cols=forward.join_forward(samples,state[forward.STATE],asof)
    assert both[cols].isna().all(axis=None)
    selected,cols=forward.join_forward(samples,state[forward.STATE],asof,metrics=("load",))
    assert cols==["forward_load"] and selected.forward_load.iloc[0]==30.
    conflict=deepcopy(batch);conflict["rows"][0]["gwh"]=31.
    tied,_=forward.join_forward(samples,[batch,conflict],asof,metrics=("load",))
    assert tied.forward_load.isna().all()
    late=deepcopy(batch);late["acquired"]=NOW.replace(hour=15).isoformat()
    after_cutoff,_=forward.join_forward(samples,[late],asof,metrics=("load",))
    assert after_cutoff.forward_load.isna().all()
    with pytest.raises(ValueError):forward.join_forward(samples,[batch],asof,metrics=())


@pytest.mark.parametrize("day,slots",[(date(2026,3,28),92),(date(2026,10,24),100)])
def test_auto_archived_dst_gas_days_keep_exact_slots(day,slots):
    at=datetime.combine(day+timedelta(days=2),datetime.min.time(),timezone.utc)
    state={}
    assert remember_observation(state,edition(day,day,at),at)
    assert {r["slots"] for r in state[STATE][0]["rows"]}=={slots}
