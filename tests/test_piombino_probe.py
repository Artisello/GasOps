from datetime import datetime,timezone,timedelta
import json

import pytest

from gasops_app import piombino_probe as p,public_data
from gasops_app.italian_network import load_network_assets,verified_bindings
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.store import Store
from gasops_app.operational_acquisition import journal

NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


@pytest.fixture
def setup(monkeypatch,tmp_path):
    network=load_network_assets()
    bindings={b.point_direction:b for b in verified_bindings(network)}
    rows=[{"operatorKey":b.operator_id,"pointKey":b.external_id,"directionKey":b.direction,
           "pointLabel":b.expected_label,"hasData":True,"isInvalid":False}
          for b in (bindings[p.PIOMBINO],bindings[p.CONTROL])]
    catalog={"rows":rows,"conflicts":[],"acquired":NOW,"cached":False,"failed":False}
    monkeypatch.setattr(p,"load_catalog",lambda *a,**kw:catalog)
    return network,Store(tmp_path/"probe.sqlite3"),catalog


@pytest.mark.parametrize("control_status,expected",[(200,"point_or_endpoint_specific_404"),(404,"shared_endpoint_404")])
def test_comparison_localizes_404_without_inventing_zero(monkeypatch,setup,control_status,expected):
    network,store,_=setup
    calls=[]
    def get(store,**kw):
        calls.append(kw)
        params=kw["params"]
        if kw["url"]==p.URL:
            raw={"operationalData":[{"operatorKey":"IT-TSO-0001","pointKey":"LNG-00069","directionKey":"entry",
                "indicator":"Physical Flow","unit":"kWh/d","periodType":"day","value":2000000,
                "periodFrom":str(DAY)+"T06:00:00+01:00","periodTo":str(DAY+timedelta(days=1))+"T06:00:00+01:00"}],
                "meta":{"count":1,"total":1,"offset":0}}
            return kw["parse"](json.dumps(raw),NOW)
        if params["pointKey"]=="LNG-00069" or control_status==404:
            raise public_data.SourceUnavailable("HTTP 404",code="http_error",http_status=404)
        return kw["parse"](json.dumps({"interruptions":[],"meta":{"count":0,"total":0}}),NOW)
    monkeypatch.setattr(p,"retrieve",get)
    report=p.probe(store,network,DAY,now=NOW,clock=lambda:NOW,pause=lambda _:None)
    assert report["conclusion"]==expected and report["outage_certified"] is False
    assert len(calls)==3 and all(c["attempts"]==1 and c["key"].startswith(p.PREFIX) for c in calls)
    assert report["services"]["Piombino · interruzioni"]["http_status"]==404
    assert "positive_records" not in report["services"]["Piombino · interruzioni"]
    if control_status==200:assert report["services"]["Ravenna · interruzioni"]["positive_records"]==0


def test_catalog_mismatch_or_cached_catalog_prevents_requests(monkeypatch,setup):
    network,store,catalog=setup
    monkeypatch.setattr(p,"retrieve",lambda *a,**kw:pytest.fail("Unexpected data query"))
    catalog["rows"][0]["pointLabel"]="Wrong point"
    assert p.probe(store,network,DAY,now=NOW)["conclusion"]=="catalog_identity_unverified"
    catalog["rows"][0]["pointLabel"]="PIOMBINO TERMINAL"
    catalog["cached"]=True
    assert p.probe(store,network,DAY,now=NOW)["conclusion"]=="catalog_identity_unverified"


def test_429_persists_provider_embargo_and_defers_remaining_calls(monkeypatch,setup):
    network,store,_=setup
    calls=[]
    def get(*a,**kw):
        calls.append(kw)
        raise public_data.SourceUnavailable("HTTP 429",code="rate_limit",http_status=429,retry_after_seconds=3600)
    monkeypatch.setattr(p,"retrieve",get)
    report=p.probe(store,network,DAY,now=NOW,clock=lambda:NOW,pause=lambda _:None)
    assert len(calls)==1 and report["services"]["Piombino · interruzioni"]["outcome"]=="deferred"
    assert p.provider_paused(journal(store),"entsog",NOW+timedelta(minutes=40))
    assert p.probe(store,network,DAY,now=NOW,clock=lambda:NOW)["services"]["Catalogo"]["outcome"]=="deferred"


def test_no_network_and_future_day_guard(monkeypatch,setup):
    network,store,_=setup
    monkeypatch.setattr(p,"load_catalog",lambda *a,**kw:pytest.fail("Unexpected catalog request"))
    with public_data.cached_only():
        report=p.probe(store,network,DAY,now=NOW)
    assert report["services"]["Catalogo"]["outcome"]=="deferred"
    with pytest.raises(ValueError):
        p.probe(store,network,DAY+timedelta(days=1),now=NOW)


@pytest.mark.parametrize("payload",[[],{"interruptions":[],"meta":[]},{"interruptions":[None],"meta":{"count":1,"total":1}}])
def test_interruption_invalid_envelope_is_controlled(setup,payload):
    network,_,_=setup
    binding=next(b for b in verified_bindings(network) if b.point_direction==p.PIOMBINO)
    with pytest.raises(public_data.SourceSchemaError):
        p.parse_interruptions(json.dumps(payload),NOW,binding,DAY,DAY)


def test_identical_interruptions_do_not_certify_coverage(setup):
    network,_,_=setup
    binding=next(b for b in verified_bindings(network) if b.point_direction==p.PIOMBINO)
    event={"operatorKey":binding.operator_id,"pointKey":binding.external_id,"directionKey":binding.direction,
           "unit":"kWh/d","value":0,"id":"fixture",
           "periodFrom":str(DAY)+"T06:00:00+01:00","periodTo":str(DAY+timedelta(days=1))+"T06:00:00+01:00"}
    result=p.parse_interruptions(json.dumps({"interruptions":[event,event],"meta":{"count":2,"total":2}}),
                                 NOW,binding,DAY,DAY)
    assert result["partial"] and result["duplicate_records"] and len(result["records"])==1
