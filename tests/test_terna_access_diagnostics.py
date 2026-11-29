from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

import pytest

from gasops_app import terna_power as power
from gasops_app.terna_diagnostics import probe
from gasops_app.public_data import cached_only, SourceUnavailable

NOW = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)


def test_oauth_403_is_distinct_and_not_repeated_in_batch(monkeypatch):
    calls = []

    @contextmanager
    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        yield SimpleNamespace(status_code=403)

    monkeypatch.setattr(power.requests, "request", request)
    with power.token_batch():
        for _ in range(3):
            with pytest.raises(power.TernaHTTPError) as error:
                power.get_token("fixture-id", "fixture-secret")
            assert error.value.status == 403
            assert "OAuth" in str(error.value)
            assert "fixture-secret" not in str(error.value)
    assert len(calls) == 1
    assert calls[0][2]["headers"]["Content-Type"] == "application/x-www-form-urlencoded"


def test_service_403_contains_safe_correlation_id(monkeypatch):
    monkeypatch.setattr(power, "get_token", lambda *_: "fixture-token")
    calls = []

    @contextmanager
    def request(method, url, **kwargs):
        calls.append(kwargs)
        yield SimpleNamespace(status_code=403)

    monkeypatch.setattr(power.requests, "request", request)
    result = probe("id", "secret", "Total Load", now=NOW)
    assert result["oauth"] == "OK"
    assert result["status"] == "HTTP 403"
    assert result["business_id"] == calls[0]["headers"]["businessID"]
    UUID(result["business_id"])
    assert "fixture-token" not in str(result)
    assert calls[0]["allow_redirects"] is False


@pytest.mark.parametrize("blocked", [power.GEN, power.LOAD])
def test_one_service_denied_other_preserved(monkeypatch, blocked):
    day = power.latest_day(NOW)
    monkeypatch.setattr(power, "get_token", lambda *_: "fixture-token")

    def request(method, url, **kwargs):
        if url == blocked:
            raise power.TernaHTTPError(403, power._SERVICES[url])
        return {"test": True}

    monkeypatch.setattr(power, "_json_request", request)
    monkeypatch.setattr(power, "parse_power", lambda payload, kind, *args: [{"metric": kind, "gwh": 12}])
    result = power.load_power("id", "secret", day, day, now=NOW)
    assert len(result["rows"]) == 1
    assert result["rows"][0]["metric"] == ("load" if blocked == power.GEN else "generation")
    assert "HTTP 403" in result["warning"]


def test_probe_respects_disabled_network(monkeypatch):
    monkeypatch.setattr(power, "get_token", lambda *_: pytest.fail("unexpected network call"))
    with cached_only():
        result = probe("id", "secret", "OAuth", now=NOW)
    assert result["status"] == "Non verificato"


def test_probe_http_success_distinct_from_invalid_coverage(monkeypatch):
    monkeypatch.setattr(power, "get_token", lambda *_: "fixture-token")
    monkeypatch.setattr(power, "_json_request", lambda *a, **k: {})
    result = probe("id", "secret", "Actual Generation", now=NOW)
    assert result["oauth"] == "OK"
    assert result["status"] == "HTTP 200"
    assert "non validabile" in result["detail"]


def test_reject_unlisted_endpoint_before_network(monkeypatch):
    monkeypatch.setattr(power.requests, "request", lambda *a, **k: pytest.fail("unexpected network call"))
    with pytest.raises(SourceUnavailable):
        power._json_request("GET", "https://example.com/")


def test_all_services_denied_retains_http_and_correlation(monkeypatch):
    from gasops_app.public_data import acquisition_diagnostic_fields
    day=power.latest_day(NOW)
    monkeypatch.setattr(power,"get_token",lambda *_:"fixture-token")
    def request(method,url,**kwargs):
        raise power.TernaHTTPError(403,power._SERVICES[url],"b57aca2f-41b8-4a6e-a43c-2fc5f8309f94")
    monkeypatch.setattr(power,"_json_request",request)
    with pytest.raises(power.TernaBatchError) as error:
        power.load_power("id","secret",day,day,now=NOW)
    assert acquisition_diagnostic_fields(error.value)=={"reason_code":"access_denied","http_status":403}
    assert set(error.value.diagnostics)=={"Actual Generation","Total Load"}
    assert all(r["http_status"]==403 and r["stage"]=="service" for r in error.value.diagnostics.values())
    assert all(r["business_id"]=="b57aca2f-41b8-4a6e-a43c-2fc5f8309f94" for r in error.value.diagnostics.values())


