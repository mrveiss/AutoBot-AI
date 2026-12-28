# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24187: a provider key stored after a process started reaches that process without a restart."""

import asyncio
from unittest.mock import MagicMock

import pytest

from services import provider_key_generation as generation
from services import provider_key_process_init as process_init
from services import provider_key_vault as vault
from voice_processing.providers import SpeechProviderRegistry
from voice_processing.providers.cloud.deepgram_provider import DeepgramProvider
from voice_processing.providers.registry_init import _register_cloud

_REHYDRATE = generation.rehydrate_if_changed  # the real one: testkit.speech_choice stubs it for every test


@pytest.fixture
def shared(monkeypatch):
    """A Redis counter two processes share, and a count of this one's vault reads."""
    monkeypatch.setattr(generation, "rehydrate_if_changed", _REHYDRATE)
    counter = {"value": None}
    client = MagicMock()
    client.get.side_effect = lambda key: counter["value"]
    client.incr.side_effect = lambda key: counter.update(value=(counter["value"] or 0) + 1)
    monkeypatch.setattr(generation, "get_redis_client", lambda **kwargs: client)
    monkeypatch.setattr(generation, "_generation_read", None)
    reads = MagicMock()
    monkeypatch.setattr(process_init, "_run_bounded", reads)
    monkeypatch.setattr(process_init, "_schedule_retry", MagicMock())
    monkeypatch.setattr(vault, "_vault_state", vault.VAULT_NOT_HYDRATED)
    monkeypatch.setattr(generation, "_retry_after", 0.0)
    return reads


@pytest.mark.asyncio
async def test_a_change_announced_elsewhere_is_read_once(shared):
    await generation.announce_change()

    for _ in range(2):
        await asyncio.to_thread(generation.rehydrate_if_changed)

    shared.assert_called_once()


def test_nothing_is_read_while_nothing_changed(shared):
    generation.rehydrate_if_changed()

    shared.assert_not_called()


def test_a_cloud_provider_asks_before_it_resolves_its_key(monkeypatch):
    asked = MagicMock()
    monkeypatch.setattr(generation, "rehydrate_if_changed", asked)
    monkeypatch.setattr("services.provider_key_vault.resolve_provider_key", lambda name, default: "stored-later")

    assert DeepgramProvider().is_configured
    asked.assert_called_once()


def test_a_cloud_provider_is_registered_before_its_key_exists(monkeypatch):
    monkeypatch.setattr("services.provider_key_vault.resolve_provider_key", lambda name, default: "")
    registry = SpeechProviderRegistry()
    registry.declare_opt_in = MagicMock()

    _register_cloud(registry)

    declared = [call.args[0].provider_name for call in registry.declare_opt_in.call_args_list]
    assert any("deepgram" in name.lower() for name in declared)


def test_a_failed_read_keeps_the_cache_and_is_tried_again(shared, monkeypatch):
    monkeypatch.setattr(vault, "_vault_state", vault.VAULT_REACHABLE)
    monkeypatch.setattr(vault, "_hydrated_keys", {"DEEPGRAM": "kept"})
    reads = MagicMock(side_effect=[False, True])
    monkeypatch.setattr(generation, "_read_again", reads)
    generation._count_change()

    generation.rehydrate_if_changed()
    generation.rehydrate_if_changed()  # within the wait: nothing is tried

    assert reads.call_count == 1
    assert vault._vault_state == vault.VAULT_REACHABLE and vault._hydrated_keys == {"DEEPGRAM": "kept"}

    monkeypatch.setattr(generation, "_retry_after", 0.0)  # the wait is over
    generation.rehydrate_if_changed()
    generation.rehydrate_if_changed()

    assert reads.call_count == 2
    shared.assert_not_called()


def test_a_read_that_raises_leaves_the_vault_state_alone(monkeypatch):
    monkeypatch.setattr(vault, "_vault_state", vault.VAULT_REACHABLE)
    monkeypatch.setattr("user_management.config.get_deployment_config", MagicMock(side_effect=OSError("down")))

    assert not generation._read_again(vault)
    assert vault._vault_state == vault.VAULT_REACHABLE
