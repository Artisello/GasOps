from datetime import date,datetime,timezone
import json
import pytest
from gasops_app import entsog_network as n
from gasops_app.italian_network import load_network_assets
from gasops_app.public_data import SourceSchemaError

DAY=date(2026,11,26)
NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)

def catalog():return load_network_assets().sources["opd"]

def test_catalog_candidate_is_not_mapped_national_production():
    network=load_network_assets()
    assert n.production_catalog_match(network.sources["opd"])
    assert not any(b.point_direction==n.PRODUCTION_POINT for b in network.bindings)

@pytest.mark.parametrize("status,expected",[("Confirmed","1"),("Provisional","1"),("Unknown",None)])
def test_bounded_flow_only_and_no_national_promotion(monkeypatch,status,expected):
    calls=[]
    def retrieve(store,**kw):
        calls.append(kw)
        raw={"operatorKey":"IT-TSO-0001","pointKey":"PRD-00154","directionKey":"entry",
             "indicator":"Physical Flow","unit":"kWh/d","periodType":"day","value":1000000,
             "id":"fixture","periodFrom":"2026-11-26T06:00:00+01:00","periodTo":"2026-11-27T06:00:00+01:00",
             "lastUpdateDateTime":"2026-11-27T12:00:00+01:00","flowStatus":status}
        return kw["parse"](json.dumps({"operationalData":[raw],"meta":{"count":1,"total":1,"offset":0}}),NOW)
    monkeypatch.setattr(n,"retrieve",retrieve)
    result=n.load_production_candidate(None,catalog(),DAY,DAY,now=NOW)
    assert len(calls)==1 and calls[0]["params"]["indicator"]=="Physical Flow"
    assert result["rows"][0]["value_gwh_d"]==expected
    assert result["national_qualified"] is False and result["pagination_verified"]
    json.dumps(result,allow_nan=False)

def test_reject_unverified_catalog_before_network(monkeypatch):
    monkeypatch.setattr(n,"retrieve",lambda *a,**kw:pytest.fail("Unexpected network call"))
    with pytest.raises(SourceSchemaError):n.load_production_candidate(None,{"rows":[]},DAY,DAY,now=NOW)
