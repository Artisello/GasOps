from datetime import datetime,timedelta,timezone
import json
import pytest
from gasops_app import event_recovery as r,public_data
from gasops_app.italian_network import load_network_assets,verified_bindings
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.operational_sources import cached_iip_for_day,load_iip
from gasops_app.store import Store

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def test_historical_recovery_is_scoped_and_current_attempt_survives(monkeypatch,tmp_path):
    network=load_network_assets()
    store=Store(tmp_path/"events.sqlite3")
    old=DAY-timedelta(days=5)
    current=r.plan(network,{},NOW)
    history=r.plan(network,{},NOW,day=old,api_key="fixture")
    assert len(history)==4 and all(b and d==old for _,b,d in history)
    monkeypatch.setattr(r,"load_interruptions",lambda *a,**k:{"acquired":NOW,"records":(),"partial":False,"cached":False})
    saved={}
    r.execute(store,current,saved,clock=lambda:NOW,pause=0)
    original=dict(saved["event_attempts"])
    r.execute(store,history,saved,clock=lambda:NOW,pause=0)
    assert saved["event_attempts"]==original
    key=history[0][0]
    assert r.scoped_attempt(saved,key,old,NOW)["outcome"]=="complete"
    assert r.scoped_attempt(saved,key,DAY,NOW)["outcome"]=="complete"
    assert not {t[0] for t in history}&{t[0] for t in r.plan(network,saved,NOW,day=old)}
    assert not r.plan(network,saved,NOW,day=DAY-timedelta(days=90))
    assert not r.plan(network,saved,NOW,day=DAY+timedelta(days=1))


def test_historical_iip_is_cache_only_and_never_promotes_empty_response(monkeypatch,tmp_path):
    store=Store(tmp_path/"iip.sqlite3")
    monkeypatch.setattr(public_data,"utc_now",lambda:NOW)
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**k:pytest.fail("Unexpected network"))
    day=DAY-timedelta(days=3)
    raw=lambda data:json.dumps({"data":data,"meta":{"last_page":1,"current_page":1,"per_page":20,"total":len(data)}})
    at=NOW-timedelta(days=3)
    store.cache("iip-active-v2-"+str(day),at.isoformat(),raw([]))
    assert cached_iip_for_day(store,NOW,day) is None
    store.cache("iip-active-v2-"+str(day),at.isoformat(),raw([{"messageId":"fixture"}]))
    result=cached_iip_for_day(store,NOW,day)
    assert result["historical_active_copy"] and result["request_from"]==str(day)
    assert result["acquired"]==at
    with pytest.raises(ValueError):
        load_iip(store,"fixture",now=NOW,query_day=day)


def test_iip_denial_and_transient_errors_have_bounded_backoff():
    assert r.retry_delay({"outcome":"failed","http_status":403},force=True)==timedelta(hours=6)
    assert r.retry_delay({"outcome":"failed","reason_code":"timeout","failure_streak":3})==timedelta(hours=1)
    item={"period":str(NOW.date()),"at":NOW.isoformat(),"outcome":"failed","http_status":403}
    assert r.scoped_attempt({"event_attempts":{"iip":item}},"iip",NOW.date(),NOW)["next_retry_at"]==(NOW+timedelta(hours=6)).isoformat()



def test_historical_notice_cannot_override_newer_revocation(monkeypatch):
    from gasops_app import system_status as ss
    from gasops_app import iip_view
    network=load_network_assets()
    historical={"historical_active_copy":True,"messages":[{"message_id":"fixture"}]}
    current={"messages":[{"message_id":"fixture","status":"revoked"}],"acquired":NOW,
             "request_from":str(NOW.date()),"request_to":str(NOW.date()+timedelta(days=7)),
             "pagination_verified":True,"reported_total":1,"partial":False}
    def fake_iip_events(network,item,first,last,*,now):
        assert now==NOW and first==last==DAY
        return (({"source_id":"fixture"},),0) if item is historical else ((),0)
    monkeypatch.setattr(ss,"iip_events",fake_iip_events)
    monkeypatch.setattr(iip_view,"project_messages",lambda messages:messages)
    status=ss.build_status(network,(),{"gie_iip":{"result":current},"historical_iip_evidence":historical},NOW,gas_day=DAY)
    assert status.event_monitoring["iip_historical_documented"]==0
    assert status.event_monitoring["active_event_count"] is None
