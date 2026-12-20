# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Vertex AI service-account JSON is resolved from the vault on use, never from config or env (#23464)."""

from __future__ import annotations

import json
import logging
from unittest.mock import patch

import pytest

import services.provider_key_vault as vault_mod
from llm_shared.providers import vertexai as vmod
from llm_shared.providers.vertexai import VertexAIProvider
from services.provider_key_names import VAULT_RESOLVED_CREDENTIAL_NAMES

_NAME = "VERTEX_AI_SERVICE_ACCOUNT_JSON"
_FROM_INFO = "google.oauth2.service_account.Credentials.from_service_account_info"


def _sa(project: str) -> str:
    return json.dumps({"type": "service_account", "project_id": project})


@pytest.fixture
def vault(monkeypatch):
    monkeypatch.setattr(vault_mod, "_vault_state", vault_mod.VAULT_REACHABLE, raising=False)

    def put(value: str) -> None:
        monkeypatch.setitem(vault_mod._hydrated_keys, _NAME, value)

    return put


def test_name_is_vault_resolved_and_has_a_consumer():
    from services.provider_key_names import _CREDENTIAL_CONSUMERS

    assert _NAME in VAULT_RESOLVED_CREDENTIAL_NAMES
    assert _CREDENTIAL_CONSUMERS[_NAME] == "llm_shared.providers.vertexai"


def test_env_key_names_offers_the_name_for_import(monkeypatch):
    from services.provider_key_migration_action import env_key_names

    monkeypatch.setenv(_NAME, "x")
    assert _NAME in env_key_names()


def test_rotation_builds_from_the_new_value(vault):
    provider = VertexAIProvider()
    first, second = object(), object()
    vault(_sa("first-project"))
    with patch(_FROM_INFO, return_value=first) as from_info:
        assert provider._resolve_credentials() is first
    assert from_info.call_args.args[0]["project_id"] == "first-project"
    vault(_sa("second-project"))
    with patch(_FROM_INFO, return_value=second) as from_info:
        assert provider._resolve_credentials() is second
    assert from_info.call_args.args[0]["project_id"] == "second-project"


def test_unchanged_value_is_not_rebuilt(vault):
    provider = VertexAIProvider()
    vault(_sa("p"))
    with patch(_FROM_INFO, return_value=object()) as from_info:
        provider._resolve_credentials()
        provider._resolve_credentials()
    assert from_info.call_count == 1


@pytest.mark.parametrize("bad", ["/some/key/file.json", "{not json", "[1]", json.dumps({"type": "authorized_user"})])
def test_path_or_invalid_value_is_not_configured_and_logs_the_name_only(vault, caplog, bad):
    vault(bad)
    with caplog.at_level(logging.DEBUG), patch(_FROM_INFO) as from_info:
        assert VertexAIProvider()._resolve_credentials() is None
    from_info.assert_not_called()
    assert bad not in caplog.text


def test_no_config_read_remains():
    import inspect

    assert "vertex_ai_service_account_json" not in inspect.getsource(vmod)
