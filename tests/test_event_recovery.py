from datetime import datetime,timedelta,timezone
import json

import pytest

from gasops_app import event_recovery as r,operational_acquisition as ops,public_data
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.italian_network import load_network_assets,verified_bindings
from gasops_app.italian_network_events import parse_interruptions
from gasops_app.operational_sources import cached_iip
from gasops_app.store import Store
from gasops_app.system_status import build_status

NOW=datetime(2026,11,28,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def test_plan_prioritizes_unqueried_points_and_bounds_work():
    network=load_network_assets()
    tasks=r.plan(network,{},NOW,api_key="fixture")
    assert tasks[0][0]=="iip" and len(tasks)==r.MAX_POINTS+1
    assert all(t[2]==DAY for t in tasks if t[1] is not None)
    saved={"event_attempts":{key:{"period":str(day),"at":NOW.isoformat(),"outcome":"complete"} for key,_,day in tasks}}
    next_tasks=r.plan(network,saved,NOW,api_key="fixture")
    assert not {t[0] for t in tasks}&{t[0] for t in next_tasks}
    assert all(t[0]!="iip" for t in r.plan(network,{},NOW))


@pytest.mark.parametrize("meta,complete",[
    ({"count":0,"total":0},True),
    ({"total":0},False),
    ({},False),
    ({"count":0,"total":1},False),
])
def test_empty_response_requires_explicit_pagination(meta,complete):
    b=next(iter(verified_bindings(load_network_assets())))
    result=parse_interruptions(json.dumps({"interruptions":[],"meta":meta}),NOW,b,DAY,DAY)
    assert result["partial"] is not complete
    assert result["records"]==()


def test_failure_journal_invalidates_older_exact_day_cache(tmp_path,monkeypatch):
    network=load_network_assets()
    b=next(iter(verified_bindings(network)))
    key="interruptions:"+b.point_direction
    store=Store(tmp_path/"events.sqlite3")
    old=NOW-timedelta(minutes=1)
    raw=json.dumps({"interruptions":[],"meta":{"count":0,"total":0}})
    store.cache(f"italian-map-interruptions-v1:{b.point_direction}:{DAY}:{DAY}",old.isoformat(),raw)
    monkeypatch.setattr(r,"load_interruptions",lambda *a,**k:(_ for _ in ()).throw(public_data.SourceUnavailable("HTTP 429",code="rate_limit",http_status=429)))
    assert r.execute(store,((key,b,DAY),),{},clock=lambda:NOW)=={"entsog"}
    saved=ops.journal(store)
    assert saved["event_attempts"][key]["reason_code"]=="rate_limit"
    assert saved["event_attempts"][key]["http_status"]==429
    copies=r.cached_interruptions(store,network,DAY,NOW)
    assert len(copies)==1 and copies[0]["acquired"]==old
    status=build_status(network,(),{"operational_acquisition":saved},NOW,gas_day=DAY,interruptions=copies)
    assert status.event_coverage.valid==0
    assert status.event_monitoring["entsog_attempted"]==1
    assert status.event_monitoring["entsog_stale"]==1
    assert status.event_monitoring["active_event_count"] is None
    status=build_status(network,(),{},NOW,gas_day=DAY,interruptions=copies)
    assert status.event_coverage.valid==1


def test_cache_only_iip_query_is_not_historical_coverage(tmp_path,monkeypatch):
    store=Store(tmp_path/"iip.sqlite3")
    monkeypatch.setattr(public_data,"utc_now",lambda:NOW)
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**k:pytest.fail("Unexpected network request"))
    store.cache("iip-active-v2-"+NOW.date().isoformat(),NOW.isoformat(),json.dumps({
        "data":[],"meta":{"last_page":1,"current_page":1,"per_page":20,"total":0}}))
    result=cached_iip(store,NOW)
    assert result["pagination_verified"] and not result["partial"]
    status=build_status(load_network_assets(),(),{"gie_iip":{"result":result}},NOW,gas_day=DAY)
    assert status.event_monitoring["iip_query_status"]=="complete"
    assert status.event_monitoring["iip_query_received_records"]==0
    assert status.event_monitoring["iip_status"]=="window_unverified"
    assert status.event_monitoring["iip_received_records"] is None
    assert status.event_monitoring["active_event_count"] is None


def test_failed_attempt_does_not_cross_gas_day():
    saved={"event_attempts":{"interruptions:test":{"period":str(DAY),"at":NOW.isoformat(),"outcome":"failed"}}}
    assert r.failed_after(saved,"interruptions:test",DAY,NOW-timedelta(minutes=1),NOW)
    assert not r.failed_after(saved,"interruptions:test",DAY-timedelta(days=1),NOW-timedelta(minutes=1),NOW)


