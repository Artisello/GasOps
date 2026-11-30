from datetime import datetime, timezone
import json

import pytest

from gasops_app import terna_diagnostics as diag, terna_power as power, terna_forward as forward
from gasops_app.public_data import cached_only

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize("failure", [None, 403, 429, 401])
def test_one_token_and_independent_service_outcomes(monkeypatch, failure):
    calls = []
    def token(*args):
        calls.append("OAuth")
        return "fixture-token"
    def request(method, url, **kwargs):
        calls.append(url)
        assert kwargs["headers"]["Authorization"] == "Bearer fixture-token"
        if url == power.GEN and failure:
            raise power.TernaHTTPError(failure, "Actual Generation")
        return {}
    def actual(payload, kind, day, last):
        return [{"metric": metric, "gas_day": str(day), "gwh": 12,
                 "valid_slots": slots, "expected_slots": slots}
                for metric, slots in ([(m, 24) for m in power.SOURCES]
                                      if kind == "generation" else [("load", 96)])]
    def forecast(payload, kind, day, last, now, *, evidence=None):
        return [{"day": str(day), "metric": kind, "gwh": 10, "minutes": 15, "slots": 96}]
    monkeypatch.setattr(power, "get_token", token)
    monkeypatch.setattr(power, "_json_request", request)
    monkeypatch.setattr(power, "parse_power", actual)
    monkeypatch.setattr(forward, "parse", forecast)
    report = diag.probe_all("fixture-id", "fixture-secret", now=NOW)
    assert calls.count("OAuth") == 1
    assert len(calls) == (2 if failure in (401, 429) else 5)
    assert set(report["services"]) == set(diag.SERVICES)
    assert report["coverage_passed"] is (failure is None)
    if failure:
        assert report["services"]["Actual Generation"]["status"] == f"HTTP {failure}"
    if failure in (401, 429):
        assert report["services"]["Total Load"]["status"] == "Non verificato"
    else:
        assert report["services"]["Total Load"]["coverage"]["valid"] == 1
    assert "fixture" not in json.dumps(report)
    assert '"gwh"' not in json.dumps(report)
    assert not report["operational_certification"]


def test_partial_generation_not_reported_complete(monkeypatch):
    monkeypatch.setattr(power, "get_token", lambda *a: "fixture")
    monkeypatch.setattr(power, "_json_request", lambda *a, **k: {})
    monkeypatch.setattr(power, "parse_power", lambda payload, kind, day, last: [
        {"metric": "Thermal", "gas_day": str(day), "gwh": 12,
         "valid_slots": 24, "expected_slots": 24}])
    result = diag.probe("id", "secret", "Actual Generation", now=NOW)
    assert result["status"] == "HTTP 200"
    assert result["coverage"] == {"day": str(power.latest_day(NOW)), "valid": 1, "expected": 5}
    assert "incompleta" in result["detail"]


def test_oauth_denial_never_queries_services(monkeypatch):
    def token(*args):
        raise power.TernaHTTPError(403, power._SERVICES[power.TOKEN])
    monkeypatch.setattr(power, "get_token", token)
    monkeypatch.setattr(power, "_json_request", lambda *a, **k: pytest.fail("unexpected request"))
    report = diag.probe_all("id", "secret", now=NOW)
    assert report["services"]["OAuth"]["status"] == "HTTP 403"
    assert all(report["services"][s]["status"] == "Non verificato" for s in diag.SERVICES[1:])
    assert not report["coverage_passed"]


def test_offline_or_missing_credentials_never_calls_oauth(monkeypatch):
    monkeypatch.setattr(power, "get_token", lambda *a: pytest.fail("unexpected OAuth"))
    assert not diag.probe_all("", "", now=NOW)["coverage_passed"]
    with cached_only():
        assert not diag.probe_all("id", "secret", now=NOW)["coverage_passed"]


@pytest.mark.parametrize("code",["invalid_json","response_too_large","schema_invalid_shape"])
def test_probe_retains_http_200_when_transport_rejects_body(monkeypatch,code):
    from gasops_app.public_data import SourceUnavailable
    monkeypatch.setattr(power,"get_token",lambda *a:"fixture")
    def invalid(*a,**kw):
        raise SourceUnavailable("Risposta non validabile",code=code,http_status=200)
    monkeypatch.setattr(power,"_json_request",invalid)
    result=diag.probe("id","secret","Load Forecast",now=NOW)
    assert result["status"]=="HTTP 200" and result["oauth"]=="OK"
    assert result["reason_code"]==code and "coverage" not in result


def test_invalid_oauth_body_does_not_authorize_services(monkeypatch):
    from gasops_app.public_data import SourceUnavailable
    def invalid(*a):
        raise SourceUnavailable("Token non valido",code="schema_invalid_shape",http_status=200)
    monkeypatch.setattr(power,"get_token",invalid)
    monkeypatch.setattr(power,"_json_request",lambda *a,**k:pytest.fail("unexpected data request"))
    report=diag.probe_all("id","secret",now=NOW)
    assert report["services"]["OAuth"]["status"]=="HTTP 200"
    assert report["services"]["OAuth"]["reason_code"]=="schema_invalid_shape"
    assert all(report["services"][s]["status"]=="Non verificato" for s in diag.SERVICES[1:])
    assert not report["coverage_passed"]
