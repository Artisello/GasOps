import pytest
import streamlit as st

from gasops_app import access, terna_power


@pytest.mark.parametrize("profile,address,identity,allowed", [
    ("public_demo", "127.0.0.1", True, False),
    ("public_demo", "0.0.0.0", True, False),
    ("test", "127.0.0.1", True, False),
    ("unknown", "127.0.0.1", True, False),
    ("private_demo", None, True, False),
    ("private_demo", "0.0.0.0", True, False),
    ("private_demo", "::", True, False),
    ("private_demo", "127.0.0.1", False, True),
    ("private_demo", "::1", False, True),
    ("private_workbench", "0.0.0.0", False, False),
    ("private_workbench", "0.0.0.0", True, True),
])
def test_session_credential_gate(monkeypatch, profile, address, identity, allowed):
    monkeypatch.setenv("GASOPS_PROFILE", profile)
    monkeypatch.delenv("GASOPS_PRIVATE_NETWORK_CONFIRMED", raising=False)
    monkeypatch.setenv("GASOPS_APP_MODE", "workbench")
    monkeypatch.setattr(st, "get_option", lambda key: address)
    monkeypatch.setattr(access, "authorized_identity", lambda: identity)
    calls = []

    def read(secrets):
        calls.append(True)
        return ("fixture-id", "fixture-secret")

    monkeypatch.setattr(terna_power, "credentials", read)
    assert access.terna_session_allowed() is allowed
    assert terna_power.session_credentials({}) == (
        ("fixture-id", "fixture-secret") if allowed else ("", "")
    )
    assert calls == ([True] if allowed else [])


def test_cli_reader_and_ui_fallback_are_distinct(monkeypatch):
    monkeypatch.setenv("GASOPS_PROFILE", "public_demo")
    monkeypatch.setenv("GASOPS_TERNA_CLIENT_ID", "fixture-id")
    monkeypatch.setenv("GASOPS_TERNA_CLIENT_SECRET", "fixture-secret")
    assert terna_power.credentials() == ("fixture-id", "fixture-secret")
    assert terna_power.session_credentials() == ("", "")


def test_secrets_not_read_when_public(monkeypatch):
    monkeypatch.setenv("GASOPS_PROFILE", "public_demo")
    class ForbiddenSecrets:
        def get(self, *args):
            raise AssertionError("Public session must not read Terna secrets")
    assert terna_power.session_credentials(ForbiddenSecrets()) == ("", "")


@pytest.mark.parametrize("profile,confirmed,allowed", [
    ("private_demo", "1", True),
    ("private_demo", "0", False),
    ("private_demo", "true", False),
    ("private_demo", "", False),
    ("public_demo", "1", False),
    ("test", "1", False),
    ("unknown", "1", False),
    ("private_workbench", "1", False),
])
def test_shared_private_demo_no_individual_login(monkeypatch, profile, confirmed, allowed):
    monkeypatch.setenv("GASOPS_PROFILE", profile)
    monkeypatch.setenv("GASOPS_PRIVATE_NETWORK_CONFIRMED", confirmed)
    monkeypatch.setattr(st, "get_option", lambda key: "0.0.0.0")
    monkeypatch.setattr(access, "authorized_identity", lambda: False)
    monkeypatch.setenv("GASOPS_TERNA_CLIENT_ID", "fixture-id")
    monkeypatch.setenv("GASOPS_TERNA_CLIENT_SECRET", "fixture-secret")
    assert access.terna_session_allowed() is allowed
    assert terna_power.session_credentials() == (
        ("fixture-id", "fixture-secret") if allowed else ("", "")
    )


def test_shared_demo_does_not_invoke_oidc_or_login(monkeypatch):
    monkeypatch.setenv("GASOPS_PROFILE", "private_demo")
    monkeypatch.setenv("GASOPS_PRIVATE_NETWORK_CONFIRMED", "1")
    def forbidden(*args, **kwargs):
        raise AssertionError("Shared private demo does not require user login")
    monkeypatch.setattr(access, "authorized_identity", forbidden)
    monkeypatch.setattr(st, "login", forbidden)
    assert access.terna_session_allowed()
    access.guard_application()
