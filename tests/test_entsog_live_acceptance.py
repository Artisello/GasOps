from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
import pytest

from scripts import entsog_live_acceptance as a
from gasops_app.entsog import Month, FIELDS
from gasops_app.gas_calendar import closed_gas_day, gas_day_bounds
from gasops_app.italian_network import load_network_assets, verified_bindings
from gasops_app.public_data import SourceUnavailable

NOW=datetime(2026,12,1,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


@pytest.fixture
def fixture(monkeypatch):
    network=load_network_assets()
    bindings=tuple(verified_bindings(network))
    publication=gas_day_bounds(DAY)[1]
    values={(DAY,f):1 for f in FIELDS}
    catalog={"rows":[{"operatorKey":b.operator_id,"pointKey":b.external_id,
                      "directionKey":b.direction,"pointLabel":b.expected_label,
                      "hasData":True,"isInvalid":False} for b in bindings],
             "conflicts":[],"cached":False,"failed":False}
    monkeypatch.setattr(a,"load_catalog",lambda *args,**kw:catalog)
    monkeypatch.setattr(a,"load_range",lambda *args,**kw:Month(values,{},NOW,False,False,
        metadata_warning=True,revisions={k:publication for k in values},publications={k:"provisional" for k in values}))
    def flow(store,b,first,last,**kw):
        r=SimpleNamespace(indicator="Physical Flow",gas_day=DAY,value=Decimal(0),
            publication_status="Provisional",quality_status="valid",retrieved_at=NOW,observed_at=publication.isoformat())
        return SimpleNamespace(records=[r],partial=True,failed=False,cached=False,acquired=NOW,
            partial_reasons=("pagination_unverified",),refresh_reason_code=None,
            refresh_http_status=None,refresh_retry_after_seconds=None)
    monkeypatch.setattr(a,"load_point",flow)
    monkeypatch.setattr(a,"load_interruptions",lambda store,b,first,last,**kw:{
        "records":(),"acquired":NOW,"first":first,"last":last,"partial":False,
        "cached":False,"failed":False,"received_records":0,"reported_total":0})
    return network,bindings


def run(network,**kwargs):
    return a.acceptance(None,network,DAY,sha="fixture",clock=lambda:NOW,pause=lambda _:None,**kwargs)


def test_numeric_coverage_is_not_qualification(fixture):
    network,bindings=fixture
    r=run(network)
    s=r["summary"]
    assert s["point_numeric"]==s["point_attempted"]==s["point_expected"]==len(bindings)
    assert s["point_confirmed"]==s["point_qualified"]==s["point_revision_scope_complete"]==0
    assert s["srg_numeric"]==3 and s["srg_confirmed"]==0 and not s["srg_qualified"]
    assert s["event_complete"]==len(bindings)
    assert all(row["value_gwh_d"]=="0" for row in r["points"].values())
    assert not r["national_balance_certified"] and not r["qualification_changed"]


def test_event_404_is_not_zero_and_denominator_is_retained(fixture,monkeypatch):
    network,bindings=fixture
    monkeypatch.setattr(a,"load_interruptions",lambda *args,**kw:(_ for _ in ()).throw(
        SourceUnavailable("HTTP 404",code="http_error",http_status=404)))
    r=run(network)
    assert r["summary"]["event_attempted"]==len(bindings)
    assert r["summary"]["event_complete"]==0
    assert all(row["http_status"]==404 and "received_records" not in row for row in r["interruptions"].values())


@pytest.mark.parametrize("code,status,attempts,reason",[("rate_limit",429,1,"provider_pause"),
                                                       ("timeout",None,2,"consecutive_transport_failures")])
def test_provider_stop_preserves_unattempted_scope(fixture,monkeypatch,code,status,attempts,reason):
    network,bindings=fixture
    def failure(*args,**kw):
        raise SourceUnavailable("fixture",code=code,http_status=status)
    monkeypatch.setattr(a,"load_point",failure)
    r=run(network)
    assert r["stopped_reason"]==reason
    assert r["summary"]["point_attempted"]==attempts
    assert r["summary"]["point_expected"]==len(bindings)
    assert r["summary"]["event_attempted"]==0


def test_failed_catalog_stops_before_flow_requests(fixture,monkeypatch):
    network,_=fixture
    monkeypatch.setattr(a,"load_catalog",lambda *args,**kw:(_ for _ in ()).throw(
        SourceUnavailable("HTTP 404",http_status=404)))
    monkeypatch.setattr(a,"load_range",lambda *args,**kw:pytest.fail("Unexpected live request"))
    r=run(network)
    assert r["stopped_reason"]=="catalog_unverified"
    assert r["summary"]["point_attempted"]==r["summary"]["srg_numeric"]==0
