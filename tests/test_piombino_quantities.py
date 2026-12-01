from datetime import datetime,timedelta,timezone
import json
import pytest

from gasops_app import piombino_quantities as q
from gasops_app import operational_acquisition as ops
from gasops_app import public_data
from gasops_app.gas_calendar import closed_gas_day,gas_day_bounds
from gasops_app.italian_network import load_network_assets
from gasops_app.store import Store

NOW=datetime(2026,12,1,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


@pytest.fixture
def setup(tmp_path):
    network=load_network_assets()
    store=Store(tmp_path/"quantities.sqlite3")
    return network,store,q.binding_for(network)


def record(indicator,value,**changes):
    a,z=gas_day_bounds(DAY)
    return {"operatorKey":"IT-TSO-0001","pointKey":"LNG-00069","directionKey":"entry",
            "indicator":indicator,"value":value,"unit":"kWh/d","periodType":"day",
            "periodFrom":a.isoformat(),"periodTo":z.isoformat(),"id":indicator,
            "lastUpdateDateTime":(NOW-timedelta(hours=1)).isoformat(),**changes}


def raw(rows,total=None):
    return json.dumps({"operationalData":rows,"meta":{"count":len(rows),"total":len(rows) if total is None else total,"offset":0}})


def seed_404(store,day=DAY):
    ops.checkpoint(store,NOW.isoformat(),event_attempts={"interruptions:"+q.PIOMBINO:
                   {"period":str(day),"at":NOW.isoformat(),"outcome":"failed","http_status":404,"reason_code":"http_error"}})


def test_separate_quantities_preserve_zero_and_original_interval(setup):
    _,_,binding=setup
    a,z=gas_day_bounds(DAY)
    result=q.parse(raw([record(q.INDICATORS[0],0),
                        record(q.INDICATORS[1],2500000,periodFrom=(a-timedelta(days=1)).isoformat())]),binding,DAY,NOW)
    planned,unplanned=result["records"]
    assert float(planned["value_gwh_d"])==0 and planned["exact_gas_day"]
    assert float(unplanned["value_gwh_d"])==2.5 and not unplanned["exact_gas_day"]
    assert result["pagination_verified"]
    assert not result["event_coverage_certified"] and not result["outage_certified"]


@pytest.mark.parametrize("changes",[{"pointKey":"LNG-00082"},{"indicator":"Physical Flow"},
    {"unit":"MWh"},{"value":-1},{"lastUpdateDateTime":(NOW+timedelta(hours=1)).isoformat()}])
def test_invalid_records_are_rejected(setup,changes):
    _,_,binding=setup
    row=record(q.INDICATORS[0],1)
    row.update(changes)
    with pytest.raises(public_data.SourceSchemaError):q.parse(raw([row]),binding,DAY,NOW)


def test_conflicting_versions_and_mismatched_metadata_do_not_certify_events(setup):
    _,_,binding=setup
    result=q.parse(raw([record(q.INDICATORS[0],0),record(q.INDICATORS[0],1)],total=3),binding,DAY,NOW)
    assert result["records"][0]["state"]=="conflict" and result["records"][0]["value_gwh_d"] is None
    assert not result["pagination_verified"] and not result["event_coverage_certified"]


def test_recovery_scoped_to_404_and_persists_without_changing_event_journal(setup,monkeypatch):
    network,store,binding=setup
    assert not q.due(ops.journal(store),DAY,NOW)
    seed_404(store)
    assert q.due(ops.journal(store),DAY,NOW)
    assert not q.due(ops.journal(store),DAY-timedelta(days=1),NOW)
    before=ops.journal(store)["event_attempts"]
    from gasops_app import italian_network_sources
    monkeypatch.setattr(italian_network_sources,"load_catalog",lambda *a,**kw:network.sources["opd"])
    calls=[]
    def load(s,b,d):
        calls.append(d)
        payload=raw([record(q.INDICATORS[0],0),record(q.INDICATORS[1],1000000)])
        s.cache(q.PREFIX+str(d),NOW.isoformat(),payload)
        return q.parse(payload,b,d,NOW)
    monkeypatch.setattr(q,"load",load)
    assert not q.recover(store,network,DAY,NOW,clock=lambda:NOW)
    reopened=Store(store.path)
    saved=ops.journal(reopened)
    assert saved["event_attempts"]==before
    assert not q.due(saved,DAY,NOW+timedelta(hours=11))
    assert q.due(saved,DAY,NOW+timedelta(hours=12))
    report=q.cached_report(reopened,network,DAY,NOW)
    assert report["cached"] and len(report["records"])==2 and not report["event_coverage_certified"]
    assert not q.recover(reopened,network,DAY,NOW,clock=lambda:NOW)
    assert calls==[DAY]


def test_429_shares_provider_pause(setup,monkeypatch):
    network,store,_=setup
    seed_404(store)
    from gasops_app import italian_network_sources
    monkeypatch.setattr(italian_network_sources,"load_catalog",lambda *a,**kw:network.sources["opd"])
    def limited(*a):
        raise public_data.SourceUnavailable("quota",code="rate_limit",http_status=429,retry_after_seconds=7200)
    monkeypatch.setattr(q,"load",limited)
    assert q.recover(store,network,DAY,NOW,clock=lambda:NOW)
    saved=ops.journal(store)
    assert q.provider_paused(saved,"entsog",NOW+timedelta(hours=1))
    assert not q.due(saved,DAY,NOW+timedelta(hours=1))
    assert q.cached_report(store,network,DAY,NOW) is None


def test_live_provider_aliases_and_na_interval_from_november_28(setup):
    """Field projection of the two records in CI #809, artifact 15478015816."""
    from datetime import date
    _,_,binding=setup
    day=date(2026,11,28)
    rows=[{"operatorKey":"IT-TSO-0001","pointKey":"LNG-00069","directionKey":"entry",
           "indicator":label,"periodType":"day","periodFrom":"2026-11-28T08:00:00+01:00",
           "periodTo":"2026-11-29T08:00:00+01:00","unit":"kWh/d","value":"","flowStatus":"",
           "lastUpdateDateTime":published,"isNA":1,"dataSet":1}
          for label,published in (("Planned interruption of firm capacity","2025-02-20T14:02:21+01:00"),
                                 ("Unplanned interruption of firm capacity","2025-02-20T14:01:33+01:00"))]
    result=q.parse(raw(rows),binding,day,NOW)
    assert result["pagination_verified"]
    assert result["numeric_records"]==0 and result["unavailable_records"]==2
    assert {r["indicator"] for r in result["records"]}==set(q.INDICATORS)
    assert {r["provider_indicator"] for r in result["records"]}=={r["indicator"] for r in rows}
    assert all(r["value_gwh_d"] is None and not r["exact_gas_day"] and r["state"]=="unavailable" for r in result["records"])
    assert not result["outage_certified"] and not result["event_coverage_certified"]


def test_provider_alias_numeric_zero_is_not_na(setup):
    _,_,binding=setup
    result=q.parse(raw([record("Planned interruption of firm capacity",0)]),binding,DAY,NOW)
    assert result["numeric_records"]==1 and result["unavailable_records"]==0
    assert result["records"][0]["indicator"]==q.INDICATORS[0]
    assert float(result["records"][0]["value_gwh_d"])==0
