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

import asyncio
import inspect
from typing import Any

#: Strong refs so a scheduled close is not garbage-collected before it runs.
_closing: set = set()


def retire_client(client: Any) -> None:
    """Close a replaced SDK client best-effort: scheduled, never awaited, never raising."""
    close = getattr(client, "aclose", None) or getattr(client, "close", None)
    if client is None or close is None:
        return
    try:
        result = close()
        if inspect.isawaitable(result):
            task = asyncio.ensure_future(result)
            _closing.add(task)
            task.add_done_callback(lambda t: (_closing.discard(t), t.cancelled() or t.exception()))
    except Exception:  # nosec B110  # best-effort: the old client is already unreferenced
        return


class KeyRotatingClientMixin:
    """Put before ``OpenAICompatibleProvider`` in the bases; overrides only ``_ensure_client``."""

    _client_key: str | None = None

    def _ensure_client(self):
        """The async client for the key the vault holds right now."""
        key = self._resolve_api_key()
        if self._client is None or (self._client_key is not None and key != self._client_key):
            retire_client(self._client)
            self._client = self._create_client()
            self._client_key = key
        return self._client
