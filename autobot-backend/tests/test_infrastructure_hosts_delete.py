# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the infrastructure host DELETE route (#12723).

Issue #1310 made infra hosts user Secrets entries (host id == secret id).
The FE (useSecretsInfraApi.deleteInfraHost) DELETEs
``/api/infrastructure/hosts/{id}``; this restores the missing backend half.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

import api.infrastructure as infra
import api.secrets as secrets_mod
from api.user_ssh_hosts import HostViewer
from testkit.fresh_secrets_manager import fresh_secrets_manager  # noqa: F401 -- autouse

_VIEWER = HostViewer({"user_id": "u-1", "role": "admin"})


@pytest.fixture(autouse=True)
def _hosts(monkeypatch):
    """A store with a single known host, and no audit store behind the route."""
    entry = {"id": "h9", "name": "box", "type": "infrastructure_host"}
    monkeypatch.setattr(secrets_mod.get_secrets_manager(), "list_secrets", lambda *a, **k: [entry])
    monkeypatch.setattr("api.secrets_delete_outcome.audit_secret_op", AsyncMock())
    monkeypatch.setattr(infra, "audit_record", MagicMock())


async def _delete(host_id: str):
    return await infra.delete_infrastructure_host(
        host_id=host_id, http_request=MagicMock(), admin_check=True, viewer=_VIEWER
    )


async def test_delete_infrastructure_host_removes_matching_secret(monkeypatch):
    calls = []
    monkeypatch.setattr(
        secrets_mod.get_secrets_manager(),
        "delete_secret",
        lambda sid, *a, **k: calls.append(sid) or True,
    )

    result = await _delete("h9")

    assert result == {"status": "success", "id": "h9"}
    assert calls == ["h9"]


async def test_delete_unknown_host_returns_404():
    with pytest.raises(HTTPException) as exc:
        await _delete("missing")

    assert exc.value.status_code == 404


async def test_delete_404_when_secret_delete_reports_missing(monkeypatch):
    monkeypatch.setattr(secrets_mod.get_secrets_manager(), "delete_secret", lambda sid, *a, **k: False)

    with pytest.raises(HTTPException) as exc:
        await _delete("h9")

    assert exc.value.status_code == 404
