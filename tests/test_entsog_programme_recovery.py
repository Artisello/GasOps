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


def test_nomination_failure_cooldown_is_scoped_and_persists(tmp_path,monkeypatch):
    from datetime import timedelta
    from gasops_app.store import Store
    store=Store(tmp_path/"state.sqlite3")
    calls=[]
    def get(store,**kw):
        calls.append(kw)
        if kw["params"]["indicator"]=="Nomination":
            raise SourceUnavailable("HTTP 404",code="http_error",http_status=404)
        return parsed(kw,value=0)
    monkeypatch.setattr(p,"retrieve",get)
    report=p.recover(store,BINDING,DAY,now=NOW,clock=lambda:NOW)
    assert report["services"]["Nomination"]["next_retry_at"]==(NOW+timedelta(hours=6)).isoformat()
    assert all(c["timeout"]==(5,65) for c in calls)
    calls.clear()
    later=NOW+timedelta(hours=1)
    report=p.recover(Store(store.path),BINDING,DAY,now=later,refresh=True,clock=lambda:later)
    assert [c["params"]["indicator"] for c in calls]==["Renomination"]
    nom=report["services"]["Nomination"]
    assert nom["outcome"]=="deferred" and nom["last_http_status"]==404 and nom["value_gwh_d"] is None
    calls.clear()
    later=NOW+timedelta(hours=6)
    p.recover(Store(store.path),BINDING,DAY,now=later,clock=lambda:later)
    assert len(calls)==2


def test_programme_rate_limit_pauses_other_sessions_and_background(tmp_path,monkeypatch):
    from datetime import timedelta
    from gasops_app.store import Store
    from gasops_app.operational_acquisition import journal
    from gasops_app.event_recovery import provider_paused
    store=Store(tmp_path/"state.sqlite3")
    calls=[]
    def get(store,**kw):
        calls.append(kw)
        raise SourceUnavailable("HTTP 429",code="rate_limit",http_status=429,retry_after_seconds=7200)
    monkeypatch.setattr(p,"retrieve",get)
    p.recover(store,BINDING,DAY,now=NOW,clock=lambda:NOW)
    later=NOW+timedelta(hours=1)
    reopened=Store(store.path)
    assert provider_paused(journal(reopened),"entsog",later)
    report=p.recover(reopened,BINDING,DAY,now=later,clock=lambda:later)
    assert len(calls)==1
    assert all(r["outcome"]=="deferred" for r in report["services"].values())
    assert all(r["next_retry_at"]==(NOW+timedelta(hours=2)).isoformat() for r in report["services"].values())


def test_no_result_message_is_not_a_valid_empty_publication(monkeypatch):
    def get(store,**kw):
        with pytest.raises(ValueError) as error:
            kw["parse"]('{"message":"No result found"}',NOW)
        assert error.value.diagnostic_code=="provider_error"
        raise SourceUnavailable("Provider response",code="provider_error")
    monkeypatch.setattr(p,"retrieve",get)
    report=p.recover(None,BINDING,DAY,now=NOW)
    assert all(r["outcome"]=="failed" and r["value_gwh_d"] is None for r in report["services"].values())
    assert not report["qualified_comparison"]
