from datetime import datetime, timedelta, timezone

import pytest

from gasops_app import terna_forward, terna_recovery
from gasops_app.terna_power import TernaHTTPError

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize("status", [403, 429])
def test_forward_partial_success_preserves_service_failure_and_cooldown(monkeypatch, status):
    monkeypatch.setattr(terna_forward, "get_token", lambda *args: "fixture")

    def request(method, url, **kwargs):
        if url == terna_forward.WIND:
            raise TernaHTTPError(status, "Wind Production Forecast")
        return {"fixture": True}

    def parse(payload, kind, first, last, acquired, *, evidence=None, civil_preview=None):
        assert kind == "load"
        return [{"day": str(first), "metric": "load", "gwh": 12.0,
                 "slots": 96, "minutes": 15}]

    monkeypatch.setattr(terna_forward, "_json_request", request)
    monkeypatch.setattr(terna_forward, "parse", parse)
    result = terna_recovery.acquire("fixture", "fixture", ("forward",), clock=lambda: NOW)
    attempt = result["attempts"]["forward"]
    assert attempt["outcome"] == "partial"
    assert attempt["http_status"] == status
    assert attempt["reason_code"] == ("rate_limit" if status == 429 else "access_denied")
    assert attempt["service_diagnostics"]["Wind Production Forecast"]["http_status"] == status
    assert attempt["service_diagnostics"]["Load Forecast"]["outcome"] == "partial"
    assert result["items"]["forward"]["rows"][0]["metric"] == "load"
    state = {terna_recovery.ATTEMPTS: result["attempts"]}
    assert "forward" not in terna_recovery.plan(state, NOW + timedelta(hours=2), force=True)
    assert "forward" in terna_recovery.plan(state, NOW + timedelta(hours=6))


def test_forward_diagnostics_argument_is_optional(monkeypatch):
    monkeypatch.setattr(terna_forward, "get_token", lambda *args: "fixture")
    monkeypatch.setattr(terna_forward, "_json_request", lambda *a, **k: {})
    def parse(payload, kind, first, last, acquired, *, evidence=None):
        return [{"day": str(first), "metric": kind, "gwh": 12.0,
                 "slots": 96, "minutes": 15}]
    monkeypatch.setattr(terna_forward, "parse", parse)
    day = NOW.date()
    batch, notes = terna_forward.acquire("fixture", "fixture", day, day, NOW, lambda: NOW)
    assert len(batch["rows"]) == 2
    assert notes == []