@pytest.mark.parametrize("reason,http,streak,minutes",[
    ("timeout",None,1,15),("timeout",None,2,30),("timeout",None,8,120),
    ("http_error",404,1,360),("http_error",503,2,30),
    ("rate_limit",429,1,30),("validation_or_unavailable",None,1,15),
])
def test_retry_delay_is_bounded_even_for_manual_refresh(reason,http,streak,minutes):
    item={"outcome":"failed","reason_code":reason,"http_status":http,"failure_streak":streak}
    assert r.retry_delay(item,force=True)==timedelta(minutes=minutes)


def test_same_day_timeout_recovery_and_streak_reset(tmp_path,monkeypatch):
    network=load_network_assets()
    b=next(iter(verified_bindings(network)))
    key="interruptions:"+b.point_direction
    store=Store(tmp_path/"events.sqlite3")
    now=[NOW];calls=[]
    def load(*a,**kw):
        calls.append(kw["recovery"])
        if len(calls)<3:
            raise public_data.SourceUnavailable("Timeout",code="timeout")
        return {"acquired":now[0],"records":(),"partial":False,"cached":False}
    monkeypatch.setattr(r,"load_interruptions",load)
    saved={}
    for wait in (0,15,30):
        now[0]+=timedelta(minutes=wait)
        r.execute(store,((key,b,DAY),),saved,clock=lambda:now[0],pause=0)
        attempt=saved["event_attempts"][key]
        if len(calls)<3:
            assert attempt["failure_streak"]==len(calls)
            assert r.scoped_attempt(saved,key,DAY,now[0])["next_retry_at"]==(now[0]+timedelta(minutes=15*len(calls))).isoformat()
    assert calls==[False,True,True]
    assert attempt["outcome"]=="complete" and attempt["failure_streak"]==0


def test_persisted_pause_defers_new_points_without_mutating_previous_attempts(tmp_path,monkeypatch):
    network=load_network_assets()
    tasks=r.plan(network,{},NOW)
    store=Store(tmp_path/"events.sqlite3")
    calls=[]
    def limited(*a,**kw):
        calls.append(True)
        raise public_data.SourceUnavailable("HTTP 429",code="rate_limit",http_status=429)
    monkeypatch.setattr(r,"load_interruptions",limited)
    r.execute(store,tasks,{},clock=lambda:NOW,pause=0)
    saved=ops.journal(store)
    assert len(calls)==1 and len(saved["event_attempts"])==1
    assert not r.plan(network,saved,NOW+timedelta(minutes=29),force=True)
    assert r.plan(network,saved,NOW+timedelta(minutes=30))
    assert not ops.plan(network,saved,NOW+timedelta(minutes=1),sources=("network","srg"))
    assert ops.plan(network,saved,NOW+timedelta(minutes=1),api_key="fixture",sources=("agsi",))


def test_fallback_event_target_separate_from_current_iip_and_retry_scope():
    network=load_network_assets()
    historical=DAY-timedelta(days=2)
    tasks=r.plan(network,{},NOW,day=historical,api_key="fixture",include_current_iip=True)
    assert tasks[0][0]=="iip" and tasks[0][2]==NOW.date()
    assert len(tasks)==r.MAX_POINTS+1
    assert all(t[2]==historical for t in tasks if t[1] is not None)
    assert all(t[0]!="iip" for t in r.plan(network,{},NOW,day=historical,api_key="fixture"))
    assert not r.plan(network,{},NOW,day=DAY-timedelta(days=90),api_key="fixture",include_current_iip=True)


def test_schedule_explicit_event_target_independent_of_flow_window(tmp_path,monkeypatch):
    store=Store(tmp_path/"events.sqlite3")
    network=load_network_assets()
    historical=DAY-timedelta(days=2)
    calls=[]
    monkeypatch.setattr(ops,"network_allowed",lambda:True)
    def worker(store,network,work,now,**kw):
        calls.append((work,kw["event_tasks"]))
    monkeypatch.setattr(ops,"synchronize",worker)
    job=ops.schedule(store,network,NOW,first=DAY,last=DAY,sources=(),events=True,event_day=historical)
    job.result(timeout=3)
    assert len(calls)==1 and calls[0][0]==()
    assert len(calls[0][1])==len(verified_bindings(network)) and all(t[2]==historical for t in calls[0][1])


def test_restart_resumes_interrupted_historical_event_scope(tmp_path,monkeypatch):
    store=Store(tmp_path/"events.sqlite3")
    network=load_network_assets()
    historical=DAY-timedelta(days=2)
    completed=r.plan(network,{},NOW,day=historical)[0]
    monkeypatch.setattr(r,"load_interruptions",lambda *a,**kw:{
        "acquired":NOW,"partial":False,"records":[]})
    r.execute(store,(completed,),{},clock=lambda:NOW,pause=0)
    ops.checkpoint(store,NOW.isoformat(),replace={"cycle_owner":"other-process",
        "cycle_scope":{"event_days":[str(historical)]},
        "cycle":{"entsog":{"state":"running","queued_at":NOW.isoformat()}}})
    calls=[]
    monkeypatch.setattr(ops,"network_allowed",lambda:True)
    monkeypatch.setattr(ops,"synchronize",lambda *a,**kw:calls.extend(kw["event_tasks"]))
    store=Store(store.path)
    assert ops.interrupted(ops.journal(store))
    assert ops.acquisition_progress(ops.journal(store),NOW)["lanes"]["entsog"]["state"]=="interrupted"
    ops.schedule(store,network,NOW,sources=(),events=True).result(timeout=3)
    assert completed not in calls
    assert sum(t[2]==DAY for t in calls)==len(verified_bindings(network))
    assert sum(t[2]==historical for t in calls)==len(verified_bindings(network))-1


