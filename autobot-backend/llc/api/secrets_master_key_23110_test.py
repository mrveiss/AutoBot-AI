# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Without a secrets master key the secrets routes refuse with a stated reason, not a 500 (#23110)."""

import pytest
from fastapi import HTTPException

from llc.api import secrets as secrets_api
from llc.services.secret import MasterKeyNotConfigured, SecretService


@pytest.mark.parametrize("value", [None, ""])
def test_a_deployment_with_no_master_key_is_refused_with_a_503_and_a_reason(monkeypatch, value):
    monkeypatch.delenv("LLC_SECRET_MASTER_KEY", raising=False)
    if value is not None:
        monkeypatch.setenv("LLC_SECRET_MASTER_KEY", value)

    with pytest.raises(HTTPException) as refused:
        secrets_api._get_service()

    assert refused.value.status_code == 503
    assert refused.value.detail == secrets_api.MASTER_KEY_REFUSAL
    assert "LLC_SECRET_MASTER_KEY" not in refused.value.detail, "no variable name or value reaches the client"


def test_a_deployment_with_a_master_key_gets_the_service(monkeypatch):
    monkeypatch.setenv("LLC_SECRET_MASTER_KEY", "k" * 32)

    assert isinstance(secrets_api._get_service(), SecretService)


def test_the_service_raises_a_typed_error_that_is_still_a_runtime_error(monkeypatch):
    monkeypatch.delenv("LLC_SECRET_MASTER_KEY", raising=False)

    with pytest.raises(MasterKeyNotConfigured):
        SecretService().require_master_key()
    assert issubclass(MasterKeyNotConfigured, RuntimeError), "callers that caught RuntimeError still do"
