from datetime import datetime,timedelta,timezone
import json

from gasops_app import event_recovery as r,public_data
from gasops_app.italian_network import load_network_assets,verified_bindings
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.store import Store

NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def test_piombino_404_then_covering_window(monkeypatch,tmp_path):
    network=load_network_assets()
    b=next(b for b in verified_bindings(network) if b.point_direction==r.PIOMBINO)
    key="interruptions:"+b.point_direction
    store=Store(tmp_path/"events.sqlite3")
    old=NOW-timedelta(hours=6)
    saved={"event_attempts":{key:{"period":str(DAY),"at":old.isoformat(),"outcome":"failed",
                                  "http_status":404,"reason_code":"http_error"}}}
    calls=[]
    def load(store,binding,first,last,**kwargs):
        calls.append((first,last))
        raw=json.dumps({"interruptions":[],"meta":{"count":0,"total":0}})
        store.cache(f"italian-map-interruptions-v1:{binding.point_direction}:{first}:{last}",NOW.isoformat(),raw)
        from gasops_app.italian_network_events import parse_interruptions
        return parse_interruptions(raw,NOW,binding,first,last)
    monkeypatch.setattr(r,"load_interruptions",load)
    r.execute(store,((key,b,DAY),),saved,clock=lambda:NOW,pause=0)
    assert calls==[(DAY-timedelta(days=1),DAY)]
    assert saved["event_attempts"][key]["request_mode"]=="covering"
    assert saved["event_attempts"][key]["outcome"]=="complete"
    copies=r.cached_interruptions(store,network,DAY,NOW)
    assert len(copies)==1 and copies[0]["first"]==DAY-timedelta(days=1)
    diag=next(x for x in r.point_diagnostics(network,saved,DAY,NOW,{b.point_direction:copies[0]}) if x["point_direction"]==b.point_direction)
    assert diag["state"]=="complete" and diag["response_evidence"]=="no_positive_records_returned"


def test_repeated_404_stays_failed_and_alternates_requests(monkeypatch,tmp_path):
    network=load_network_assets()
    b=next(b for b in verified_bindings(network) if b.point_direction==r.PIOMBINO)
    key="interruptions:"+b.point_direction
    store=Store(tmp_path/"events.sqlite3")
    now=[NOW];calls=[]
    def fail(store,binding,first,last,**kwargs):
        calls.append((first,last))
        raise public_data.SourceUnavailable("HTTP 404",code="http_error",http_status=404)
    monkeypatch.setattr(r,"load_interruptions",fail)
    saved={}
    for _ in range(3):
        r.execute(store,((key,b,DAY),),saved,clock=lambda:now[0],pause=0)
        assert saved["event_attempts"][key]["outcome"]=="failed"
        assert not r.cached_interruptions(store,network,DAY,now[0])
        now[0]+=timedelta(hours=6)
    assert calls==[(DAY,DAY),(DAY-timedelta(days=1),DAY),(DAY,DAY)]
    assert saved["event_attempts"][key]["failure_streak"]==3
