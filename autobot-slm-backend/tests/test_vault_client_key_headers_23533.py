# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The REAL vault client sends the internal key through the one reader, per call, and fails closed (#23533)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_internal_api_key_source_20750 import _load_vault_client  # noqa: E402  (the one loader, #20750)


@pytest.fixture
def vc(monkeypatch):
    module = _load_vault_client()
    monkeypatch.setattr(module, "sign_request", lambda *args: {"X-Service-Signature": "hmac"})
    monkeypatch.setattr(module, "_SERVICE_KEY", "")
    return module


def test_the_internal_key_rides_in_the_header_and_is_read_per_call(vc, monkeypatch):
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "k")
    assert vc._auth_headers("GET", "/p") == {"X-Internal-API-Key": "k"}
    assert vc.is_configured()
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "k2")
    assert vc._auth_headers("GET", "/p") == {"X-Internal-API-Key": "k2"}


def test_no_key_falls_back_to_hmac_and_sends_no_empty_header(vc, monkeypatch):
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "")
    monkeypatch.setattr(vc, "_SERVICE_KEY", "aa" * 32)
    headers = vc._auth_headers("GET", "/p")
    assert headers == {"X-Service-Signature": "hmac"} and vc.is_configured()


def test_neither_credential_fails_closed_and_never_signs_with_an_empty_key(vc, monkeypatch):
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "")
    assert not vc.is_configured()
    with pytest.raises(vc.VaultClientError):
        vc._auth_headers("GET", "/p")
    with pytest.raises(vc.VaultClientError):
        vc._check_configured()
