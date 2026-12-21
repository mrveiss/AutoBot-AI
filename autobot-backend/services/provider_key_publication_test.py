# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A late hydration publication never undoes an evict or refresh that happened after its read (#22641)."""

from __future__ import annotations

import pytest

from services import provider_key_vault as vault
from testkit.fake_async_session import FakeAsyncSession

_NAME = "VIRUSTOTAL_API_KEY"
_OLD = "old-value"  # pragma: allowlist secret
_NEW = "rotated-value"  # pragma: allowlist secret


def _hydrate_with(monkeypatch, during_read) -> None:
    """Wire a hydration whose read of _NAME calls *during_read* (the interleaved evict/refresh) after reading."""

    async def _found(_session, name):
        return "id-1" if name == _NAME else None

    async def _registered(_session, **_kw) -> None:
        return None

    async def _read(_session, _service, *, name, secret_id):  # noqa: ARG001 - external boundary stub
        value = _OLD  # the snapshot read, before the concurrent change commits
        during_read()
        return value

    monkeypatch.setattr(vault, "_find_system_secret_id", _found)
    monkeypatch.setattr(vault, "_register_credential_dependency", _registered)
    monkeypatch.setattr(vault, "_read_one_key", _read)
    monkeypatch.setattr(vault, "_decrypting_service", lambda _root: None)
    monkeypatch.setattr(vault, "_hydrated_keys", {})
    monkeypatch.setattr(vault, "_unreadable_keys", set())


@pytest.mark.asyncio
async def test_read_then_evict_then_publish_does_not_reinstate_the_key(monkeypatch) -> None:
    _hydrate_with(monkeypatch, lambda: vault.evict_hydrated_key(_NAME))
    await vault._hydrate_all(FakeAsyncSession(), None)
    assert _NAME not in vault._hydrated_keys and _NAME not in vault._unreadable_keys


@pytest.mark.asyncio
async def test_read_then_refresh_then_publish_keeps_the_rotated_value(monkeypatch) -> None:
    _hydrate_with(monkeypatch, lambda: vault.refresh_hydrated_key(_NAME, _NEW))
    await vault._hydrate_all(FakeAsyncSession(), None)
    assert vault._hydrated_keys[_NAME] == _NEW


@pytest.mark.asyncio
async def test_an_untouched_name_is_still_published(monkeypatch) -> None:
    _hydrate_with(monkeypatch, lambda: None)
    assert await vault._hydrate_all(FakeAsyncSession(), None) == [_NAME]
    assert vault._hydrated_keys[_NAME] == _OLD
