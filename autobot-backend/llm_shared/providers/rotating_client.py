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


_PARKED_ATTR = "_parked_client"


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


def retire_client(owner: Any, client: Any) -> None:
    """Replace the client *owner* parked at the previous rotation with *client*, and close the former.

    A call that picked up the old client before a rotation may still be streaming on it, so a replaced
    client is parked for one more rotation instead of closed at once: that call finishes on the key it
    started with. Only a call that outlives a whole further rotation can still be cut off.
    """
    parked = getattr(owner, _PARKED_ATTR, None)
    setattr(owner, _PARKED_ATTR, client)
    _close_best_effort(parked)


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
