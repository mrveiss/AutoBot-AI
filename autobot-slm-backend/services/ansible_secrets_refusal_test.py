# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A vault refusal on one deploy secret fails the deploy, naming the key, and never returns a partial dict (#22630)."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import types
from pathlib import Path

import pytest

import services

_SOURCE = Path(__file__).resolve().parent / "ansible_secrets.py"
_VALUE = "value-that-must-not-appear"  # nosec B105  # test fixture


class _VaultError(Exception):
    """Stands in for ``services.slm_vault.SlmVaultError``."""


def _load(monkeypatch, retrieve):
    @contextlib.asynccontextmanager
    async def _session():
        yield object()

    fakes = {
        "database": types.SimpleNamespace(db_service=types.SimpleNamespace(session=_session)),
        "slm_vault": types.SimpleNamespace(SlmVaultError=_VaultError),
        "system_secrets_vault": types.SimpleNamespace(retrieve_secret=retrieve),
    }
    for name, fake in fakes.items():  # ``from services import <name>`` binds the package attribute, no import
        monkeypatch.setattr(services, name, fake, raising=False)
    spec = importlib.util.spec_from_file_location("_ansible_secrets_22630", _SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_refusal_on_the_first_key_aborts_with_the_key_named_and_no_partial_dict(monkeypatch):
    asked: list[str] = []

    async def retrieve(_session, key):
        asked.append(key)
        raise _VaultError(f"cannot open {_VALUE}")

    module = _load(monkeypatch, retrieve)
    with pytest.raises(module.DeploySecretRefused) as caught:
        asyncio.run(module.fetch_deploy_secrets())
    assert caught.value.key == "hf_token"
    assert "'hf_token'" in str(caught.value)
    assert _VALUE not in str(caught.value)
    assert asked == ["hf_token"]  # the deploy stops there; nothing later is read or shipped


def test_a_refusal_on_a_later_key_discards_the_secrets_already_read(monkeypatch):
    async def retrieve(_session, key):
        if key == "prometheus_scrape_token":
            raise _VaultError("refused")
        return "ok"

    module = _load(monkeypatch, retrieve)
    with pytest.raises(module.DeploySecretRefused) as caught:
        asyncio.run(module.fetch_deploy_secrets())
    assert caught.value.key == "prometheus_scrape_token"


def test_any_other_failure_raises_naming_the_key_never_an_empty_dict(monkeypatch):
    async def retrieve(_session, _key):
        raise ConnectionError(f"database down {_VALUE}")

    module = _load(monkeypatch, retrieve)
    with pytest.raises(module.DeploySecretUnavailable) as caught:
        asyncio.run(module.fetch_deploy_secrets())
    assert not isinstance(caught.value, module.DeploySecretRefused)
    assert caught.value.key == "hf_token" and "'hf_token'" in str(caught.value)
    assert "ConnectionError" in str(caught.value) and _VALUE not in str(caught.value)


def test_a_session_that_cannot_open_raises_unavailable_with_the_exception_type(monkeypatch):
    module = _load(monkeypatch, None)

    @contextlib.asynccontextmanager
    async def broken():
        raise ConnectionError("no database")
        yield  # pragma: no cover

    monkeypatch.setattr(module.database.db_service, "session", broken)
    with pytest.raises(module.DeploySecretUnavailable) as caught:
        asyncio.run(module.fetch_deploy_secrets())
    assert caught.value.key is None
    assert "deploy secrets unavailable" in str(caught.value) and "ConnectionError" in str(caught.value)
