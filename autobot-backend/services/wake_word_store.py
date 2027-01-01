# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The wake word settings: one set for every worker, kept across restarts (#20976).

Words, configuration and on/off only. Adaptive thresholds, statistics and detection history stay in each
worker's detector. Every read that cannot be known raises, so an unreadable store never turns the matcher
on or off: the caller answers that it could not tell.
"""

import asyncio
import json
from typing import Any, Awaitable, Callable

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import first_time, rearm_once
from autobot_shared.redis_client import get_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.store_authority import system_of_record
from services.wake_word_service import WakeWordConfig, WakeWordDetector

logger = get_logger(__name__)

SYSTEM_OF_RECORD = system_of_record("wake_word_settings")
SETTINGS_KEY = "autobot:settings:wake_word"
#: The fields of ``WakeWordConfig`` an administrator can set; the others keep their defaults.
SAVED_FIELDS = (
    "enabled",
    "wake_words",
    "confidence_threshold",
    "cooldown_seconds",
    "adaptive_threshold",
    "max_false_positive_rate",
    "max_cpu_percent",
)
#: ``/check`` must not hang on an unreachable Redis: past this the settings count as unreadable.
_TIMEOUT_S = env_float_clamped("AUTOBOT_WAKE_WORD_SETTINGS_TIMEOUT_SECONDS", 5.0, min_v=0.5, max_v=60.0)

_UNREADABLE_LOGGED = "settings_unreadable"
SETTINGS_UNREADABLE = "The wake word settings could not be read."
SETTINGS_NOT_SAVED = "The wake word settings could not be saved; the previous settings are unchanged."


class WakeWordStoreUnavailable(RuntimeError):
    """The settings could not be read or written; the message is safe to show."""


def _decode(raw: Any) -> WakeWordConfig:
    """The saved settings, or the defaults when nothing was ever saved."""
    if raw is None:
        return WakeWordConfig()
    stored = json.loads(decode_redis_value(raw))
    return WakeWordConfig(**{name: stored[name] for name in SAVED_FIELDS if name in stored})


async def _redis_client() -> Any:
    return await get_redis_client(async_client=True, database="main")


class WakeWordStore:
    """The settings in Redis; *client_factory* is injectable for tests."""

    def __init__(self, client_factory: Callable[[], Awaitable[Any]] = _redis_client) -> None:
        self._client_factory = client_factory

    async def _client(self) -> Any:
        client = await self._client_factory()
        if client is None:
            raise ConnectionError("no Redis client")
        return client

    async def _read(self) -> WakeWordConfig:
        return _decode(await (await self._client()).get(SETTINGS_KEY))

    async def _write(self, change: Callable[[WakeWordConfig], Any]) -> tuple[WakeWordConfig, Any]:
        async def _step(pipe: Any) -> tuple[WakeWordConfig, Any]:
            config = _decode(await pipe.get(SETTINGS_KEY))
            result = change(config)
            pipe.multi()
            pipe.set(SETTINGS_KEY, json.dumps({name: getattr(config, name) for name in SAVED_FIELDS}))
            return config, result

        client = await self._client()
        return await client.transaction(_step, SETTINGS_KEY, value_from_callable=True)

    async def refresh(self, detector: WakeWordDetector) -> WakeWordDetector:
        """Apply the saved settings to *detector*; raises when they cannot be read."""
        try:
            config = await asyncio.wait_for(self._read(), _TIMEOUT_S)
        except Exception as exc:
            if first_time(logger.name, _UNREADABLE_LOGGED):  # once per outage: callers repeat
                logger.error("Wake word settings could not be read: %s", exc)
            raise WakeWordStoreUnavailable(SETTINGS_UNREADABLE) from exc
        rearm_once(logger.name, _UNREADABLE_LOGGED)
        detector.apply_settings(config)
        return detector

    async def update(self, detector: WakeWordDetector, change: Callable[[WakeWordConfig], Any]) -> Any:
        """Read, *change* and save in one transaction, apply to *detector*, and return what *change* returned.

        *change* may run again when another worker wrote in between. Its ``ValueError`` refusals pass through.
        """
        refused: list[ValueError] = []

        def _checked(config: WakeWordConfig) -> Any:
            try:
                return change(config)
            except ValueError as exc:
                refused.append(exc)
                raise

        try:
            config, result = await asyncio.wait_for(self._write(_checked), _TIMEOUT_S)
        except Exception as exc:
            if refused and exc is refused[-1]:
                raise
            logger.error("Wake word settings could not be written: %s", exc)
            raise WakeWordStoreUnavailable(SETTINGS_NOT_SAVED) from exc
        logger.info("Wake word settings saved: enabled=%s words=%s", config.enabled, config.wake_words)
        detector.apply_settings(config)
        return result


_STORE = WakeWordStore()


def wake_word_store() -> WakeWordStore:
    """The process's store over the one shared setting."""
    return _STORE
