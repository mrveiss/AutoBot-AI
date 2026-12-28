# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Vertex AI service-account JSON is resolved from the vault on use, never from config or env (#23464)."""

from __future__ import annotations

import importlib
import json
import logging
import threading
import types
from unittest.mock import MagicMock, patch

import pytest

import services.provider_key_vault as vault_mod
from autobot_shared.logging_once import reset_log_once
from llm_shared.providers.vertexai import VertexAIProvider
from services.provider_key_names import VAULT_RESOLVED_CREDENTIAL_NAMES

# The module itself: under the test conftest, `from llm_shared.providers import vertexai` can yield the stubbed SDK.
vmod = importlib.import_module("llm_shared.providers.vertexai")

_NAME = "VERTEX_AI_SERVICE_ACCOUNT_JSON"
_THREADS = 8
_BARRIER_TIMEOUT_S = 10
_FROM_INFO = "google.oauth2.service_account.Credentials.from_service_account_info"


def _sa(project: str) -> str:
    return json.dumps({"type": "service_account", "project_id": project})


@pytest.fixture(autouse=True)
def _fresh_log_once():
    reset_log_once(vmod.logger)
    yield
    reset_log_once(vmod.logger)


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


def _sync(provider):
    with provider._lock:
        provider._sync_credentials()
    return provider._credentials


def test_rotation_builds_from_the_new_value(vault):
    provider = VertexAIProvider()
    first, second = object(), object()
    vault(_sa("first-project"))
    with patch(_FROM_INFO, return_value=first) as from_info:
        assert _sync(provider) is first
    assert from_info.call_args.args[0]["project_id"] == "first-project"
    vault(_sa("second-project"))
    with patch(_FROM_INFO, return_value=second) as from_info:
        assert _sync(provider) is second
    assert from_info.call_args.args[0]["project_id"] == "second-project"


def test_unchanged_value_is_not_rebuilt(vault):
    provider = VertexAIProvider()
    vault(_sa("p"))
    with patch(_FROM_INFO, return_value=object()) as from_info:
        _sync(provider)
        _sync(provider)
    assert from_info.call_count == 1


@pytest.mark.parametrize("bad", ["/some/key/file.json", "{not json", "[1]", json.dumps({"type": "authorized_user"})])
def test_path_or_invalid_value_is_not_configured_and_logs_the_name_only(vault, caplog, bad):
    vault(bad)
    with caplog.at_level(logging.DEBUG), patch(_FROM_INFO) as from_info:
        assert _sync(VertexAIProvider()) is None
    from_info.assert_not_called()
    assert _NAME in caplog.text
    assert bad not in caplog.text


def test_rejected_rotation_is_not_configured_never_the_old_key(vault, caplog):
    provider = VertexAIProvider()
    vault(_sa("good"))
    with patch(_FROM_INFO, return_value=object()):
        assert _sync(provider) is not None
    vault(_sa("bad"))
    with caplog.at_level(logging.DEBUG), patch(_FROM_INFO, side_effect=ValueError("marker-in-library-text")):
        assert _sync(provider) is None
    assert _NAME in caplog.text and "marker-in-library-text" not in caplog.text


def test_ensure_vertexai_reinitializes_with_the_rotated_credentials(vault):
    provider = VertexAIProvider()
    first, second = object(), object()
    fake_sdk = types.SimpleNamespace(init=MagicMock())
    vault(_sa("one"))
    with patch.dict("sys.modules", {"vertexai": fake_sdk}):
        with patch(_FROM_INFO, return_value=first):
            provider._ensure_vertexai()
            provider._ensure_vertexai()  # unchanged: no second init
        assert fake_sdk.init.call_count == 1
        vault(_sa("two"))
        with patch(_FROM_INFO, return_value=second):
            provider._ensure_vertexai()
    assert fake_sdk.init.call_count == 2
    assert fake_sdk.init.call_args_list[0].kwargs["credentials"] is first
    assert fake_sdk.init.call_args_list[1].kwargs["credentials"] is second


