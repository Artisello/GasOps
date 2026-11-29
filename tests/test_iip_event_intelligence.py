from datetime import datetime,timedelta,timezone
import json
import pytest
from gasops_app.italian_network import load_network_assets
from gasops_app.italian_network_events import iip_events
from gasops_app.gas_calendar import closed_gas_day,gas_day_bounds
from gasops_app.operational_sources import cached_iip_for_day
from gasops_app.store import Store
from gasops_app import public_data
from gasops_app.iip_view import project_messages

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)

def fixture():
    network=load_network_assets()
    b=next(b for b in network.bindings if b.provider=="ALSI")
    start,stop=gas_day_bounds(DAY)
    row={"messageId":"fixture","assetCode":b.external_id,"countryCode":"IT","eventStatus":"Active",
         "publicationDateTime":(NOW-timedelta(days=2)).isoformat(),
         "eventStart":start.isoformat(),"eventStop":stop.isoformat()}
    return network,row

def edition(rows,at=NOW):
    return {"messages":rows,"acquired":at,"source_url":"https://iip.gie.eu/"}

def test_duplicate_editions_and_new_revocation():
    n,row=fixture()
    old=edition([row],NOW-timedelta(days=1))
    new=edition([row])
    combined={**new,"historical_editions":[new,old]}
    events,unknown=iip_events(n,combined,DAY,DAY)
    assert len(events)==1 and unknown==0 and events[0]["retrieved_at"]==NOW
    revoked={**row,"eventStatus":"Revoked","publicationDateTime":(NOW-timedelta(hours=1)).isoformat()}
    new=edition([revoked])
    assert iip_events(n,{**new,"historical_editions":[new,old]},DAY,DAY)==((),0)

@pytest.mark.parametrize("changes",[
    {"publicationDateTime":(NOW+timedelta(hours=1)).isoformat()},
    {"publicationDateTime":"2026-11-28T10:00:00"},
    {"eventStatus":"Revoked"},
])
def test_unordered_or_future_revision_withheld(changes):
    n,row=fixture()
    events,unknown=iip_events(n,edition([row,{**row,**changes}]),DAY,DAY)
    assert not events and unknown==1

def test_outside_window_and_foreign_not_unresolved():
    n,row=fixture()
    foreign={**row,"messageId":"foreign","countryCode":"DE","assetCode":"unknown"}
    past={**row,"messageId":"past","assetCode":"unknown",
          "eventStart":(NOW-timedelta(days=10)).isoformat(),"eventStop":(NOW-timedelta(days=9)).isoformat()}
    events,unknown=iip_events(n,edition([row,foreign,past]),DAY,DAY)
    assert len(events)==1 and unknown==0

def test_conflicting_explicit_ids_never_fall_back_to_generic_id():
    _,row=fixture()
    projected=project_messages([{**row,"ummId":"different","id":"generic"}])
    assert projected[0]["message_id"] is None

def test_seven_cache_editions_bounded_no_network(tmp_path,monkeypatch):
    store=Store(tmp_path/"state.sqlite3")
    monkeypatch.setattr(public_data,"utc_now",lambda:NOW)
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**kw:pytest.fail("network"))
    raw=lambda name:json.dumps({"data":[{"messageId":name}],"meta":{"last_page":1,"current_page":1,"per_page":20,"total":1}})
    for offset in (0,6,7):
        store.cache("iip-active-v2-"+str(DAY-timedelta(days=offset)),(NOW-timedelta(days=offset+1)).isoformat(),raw(str(offset)))
    result=cached_iip_for_day(store,NOW,DAY)
    assert result["historical_active_copy"]
    assert len(result["historical_editions"])==2
    assert {e["messages"][0]["messageId"] for e in result["historical_editions"]}=={"0","6"}
    assert result["reported_total"]==1
