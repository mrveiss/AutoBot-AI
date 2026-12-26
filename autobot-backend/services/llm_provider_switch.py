# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The runtime provider switch: one setting for every worker, kept until it is cleared (#23730).

``services.llm_default_route`` says which requests follow it. It is not the Settings choice (#23728):
nothing here writes a settings file. The main turn of the chat workflow does not follow it yet: it posts
straight to its Ollama endpoint.

Where Redis is disabled by configuration no switch can be stored, so there is none; where it is enabled and
cannot be reached, the setting is unreadable.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass
from typing import Any, Awaitable, Callable, Dict

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client
from autobot_shared.redis_enabled import redis_disabled
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.store_authority import system_of_record

logger = get_logger(__name__)

SYSTEM_OF_RECORD = system_of_record("llm_provider_switch")
SWITCH_KEY = "autobot:settings:llm_provider_switch"
#: A request must not hang on an unreachable Redis: past this the setting counts as unreadable.
_TIMEOUT_S = env_float_clamped("AUTOBOT_LLM_SWITCH_TIMEOUT_SECONDS", 5.0, min_v=0.5, max_v=60.0)

SWITCH_UNREADABLE = "The language model provider setting could not be read, so nothing was sent to any provider."
SWITCH_NOT_SAVED = "The language model provider setting could not be saved; the previous setting is unchanged."
SWITCH_DISABLED = "A provider switch cannot be saved: Redis is disabled in this deployment's configuration."


@dataclass(frozen=True)
class ProviderSwitch:
    """The provider default requests go to, and the model used with it when the caller names none."""

    provider: str
    model: str = ""


class SwitchStoreUnavailable(RuntimeError):
    """The setting could not be read or written; the message is safe to show to a user."""


class SwitchStoreDisabled(SwitchStoreUnavailable):
    """There is nowhere to keep a switch: Redis is disabled by configuration."""


async def _redis_client() -> Any:
    return await get_redis_client(async_client=True, database="main")


class SharedSwitchStore:
    """The switch in Redis, read on every default request so that all workers agree."""

    def __init__(self, client_factory: Callable[[], Awaitable[Any]] = _redis_client) -> None:
        self._client_factory = client_factory

    async def _command(self, name: str, *args: str) -> Any:
        client = await self._client_factory()
        if client is None:
            raise ConnectionError("no Redis client")
        return await getattr(client, name)(*args)

    async def load(self) -> ProviderSwitch | None:
        """The stored switch, ``None`` when there is none; raises when that cannot be known."""
        try:
            if redis_disabled():
                return None
            raw = await asyncio.wait_for(self._command("get", SWITCH_KEY), _TIMEOUT_S)
            if raw is None:
                return None
            stored = json.loads(decode_redis_value(raw))
            return ProviderSwitch(str(stored["provider"]), str(stored.get("model") or ""))
        except Exception as exc:
            logger.error("Provider switch could not be read: %s", exc)
            raise SwitchStoreUnavailable(SWITCH_UNREADABLE) from exc

    async def save(self, switch: ProviderSwitch) -> None:
        if redis_disabled():
            raise SwitchStoreDisabled(SWITCH_DISABLED)
        await self._write("set", SWITCH_KEY, json.dumps(asdict(switch)))

    async def clear(self) -> None:
        if not redis_disabled():
            await self._write("delete", SWITCH_KEY)

    async def _write(self, name: str, *args: str) -> None:
        try:
            await asyncio.wait_for(self._command(name, *args), _TIMEOUT_S)
        except Exception as exc:
            logger.error("Provider switch could not be written: %s", exc)
            raise SwitchStoreUnavailable(SWITCH_NOT_SAVED) from exc


class LocalSwitchStore:
    """A switch held by one object: for a service built over its own provider registry."""

    def __init__(self) -> None:
        self._switch: ProviderSwitch | None = None

    async def load(self) -> ProviderSwitch | None:
        return self._switch

    async def save(self, switch: ProviderSwitch) -> None:
        self._switch = switch

    async def clear(self) -> None:
        self._switch = None


SwitchStore = SharedSwitchStore | LocalSwitchStore

_SHARED: SwitchStore = SharedSwitchStore()


def shared_switch_store() -> SwitchStore:
    """The process's store over the one shared setting."""
    return _SHARED


class ProcessSwitchStore:
    """Whatever the process's shared store is at each call, so a long-lived service never pins one."""

    async def load(self) -> ProviderSwitch | None:
        return await shared_switch_store().load()

    async def save(self, switch: ProviderSwitch) -> None:
        await shared_switch_store().save(switch)

    async def clear(self) -> None:
        await shared_switch_store().clear()


def service_switch_store(registry: Any, store: SwitchStore | None) -> SwitchStore:
    """The store of an ``LLMService``: *store*, else the shared one, else its own for its own registry."""
    if store is not None:
        return store
    return ProcessSwitchStore() if registry is None else LocalSwitchStore()


async def save_switch(
    registry: Any, store: SwitchStore, provider: str, model: str = "", validate: bool = False
) -> Dict[str, Any]:
    """Store a switch to a registered (and, with *validate*, healthy) provider."""
    registered = {entry["name"] for entry in registry.list_providers()}
    if provider not in registered:
        return {"success": False, "error": f"Unknown provider: {provider}", "available": sorted(registered)}
    if validate and not (await registry.health_check_all()).get(provider, False):
        return {"success": False, "error": f"{provider} failed health check"}
    model = str(model or "")
    await store.save(ProviderSwitch(provider, model))
    logger.info("Switched LLM provider to %s (model=%s)", provider, model)
    return {"success": True, "provider": provider, "model": model}