def test_retarget_exact_day_cache_and_historical_iip_without_network(tmp_path,monkeypatch):
    from gasops_app.gas_data import event_context_for_day
    from gasops_app.operational_snapshot import state_for_day
    store=Store(tmp_path/"events.sqlite3");network=load_network_assets()
    b=next(iter(verified_bindings(network)))
    historical=DAY-timedelta(days=2)
    at=NOW-timedelta(minutes=1)
    raw=json.dumps({"interruptions":[],"meta":{"count":0,"total":0}})
    store.cache(f"italian-map-interruptions-v1:{b.point_direction}:{historical}:{historical}",at.isoformat(),raw)
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**k:pytest.fail("Unexpected network request"))
    context={"first":historical,"last":DAY,"event_day":DAY,"interruptions":[],"inventory":[],
             "iip_historical":{"request_from":str(DAY),"request_to":str(DAY+timedelta(days=7))}}
    selected=event_context_for_day(context,store,network,historical,NOW)
    assert len(selected["interruptions"])==1 and selected["interruptions"][0]["acquired"]==at
    assert selected["iip_historical"] is None and context["interruptions"]==[]
    assert event_context_for_day(selected,store,network,historical,NOW) is selected
    status=build_status(network,(),state_for_day(selected,{},NOW,historical),NOW,gas_day=historical,
                        interruptions=selected["interruptions"])
    assert status.event_coverage.valid==1
    assert status.event_monitoring["entsog_target_day"]==str(historical)
    assert status.event_monitoring["active_event_count"] is None
    assert status.event_monitoring["entsog_attempted"]==0
    assert not status.event_monitoring["iip_historical_coverage_certified"]


def test_retarget_does_not_hide_tied_conflict(tmp_path):
    from gasops_app.gas_data import event_context_for_day
    store=Store(tmp_path/"events.sqlite3");network=load_network_assets()
    b=next(iter(verified_bindings(network)));historical=DAY-timedelta(days=1)
    raw=json.dumps({"interruptions":[],"meta":{"count":0,"total":0}})
    store.cache(f"italian-map-interruptions-v1:{b.point_direction}:{historical}:{historical}",NOW.isoformat(),raw)
    prior=parse_interruptions(json.dumps({"interruptions":[],"meta":{"count":0,"total":1}}),NOW,b,historical,historical,cached=True)
    ctx={"first":historical,"last":DAY,"event_day":DAY,"interruptions":[prior]}
    selected=event_context_for_day(ctx,store,network,historical,NOW)
    assert len(selected["interruptions"])==2
    status=build_status(network,(),{},NOW,gas_day=historical,interruptions=selected["interruptions"])
    assert status.event_coverage.valid==0


@pytest.mark.parametrize("covering",[False,True])
def test_event_recovery_rejects_future_publication_in_both_window_modes(tmp_path,monkeypatch,covering):
    network=load_network_assets()
    b=next(b for b in verified_bindings(network) if b.point_direction==r.PIOMBINO)
    key="interruptions:"+b.point_direction
    store=Store(tmp_path/"events.sqlite3")
    event={"operatorKey":b.operator_id,"pointKey":b.external_id,"directionKey":b.direction,
           "unit":"kWh/d","value":1000,"id":"fixture",
           "periodFrom":str(DAY)+"T06:00:00+01:00","periodTo":str(DAY+timedelta(days=1))+"T06:00:00+01:00",
           "lastUpdateDateTime":(NOW+timedelta(minutes=1)).isoformat()}
    raw=json.dumps({"interruptions":[event],"meta":{"count":1,"total":1}})
    def load(store,binding,first,last,**kw):
        assert first==DAY-timedelta(days=int(covering))
        return parse_interruptions(raw,NOW,binding,first,last)
    monkeypatch.setattr(r,"load_interruptions",load)
    saved={"event_attempts":{key:{"period":str(DAY),"at":(NOW-timedelta(hours=6)).isoformat(),
                                   "outcome":"failed","http_status":404,"request_mode":"exact"}}} if covering else {}
    r.execute(store,((key,b,DAY),),saved,clock=lambda:NOW,pause=0)
    item=r.scoped_attempt(saved,key,DAY,NOW)
    assert item["outcome"]=="partial"
    assert saved["event_attempts"][key]["request_mode"]==("covering" if covering else "exact")
