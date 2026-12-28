# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A provider client that is rebuilt when the vault key it was built with is rotated (#22628).

``_resolve_api_key`` reads the vault on every call, so a rotation in ``/secrets`` changes what it
returns. The SDK client holds the key it was built with, so this mixin remembers that key and
builds a new client the first time the resolved key differs.
"""

from __future__ import annotations

import inspect
from typing import Any

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


_LEASES_ATTR = "_client_leases"


class _Lease:
    """The calls (including streams) currently using one client, and whether it was replaced."""

    __slots__ = ("client", "active", "retired")

    def __init__(self, client: Any) -> None:
        self.client = client  # a strong ref keeps ``id(client)`` unique while the entry exists
        self.active = 0
        self.retired = False


def _leases(owner: Any) -> dict[int, _Lease]:
    """The owner's lease table. Touched only on the event loop, like the client it guards (no lock)."""
    leases = getattr(owner, _LEASES_ATTR, None)
    if leases is None:
        leases = {}
        setattr(owner, _LEASES_ATTR, leases)
    return leases


def _close_best_effort(client: Any) -> None:
    """Close an SDK client: scheduled, never awaited, never raising."""
    close = getattr(client, "aclose", None) or getattr(client, "close", None)
    if client is None or close is None:
        return
    try:
        result = close()
        if inspect.isawaitable(result):
            try:
                fire_and_forget(result, name="retire-client")
            except RuntimeError:  # no running loop: drop the coroutine without a "never awaited" warning
                result.close()
    except Exception:  # best-effort: the old client is already unreferenced
        logger.debug("closing a retired client failed", exc_info=True)


def acquire_client(owner: Any, client: Any) -> Any:
    """Mark *client* in use by one more call and return it. Pair with :func:`release_client` in a ``finally``."""
    lease = _leases(owner).setdefault(id(client), _Lease(client))
    lease.active += 1
    return client


def release_client(owner: Any, client: Any) -> None:
    """End one call's use of *client*; the last release of a retired client closes it. ``None`` is a no-op."""
    if client is None:
        return
    leases = _leases(owner)
    lease = leases.get(id(client))
    if lease is None:
        return
    lease.active -= 1
    if lease.active > 0:
        return
    del leases[id(client)]
    if lease.retired:
        _close_best_effort(client)


def retire_client(owner: Any, client: Any) -> None:
    """Close the client *owner* just replaced: now if no call uses it, else when the last call releases it.

    A call (or stream) that picked up the old client before a rotation finishes on the key it started
    with, however many rotations pass meanwhile.
    """
    if client is None:
        return
    lease = _leases(owner).get(id(client))
    if lease is not None and lease.active > 0:
        lease.retired = True
        return
    _close_best_effort(client)


async def models_endpoint_answers(provider: Any) -> bool:
    """Whether *provider*'s client can be built and its models endpoint responds."""
    client = None
    try:
        client = acquire_client(provider, provider._ensure_client())
        await client.models.list()
        return True
    except Exception:
        return False
    finally:
        release_client(provider, client)


class KeyRotatingClientMixin:
    """Put before ``OpenAICompatibleProvider`` in the bases; overrides only ``_ensure_client``."""

    _client_key: str | None = None

    def _ensure_client(self):
        """The async client for the key the vault holds right now."""
        key = self._resolve_api_key()
        if self._client is not None and (self._client_key is None or key == self._client_key):
            return self._client
        new_client = self._create_client()  # may raise (key withdrawn): the old client must stay usable
        old_client, self._client, self._client_key = self._client, new_client, key
        retire_client(self, old_client)
        return new_client
