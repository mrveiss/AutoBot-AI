# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The LangSmith key is resolved from the vault on use, never from the environment (#23412)."""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import MagicMock, patch

import pytest

import llm_shared.observability.tracing_config as tracing_config
import services.provider_key_vault as vault_mod
from autobot_shared.logging_once import reset_log_once
from llm_shared.observability.langsmith_observer import LangSmithObserver
from llm_shared.observability.tracing_config import LangSmithTracingConfig
from services.provider_key_names import _CREDENTIAL_CONSUMERS, VAULT_RESOLVED_CREDENTIAL_NAMES

_NAME = "LANGSMITH_API_KEY"


@pytest.fixture
def vault(monkeypatch):
    monkeypatch.setattr(vault_mod, "_vault_state", vault_mod.VAULT_REACHABLE, raising=False)

    def put(value: str) -> None:
        monkeypatch.setitem(vault_mod._hydrated_keys, _NAME, value)

    return put


def test_name_is_vault_resolved_with_its_consumer():
    assert _NAME in VAULT_RESOLVED_CREDENTIAL_NAMES
    assert _CREDENTIAL_CONSUMERS[_NAME] == "llm_shared.observability.tracing_config"


def test_env_key_names_offers_the_name_for_import(monkeypatch):
    from services.provider_key_migration_action import env_key_names

    monkeypatch.setenv(_NAME, "x")
    assert _NAME in env_key_names()


def test_the_environment_is_never_the_key(vault, monkeypatch):
    vault("")
    monkeypatch.setenv(_NAME, "env-only-value")
    cfg = LangSmithTracingConfig()
    assert cfg.api_key == "" and not cfg.enabled


def test_rotation_rebuilds_the_client_from_the_new_key(vault):
    first, second = MagicMock(), MagicMock()
    client_cls = MagicMock(side_effect=[first, second])
    vault("key-one")
    with patch.dict("sys.modules", {"langsmith": MagicMock(Client=client_cls)}):
        observer = LangSmithObserver(LangSmithTracingConfig())
        assert observer._client is first
        asyncio.run(observer.on_request(MagicMock(messages=[], metadata={}, request_id="r1"), {}))
        vault("key-two")
        asyncio.run(observer.on_request(MagicMock(messages=[], metadata={}, request_id="r2"), {}))
    assert observer._client is second
    assert [c.kwargs["api_key"] for c in client_cls.call_args_list] == ["key-one", "key-two"]
    first.create_run.assert_called_once()
    second.create_run.assert_called_once()


def test_a_removed_key_stops_tracing_instead_of_keeping_the_old_client(vault):
    client_cls = MagicMock(side_effect=[MagicMock(), MagicMock()])
    vault("key-one")
    with patch.dict("sys.modules", {"langsmith": MagicMock(Client=client_cls)}):
        observer = LangSmithObserver(LangSmithTracingConfig())
        vault("")
        asyncio.run(observer.on_request(MagicMock(messages=[], metadata={}, request_id="r1"), {}))
    assert observer._client is None and client_cls.call_count == 1


def test_a_failed_rebuild_never_keeps_the_old_keys_client(vault):
    first, third = MagicMock(), MagicMock()
    client_cls = MagicMock(side_effect=[first, ValueError("boom"), third])
    vault("key-one")
    with patch.dict("sys.modules", {"langsmith": MagicMock(Client=client_cls)}):
        observer = LangSmithObserver(LangSmithTracingConfig())
        vault("key-two")
        with pytest.raises(ValueError):
            observer._refresh_client()
        assert observer._client is None
        assert observer._refresh_client() and observer._client is third


def test_an_unavailable_vault_is_logged_once_not_on_every_request(caplog):
    """``api_key`` is read per request, so a vault outage must not log an error per call (#23412)."""
    reset_log_once(tracing_config.logger)
    config = LangSmithTracingConfig()
    unavailable = patch(
        "llm_shared.observability.tracing_config.resolve_provider_key",
        side_effect=vault_mod.VaultKeyUnavailableError(_NAME),
    )
    with unavailable, caplog.at_level(logging.ERROR):
        assert (config.api_key, config.api_key, config.enabled) == ("", "", False)
    assert sum(_NAME in r.getMessage() for r in caplog.records) == 1


def test_registration_at_import_never_reads_an_unread_vault(monkeypatch):
    """A read here starts threads and a database engine inside ``import llm_shared``."""
    monkeypatch.setattr(vault_mod, "_vault_state", vault_mod.VAULT_NOT_HYDRATED, raising=False)
    with patch.object(tracing_config, "resolve_provider_key") as resolve:
        config = LangSmithTracingConfig()
        assert config.registrable
        with patch.dict("sys.modules", {"langsmith": MagicMock()}):
            observer = LangSmithObserver(config)
    resolve.assert_not_called()
    assert observer._client is None
