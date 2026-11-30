from datetime import date,datetime,timezone
from types import SimpleNamespace
import json

import pytest

from gasops_app import entsog_programme_recovery as p
from gasops_app.public_data import SourceUnavailable,SourceNoObservation,cached_only

DAY=date(2026,11,28)
NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)
BINDING=SimpleNamespace(mapping_confidence="confirmed",point_direction="IT-TSO-0001ITP-00093entry",
                        infrastructure_id="fixture")


def record(indicator,**changes):
    return {"operatorKey":"IT-TSO-0001","pointKey":"ITP-00093","directionKey":"entry",
            "indicator":indicator,"periodType":"day","unit":"kWh/d","value":2000000,
            "periodFrom":"2026-11-28T06:00:00+01:00","periodTo":"2026-11-29T06:00:00+01:00",
            "lastUpdateDateTime":"2026-11-28T04:00:00Z","id":"fixture",**changes}


def parsed(kw,*,total=1,**changes):
    return kw["parse"](json.dumps({"operationalData":[record(kw["params"]["indicator"],**changes)],
                    "meta":{"count":1,"total":total,"offset":0}}),NOW)


def test_nomination_404_does_not_prevent_renomination(monkeypatch):
    calls=[]
    def get(store,**kw):
        calls.append(kw)
        if kw["params"]["indicator"]=="Nomination":
            raise SourceUnavailable("HTTP 404",code="http_error",http_status=404)
        return parsed(kw,total=2)
    monkeypatch.setattr(p,"retrieve",get)
    report=p.recover(None,BINDING,DAY,now=NOW)
    assert [q["params"]["indicator"] for q in calls]==list(p.INDICATORS)
    assert all(q["params"]["from"]==q["params"]["to"]==str(DAY) and q["attempts"]==1 for q in calls)
    assert all(q["key"].startswith(p.CACHE_PREFIX) for q in calls)
    nom,ren=(report["services"][i] for i in p.INDICATORS)
    assert nom["http_status"]==404 and nom["outcome"]=="failed" and nom["value_gwh_d"] is None
    assert ren["value_gwh_d"]=="2" and ren["outcome"]=="partial"
    assert not ren["pagination_verified"] and not report["qualified_comparison"]
    assert ren["revisions"][0]["source_id"]=="fixture"


@pytest.mark.parametrize("status",[401,403,429])
def test_access_denial_or_rate_limit_defers_second_request(monkeypatch,status):
    calls=[]
    def get(store,**kw):
        calls.append(kw)
        raise SourceUnavailable("Rejected",http_status=status)
    monkeypatch.setattr(p,"retrieve",get)
    report=p.recover(None,BINDING,DAY,now=NOW)
    assert len(calls)==1
    assert report["services"]["Renomination"]["outcome"]=="deferred"


def test_zero_is_not_missing_and_no_observation_is_not_404(monkeypatch):
    def get(store,**kw):
        if kw["params"]["indicator"]=="Nomination":raise SourceNoObservation("Empty")
        return parsed(kw,value=0)
    monkeypatch.setattr(p,"retrieve",get)
    result=p.recover(None,BINDING,DAY,now=NOW)["services"]
    assert result["Nomination"]["outcome"]=="no_observation"
    assert result["Renomination"]["value_gwh_d"]=="0"
    assert result["Renomination"]["pagination_verified"]


def test_scope_and_offline_guard(monkeypatch):
    monkeypatch.setattr(p,"retrieve",lambda *a,**k:pytest.fail("Unexpected request"))
    with pytest.raises(ValueError):
        p.recover(None,BINDING,NOW.date(),now=NOW)
    with pytest.raises(ValueError):
        p.recover(None,SimpleNamespace(mapping_confidence="candidate"),DAY,now=NOW)
    with cached_only():
        report=p.recover(None,BINDING,DAY,now=NOW)
    assert all(r["outcome"]=="deferred" for r in report["services"].values())


def test_wrong_indicator_rejected_and_cached_timestamp_retained(monkeypatch):
    def get(store,**kw):
        if kw["params"]["indicator"]=="Nomination":
            with pytest.raises(ValueError,match="Indicatore"):
                kw["parse"](json.dumps({"operationalData":[record("Physical Flow")]}),NOW)
            raise SourceUnavailable("Scope",code="scope_mismatch")
        page=kw["parse"](json.dumps({"operationalData":[record("Renomination")],
                                    "meta":{"count":1,"total":1}}),NOW,cached=True)
        return page
    monkeypatch.setattr(p,"retrieve",get)
    report=p.recover(None,BINDING,DAY,now=NOW)
    assert report["services"]["Nomination"]["reason_code"]=="scope_mismatch"
    ren=report["services"]["Renomination"]
    assert ren["cached"] and ren["http_status"] is None
    assert ren["acquired_at"]==NOW.isoformat()