def test_concurrent_first_use_builds_and_inits_once(vault):
    provider = VertexAIProvider()
    creds = object()
    fake_sdk = types.SimpleNamespace(init=MagicMock())
    vault(_sa("one"))
    with patch.dict("sys.modules", {"vertexai": fake_sdk}), patch(_FROM_INFO, return_value=creds) as from_info:
        barrier = threading.Barrier(_THREADS, timeout=_BARRIER_TIMEOUT_S)

        def _call() -> None:
            barrier.wait()  # every thread enters together: real contention on the lock
            provider._ensure_vertexai()

        threads = [threading.Thread(target=_call) for _ in range(_THREADS)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert from_info.call_count == 1
    assert fake_sdk.init.call_count == 1
    assert fake_sdk.init.call_args.kwargs["credentials"] is creds


def test_claude_client_gets_the_vaulted_credentials_and_is_rebuilt_on_rotation(vault):
    provider = VertexAIProvider({"project": "proj"})
    first, second = object(), object()
    vault(_sa("one"))
    with patch("anthropic.AsyncAnthropicVertex") as client_cls:
        with patch(_FROM_INFO, return_value=first):
            provider._ensure_anthropic_vertex_client()
            provider._ensure_anthropic_vertex_client()
        assert client_cls.call_count == 1 and client_cls.call_args.kwargs["credentials"] is first
        vault(_sa("two"))
        with patch(_FROM_INFO, return_value=second):
            provider._ensure_anthropic_vertex_client()
    assert client_cls.call_count == 2 and client_cls.call_args.kwargs["credentials"] is second


def test_no_config_read_remains():
    import inspect

    assert "vertex_ai_service_account_json" not in inspect.getsource(vmod)


class _StatefulInit:
    """Like the SDK initializer: credentials passed to ``init`` stay in force until replaced."""

    def __init__(self):
        self.credentials = None

    def init(self, **kwargs):
        if "credentials" in kwargs:
            self.credentials = kwargs["credentials"]


def test_a_key_rotated_to_invalid_stops_working_and_is_not_configured(vault):
    provider = VertexAIProvider()
    good = object()
    sdk = _StatefulInit()
    fake_sdk = types.SimpleNamespace(init=sdk.init)
    vault(_sa("good"))
    with patch.dict("sys.modules", {"vertexai": fake_sdk}):
        with patch(_FROM_INFO, return_value=good):
            provider._ensure_vertexai()
        assert sdk.credentials is good
        vault("/some/key/file.json")
        with pytest.raises(ValueError, match="not configured"):
            provider._ensure_vertexai()
    assert sdk.credentials is good  # init was not called again: nothing is served from the provider
    fake_anthropic = types.SimpleNamespace(AsyncAnthropicVertex=MagicMock())
    with patch.dict("sys.modules", {"anthropic": fake_anthropic}):
        with pytest.raises(ValueError, match="not configured"):
            provider._ensure_anthropic_vertex_client()
    fake_anthropic.AsyncAnthropicVertex.assert_not_called()


def test_a_key_removed_is_replaced_by_fresh_adc_not_left_in_the_sdk(vault):
    provider = VertexAIProvider()
    good, adc = object(), object()
    sdk = _StatefulInit()
    fake_sdk = types.SimpleNamespace(init=sdk.init)
    vault(_sa("good"))
    with patch.dict("sys.modules", {"vertexai": fake_sdk}):
        with patch(_FROM_INFO, return_value=good):
            provider._ensure_vertexai()
        vault("")
        fake_auth = types.SimpleNamespace(default=MagicMock(return_value=(adc, "p")))
        with patch.dict("sys.modules", {"google.auth": fake_auth}), patch("google.auth", fake_auth, create=True):
            provider._ensure_vertexai()
    assert sdk.credentials is adc


def test_the_endpoint_identity_follows_the_location_and_project():
    """#23834: Vertex has no base URL, so the response cache tells endpoints apart by these two."""
    identities = {
        VertexAIProvider(settings={"project": project, "location": location}).endpoint_identity()
        for project, location in (("p1", "us-central1"), ("p2", "us-central1"), ("p1", "europe-west4"))
    }

    assert len(identities) == 3
