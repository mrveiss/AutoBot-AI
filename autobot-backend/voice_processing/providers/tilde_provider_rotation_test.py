# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TildeProvider resolves its key per call, without shared state and off the event loop (#22628)."""

from __future__ import annotations

import threading
from unittest.mock import patch

import pytest

from voice_processing.providers import ProviderUnavailable
from voice_processing.providers.lv.tilde_provider import TildeProvider


def _provider() -> TildeProvider:
    return TildeProvider(api_key="", api_url="https://asr.invalid/v1")


def test_a_vault_rotation_is_used_by_the_next_read(monkeypatch) -> None:
    import services.provider_key_vault as vault_mod

    provider = _provider()
    monkeypatch.setitem(vault_mod._hydrated_keys, "TILDE_API_KEY", "old-key")
    assert provider.api_key == "old-key"  # pragma: allowlist secret
    monkeypatch.setitem(vault_mod._hydrated_keys, "TILDE_API_KEY", "rotated-key")
    assert provider.api_key == "rotated-key"  # pragma: allowlist secret


def test_a_refusal_is_returned_with_the_call_not_stored_on_the_provider() -> None:
    from services.provider_key_vault import VaultKeyUnavailableError

    provider = _provider()
    with patch(
        "services.provider_key_vault.resolve_provider_key", side_effect=VaultKeyUnavailableError("TILDE_API_KEY")
    ):
        key, refusal = provider._resolve_key()
    assert key is None and refusal
    with patch("services.provider_key_vault.resolve_provider_key", return_value="k"):
        assert provider._resolve_key() == ("k", "")  # a later success leaves nothing of the refusal behind
    assert not hasattr(provider, "_refusal")


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "a.wav"
    path.write_bytes(b"RIFF")
    return str(path)


@pytest.mark.asyncio
async def test_transcribe_resolves_the_key_off_the_event_loop(audio) -> None:
    loop_thread = threading.get_ident()
    seen: list[int] = []

    def resolve(name: str, fallback: str = "") -> str:
        seen.append(threading.get_ident())
        return ""

    provider = _provider()  # built first: __init__ reads api_key synchronously, which is not the call under test
    with patch("services.provider_key_vault.resolve_provider_key", resolve), pytest.raises(ProviderUnavailable):
        await provider.transcribe(audio, "lv")
    assert seen and loop_thread not in seen


@pytest.mark.asyncio
async def test_the_chain_checks_availability_off_the_event_loop(audio) -> None:
    """``is_available`` reaches the vault read; the chain must not run it on the loop, and the key stays dynamic."""
    from voice_processing.providers import SpeechProviderRegistry

    loop_thread = threading.get_ident()
    seen: list[int] = []

    def resolve(name: str, fallback: str = "") -> str:
        seen.append(threading.get_ident())
        return "rotated-key"  # pragma: allowlist secret

    provider = _provider()  # built first: __init__ reads api_key synchronously, which is not the call under test
    with patch("services.provider_key_vault.resolve_provider_key", resolve):
        status, _segments = await SpeechProviderRegistry._attempt(provider, "/missing.wav", "lv", [])
    assert seen and loop_thread not in seen
    assert status != "unavailable"  # the key resolved, so the chain went on to transcribe


def test_the_environment_never_serves_the_tilde_key(monkeypatch) -> None:
    """Env is only a migration source via the env-keys import (#23409): the provider never reads it."""
    import services.provider_key_vault as vault_mod

    monkeypatch.setattr(vault_mod, "_vault_state", vault_mod.VAULT_REACHABLE)
    monkeypatch.setenv("TILDE_API_KEY", "from-env")
    assert _provider().api_key is None