def test_auth_failure_does_not_claim_data_endpoint_was_queried(monkeypatch):
    def token(*args):
        raise power.TernaHTTPError(403,power._SERVICES[power.TOKEN])
    monkeypatch.setattr(power,"get_token",token)
    monkeypatch.setattr(power,"_json_request",lambda *a,**k:pytest.fail("Unexpected data call"))
    with pytest.raises(power.TernaBatchError) as error:
        power.load_power("id","secret",power.latest_day(NOW),power.latest_day(NOW),now=NOW)
    assert set(error.value.diagnostics)=={"OAuth"}
    assert error.value.diagnostics["OAuth"]["stage"]=="oauth"


def test_rate_limit_stops_other_http_requests_in_same_batch(monkeypatch):
    calls=[]
    @contextmanager
    def request(method,url,**kwargs):
        calls.append(url)
        yield SimpleNamespace(status_code=429)
    monkeypatch.setattr(power.requests,"request",request)
    with power.token_batch():
        with pytest.raises(power.TernaHTTPError):
            power._json_request("GET",power.GEN)
        with pytest.raises(SourceUnavailable) as error:
            power._json_request("GET",power.LOAD)
        assert error.value.diagnostic_code=="deferred" and error.value.http_status is None
    assert calls==[power.GEN]


def test_transport_enforces_cached_only_even_without_probe(monkeypatch):
    monkeypatch.setattr(power.requests,"request",lambda *a,**k:pytest.fail("Unexpected network call"))
    with cached_only():
        with pytest.raises(SourceUnavailable,match="rete disattivato"):
            power.get_token("id","secret")
        with pytest.raises(SourceUnavailable,match="rete disattivato"):
            power._json_request("GET",power.GEN)


def test_diagnostics_do_not_transfer_denial_to_other_service(monkeypatch):
    from gasops_app.source_health import session_health
    from datetime import timedelta
    day=power.latest_day(NOW)
    p={"rows":[{"gas_day":(day-timedelta(days=i)).isoformat(),"metric":"Thermal","gwh":12,
                 "expected_slots":24,"valid_slots":24} for i in range(14)],
       "acquired":NOW.isoformat(),"warning":"HTTP 403"}
    diagnostics={"Actual Generation":power.service_diagnostic("Actual Generation",NOW),
                 "Total Load":power.service_diagnostic("Total Load",NOW,
                    error=power.TernaHTTPError(403,"Total Load"),outcome="failed")}
    state={"terna_power_v1":{"power":p},power.POWER_DIAGNOSTICS:diagnostics}
    rows={r["source"]:r for r in session_health(state,NOW)}
    gen=rows["Terna · generazione termica"]
    load=rows["Terna · fabbisogno"]
    assert gen["valid"]==gen["expected"]==14
    assert gen["latest"]==day.isoformat()
    assert gen["attempt_http_status"]==200 and gen["attempt_outcome"]=="acquired"
    assert load["valid"]==0 and load["attempt_http_status"]==403
    assert load["attempt_outcome"]=="failed"


def test_different_http_failures_are_not_collapsed_to_one_code(monkeypatch):
    monkeypatch.setattr(power,"get_token",lambda *_:"fixture")
    def request(method,url,**kwargs):
        raise power.TernaHTTPError(403 if url==power.GEN else 404,power._SERVICES[url])
    monkeypatch.setattr(power,"_json_request",request)
    with pytest.raises(power.TernaBatchError) as error:
        power.load_power("id","secret",power.latest_day(NOW),power.latest_day(NOW),now=NOW)
    assert error.value.http_status is None
    assert {r["http_status"] for r in error.value.diagnostics.values()}=={403,404}


def test_msd1_denial_keeps_http_status(monkeypatch):
    from gasops_app import terna_forward
    day=NOW.date()
    monkeypatch.setattr(terna_forward,"get_token",lambda *_:"fixture")
    def request(method,url,**kwargs):
        raise power.TernaHTTPError(403,power._SERVICES[url])
    monkeypatch.setattr(terna_forward,"_json_request",request)
    with pytest.raises(power.TernaBatchError) as error:
        terna_forward.acquire("id","secret",day,day,NOW)
    assert error.value.http_status==403
    assert set(error.value.diagnostics)=={"Load Forecast","Wind Production Forecast"}



