# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tell every process that a System-vault provider key changed (#24187, one instance of #22628).

The process that writes the key publishes it to its own cache; a counter in Redis tells the others to read the
vault again the next time they ask. Only speech providers ask so far. Without Redis a process keeps its cache.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Optional

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client

logger = get_logger(__name__)

_PROVIDER_KEYS_GENERATION = "autobot:provider_keys:generation"

#: The counter this process's cache was last read at; None until a change has been seen.
_generation_read: Optional[object] = None
#: After a failed re-read, no other is tried before this moment.
_retry_after = 0.0


def _count_change() -> None:
    get_redis_client(database="main").incr(_PROVIDER_KEYS_GENERATION)


async def announce_change() -> None:
    """Call after a committed store, rotation or deletion. Never raises: the write itself succeeded."""
    try:
        await asyncio.to_thread(_count_change)
    except Exception as exc:  # noqa: BLE001 -- the other processes pick the key up at their next start
        logger.warning("Could not announce a provider-key change to other processes: %s", type(exc).__name__)


def _read_again(vault) -> bool:
    """Replace the cache with a fresh read of the vault. False leaves the cache and the vault's state as they are.

    Not the start-up hydration: that one marks the vault unreachable when it fails, which would refuse every key
    this process has not cached. A read that finishes after the wait still publishes what it read.
    """
    from autobot_shared.user_management.database import isolated_session_factory
    from services import provider_key_process_init as process_init
    from user_management.config import get_deployment_config

    async def read() -> None:
        async with isolated_session_factory(get_deployment_config().postgres_url) as factory:
            async with factory() as session:
                await vault._hydrate_all(session, None)

    done: list[bool] = []

    def run() -> None:
        try:
            asyncio.run(read())
            done.append(True)
        except Exception as exc:  # noqa: BLE001 -- keep what this process already holds
            logger.warning("Could not read the provider keys again: %s", type(exc).__name__)

    worker = threading.Thread(target=run, name="provider-key-reread", daemon=True)
    worker.start()
    worker.join(process_init.HYDRATION_TIMEOUT_S)
    return bool(done)


def rehydrate_if_changed() -> None:
    """Read the vault again when another process announced a change. BLOCKING; a no-op on an event loop.

    A failed read keeps the old cache and is tried again after the usual wait.
    """
    global _generation_read, _retry_after
    from services import provider_key_process_init as process_init
    from services import provider_key_vault as vault

    if process_init._on_event_loop():
        return
    try:
        client = get_redis_client(database="main")
        current = None if client is None else client.get(_PROVIDER_KEYS_GENERATION)
    except Exception as exc:  # noqa: BLE001 -- keep what this process already holds
        logger.warning("Could not check for provider-key changes: %s", type(exc).__name__)
        return
    with process_init._lock:
        if current == _generation_read or time.monotonic() < _retry_after:
            return
        if vault._vault_state != vault.VAULT_REACHABLE:  # never read, or lost at start-up: the usual hydration
            process_init._run_bounded(vault)
            process_init._schedule_retry(vault)
        elif not _read_again(vault):
            _retry_after = time.monotonic() + process_init.REHYDRATE_BACKOFF_S
            return
        _generation_read = current
