from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
import pandas as pd

from gasops_app import secondary_recovery as r,terna_recovery as tr
from gasops_app.public_data import SourceUnavailable
from gasops_app.store import Store
from gasops_app.source_health import session_health
from gasops_app.briefing_market_sources import CACHE

NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)


def test_public_sources_recover_independently(tmp_path,monkeypatch):
    store=Store(tmp_path/"db.sqlite3")
    calls=[]
    def acer(*a,**k):
        calls.append("acer")
        raise SourceUnavailable("private raw text",code="http_error",http_status=503)
    def weather(store,first,last,kind,**kwargs):
        calls.append(kind)
        if kind=="era5":raise SourceUnavailable("fixture",code="timeout")
        frame=pd.DataFrame({"temperature_c":8.,"hdd":10.},index=pd.date_range(first,last,freq="D"))
        return frame,NOW,False,False
    monkeypatch.setattr(r.acer_market,"load_lng",acer)
    monkeypatch.setattr(r.weather_gas,"fetch",weather)
    assert r.plan(store,NOW)==("acer",)
    assert r.plan(store,NOW,weather=True)==("acer","era5","forecast")
    saved=r.recover(store,r.plan(store,NOW,weather=True),clock=lambda:NOW)
    assert calls==["acer","era5","forecast"]
    assert saved["acer"]["http_status"]==503 and saved["era5"]["reason_code"]=="timeout"
    assert saved["forecast"]["outcome"]=="acquired" and saved["forecast"]["records"]==7
    assert "private raw text" not in repr(r.journal(store))
    assert not r.plan(store,NOW+timedelta(minutes=30),weather=True)
    assert r.plan(store,NOW+timedelta(hours=1),weather=True)==("acer","era5")
    rows={x["source"]:x for x in session_health({"secondary_recovery":saved},NOW)}
    assert rows["ACER · LNG"]["attempt_basis"]=="secondary_background"
    assert rows["ACER · LNG"]["attempt_http_status"]==503


def test_terna_partial_actual_preserves_independent_outlook(monkeypatch):
    end=tr.terna_power.latest_day(NOW)
    power={"acquired":NOW.isoformat(),"first":end-timedelta(days=13),"last":end,
           "rows":[{"gas_day":str(end),"metric":"Thermal","gwh":12.,
                    "valid_slots":24,"expected_slots":24}],
           "warning":"partial","service_diagnostics":{"Total Load":{
               "outcome":"failed","http_status":403,"reason_code":"access_denied","at":NOW.isoformat()}}}
    forward={"acquired":NOW.isoformat(),"rows":[]}
    monkeypatch.setattr(tr.terna_power,"load_power",lambda *a,**k:power)
    monkeypatch.setattr(tr.terna_forward,"acquire",lambda *a,**k:(forward,[]))
    result=tr.acquire("fixture-client","fixture-secret",("power","forward"),clock=lambda:NOW)
    assert result["attempts"]["power"]["outcome"]=="partial"
    assert result["attempts"]["forward"]["outcome"]=="acquired"
    a={};b={}
    tr.apply(a,result,NOW)
    assert a[CACHE]["power"] is power and a[CACHE]["forward"] is forward
    assert not b and "fixture-secret" not in repr(result)
    assert not tr.plan(a,NOW+timedelta(hours=1))
    assert tr.plan(a,NOW+timedelta(hours=6))==("power","forward")


def test_terna_oauth_failure_does_not_repeat_token_request(monkeypatch):
    error=tr.terna_power.TernaBatchError(["fixture"],{"OAuth":{"outcome":"failed","http_status":401,
        "reason_code":"access_denied","at":NOW.isoformat()}})
    def fail(*a,**k):raise error
    monkeypatch.setattr(tr.terna_power,"load_power",fail)
    def forbidden(*a,**k):raise AssertionError("Do not retry OAuth")
    monkeypatch.setattr(tr.terna_forward,"acquire",forbidden)
    result=tr.acquire("client","secret",("power","forward"),clock=lambda:NOW)
    assert result["items"]=={} and set(result["attempts"])=={"power"}
    assert result["attempts"]["power"]["http_status"]==401
    assert result["services"]["OAuth"]["outcome"]=="failed"


def test_public_scheduler_can_run_only_secondary_sources(tmp_path,monkeypatch):
    from gasops_app import operational_acquisition as ops
    store=Store(tmp_path/"db.sqlite3")
    monkeypatch.setattr(ops,"network_allowed",lambda:True)
    called=[]
    monkeypatch.setattr(r,"recover",lambda store,work,**kw:called.append(work))
    job=ops.schedule(store,None,NOW,sources=(),secondary=True,weather=False)
    job.result(timeout=5)
    assert called==[("acer",)]


def test_acer_background_recognizes_new_release_after_weekend_cache(tmp_path):
    import json
    store=Store(tmp_path/"db.sqlite3")
    friday=datetime(2026,11,27,18,tzinfo=timezone.utc)
    sunday=datetime(2026,11,29,12,tzinfo=timezone.utc)
    row={"at":sunday.isoformat(),"acquired":friday.isoformat(),"outcome":"cached","latest_eu":"2026-11-27"}
    store.cache(r.JOURNAL,sunday.isoformat(),json.dumps({"acer":row}))
    assert not r.plan(store,datetime(2026,11,30,17,29,tzinfo=timezone.utc))
    assert r.plan(store,datetime(2026,11,30,17,30,tzinfo=timezone.utc))==("acer",)


def test_acer_cached_attempt_does_not_restart_revision_clock(tmp_path):
    import json
    store=Store(tmp_path/"db.sqlite3")
    acquired=datetime(2026,11,27,12,tzinfo=timezone.utc)
    at=acquired+timedelta(hours=70)
    row={"at":at.isoformat(),"acquired":acquired.isoformat(),"outcome":"cached","latest_eu":"2026-11-27"}
    store.cache(r.JOURNAL,at.isoformat(),json.dumps({"acer":row}))
    assert not r.plan(store,acquired+timedelta(hours=71))
    assert r.plan(store,acquired+timedelta(hours=72))==("acer",)


def test_secondary_respects_server_retry_after_even_on_force(tmp_path):
    import json
    store=Store(tmp_path/"db.sqlite3")
    row={"at":NOW.isoformat(),"outcome":"failed","http_status":429,"retry_after_seconds":43200}
    store.cache(r.JOURNAL,NOW.isoformat(),json.dumps({"acer":row}))
    assert not r.plan(store,NOW+timedelta(hours=7),force=True)
    assert r.plan(store,NOW+timedelta(hours=12),force=True)==("acer",)