def _assistant_power(first,last,now,metric="Thermal"):
    from datetime import timedelta
    return {"first":first,"last":last,"acquired":now.isoformat(),"warning":None,
            "rows":[{"gas_day":(first+timedelta(days=i)).isoformat(),"metric":metric,
                     "gwh":12,"expected_slots":24,"valid_slots":24}
                    for i in range((last-first).days+1)]}


def test_assistant_current_window_populates_monitor_without_extra_calls(monkeypatch):
    from datetime import timedelta
    from gasops_app import briefing_market_sources as market
    from gasops_app.source_health import session_health
    calls=[]
    def load(*args,now):
        first,last=args[-2:]
        calls.append((first,last))
        p=_assistant_power(first,last,now)
        p["service_diagnostics"]={"Actual Generation":power.service_diagnostic("Actual Generation",now)}
        return p
    monkeypatch.setattr(market,"load_power",load)
    state={}
    opts={"terna":("id","secret"),"only":{"Terna · elettricità"},"clock":lambda:NOW}
    market.collect_market_sources(None,None,NOW,state,**opts)
    end=power.latest_day(NOW)
    assert calls==[(end-timedelta(days=13),end)]
    rows=session_health(state,NOW)
    gen=next(r for r in rows if r["source"]=="Terna · generazione termica")
    assert gen["valid"]==14 and gen["attempt_http_status"]==200
    market.collect_market_sources(None,None,NOW,state,**opts)
    assert len(calls)==1


def test_assistant_failure_is_scoped_in_monitor(monkeypatch):
    from gasops_app import briefing_market_sources as market
    from gasops_app.source_health import session_health
    diag=power.service_diagnostic("OAuth",NOW,error=power.TernaHTTPError(403,power._SERVICES[power.TOKEN]),outcome="failed",stage="oauth")
    def load(*args,**kw):
        raise power.TernaBatchError(["OAuth rifiutato"],{"OAuth":diag})
    monkeypatch.setattr(market,"load_power",load)
    state={}
    market.collect_market_sources(None,None,NOW,state,terna=("id","secret"),only={"Terna · elettricità"},clock=lambda:NOW)
    rows=session_health(state,NOW)
    assert all(r["attempt_http_status"]==403 and r["terna_service_diagnostic"]["stage"]=="oauth"
               for r in rows if r["source"].startswith("Terna ·"))


def test_historical_assistant_lookup_does_not_replace_current_snapshot(monkeypatch):
    from datetime import timedelta
    from gasops_app import briefing_market_sources as market
    from gasops_app.source_health import session_health
    end=power.latest_day(NOW)
    current=_assistant_power(end-timedelta(days=13),end,NOW)
    state={market.CACHE:{"power":current}}
    monkeypatch.setattr(market,"load_power",lambda *a,now:_assistant_power(a[-2],a[-1],now))
    historical=end-timedelta(days=30)
    market.collect_market_sources(None,None,NOW,state,terna=("id","secret"),only={"Terna · elettricità"},
                                  clock=lambda:NOW,day=historical)
    assert state[market.CACHE]["power"] is current
    assert state[market.CACHE]["power_day"]["last"]==historical
    assert next(r for r in session_health(state,NOW) if r["source"]=="Terna · generazione termica")["valid"]==14



def test_http_200_with_invalid_schema_retains_transport_success(monkeypatch):
    day=power.latest_day(NOW)
    monkeypatch.setattr(power,"get_token",lambda *_:"fixture-token")
    monkeypatch.setattr(power,"_json_request",lambda *a,**kw:{})
    with pytest.raises(power.TernaBatchError) as err:
        power.load_power("id","secret",day,day,now=NOW)
    assert all(r["http_status"]==200 and r["outcome"]=="failed"
               for r in err.value.diagnostics.values())


def test_short_manual_view_does_not_replace_full_current_assistant_window(monkeypatch):
    from datetime import timedelta
    from gasops_app import briefing_market_sources as market
    end=power.latest_day(NOW)
    current=_assistant_power(end-timedelta(days=13),end,NOW)
    short=_assistant_power(end,end,NOW)
    state={market.CACHE:{"power":current},"terna_power_v1":{"power":short}}
    monkeypatch.setattr(market,"load_power",lambda *a,**kw:pytest.fail("Unexpected data call"))
    market.collect_market_sources(None,None,NOW,state,terna=("id","secret"),only={"Terna · elettricità"},clock=lambda:NOW)
    assert state[market.CACHE]["power"] is current
