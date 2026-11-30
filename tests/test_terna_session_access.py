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
