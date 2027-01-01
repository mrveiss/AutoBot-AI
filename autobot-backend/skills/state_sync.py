# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Stored skill state, followed by every worker (#24534).

The stored record (enabled flag and config) is the one source; a worker's registry is a projection of it,
refreshed on use from a read at most ``SKILL_STATE_CACHE_TTL_S`` old. Same shape as the plugin enable state
(``plugin_enable_state.py``, #21944): no cross-worker channel, and a store that cannot be read changes nothing.
"""

import asyncio
import json
import time
from typing import Any, Awaitable, Callable, Dict, List

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_management.cache_wrapper import RedisCache
from skills.base_skill import BaseSkill, SkillStatus
from skills.registry import SkillRegistry

logger = get_logger(__name__)

REDIS_SKILL_PREFIX = "skills:config:"
REDIS_SKILL_ENABLED_PREFIX = "skills:enabled:"

SKILL_STATE_CACHE_TTL_S = env_float_clamped("AUTOBOT_SKILL_STATE_CACHE_TTL_S", 5.0, min_v=0.0, max_v=300.0)
SKILL_STATE_READ_TIMEOUT_S = env_float_clamped("AUTOBOT_SKILL_STATE_READ_TIMEOUT_S", 2.0, min_v=0.1, max_v=60.0)

#: Skill name -> (stored enabled flag, stored config), both raw; None where nothing is recorded.
Stored = Dict[str, tuple[Any, Any]]


class SkillStateSync:
    """Keeps one registry equal to the stored skill state."""

    def __init__(self, registry: SkillRegistry, redis_client: Callable[[], Awaitable[Any]]) -> None:
        self._registry = registry
        self._redis_client = redis_client
        self._lock = asyncio.Lock()  # single flight: one read of the store serves all callers
        self._write_lock = asyncio.Lock()  # held by every local write, and by the read that must not miss one
        self._read_at: float | None = None
        self._generation = 0  # bumped by every local write, so an older read is never applied
        self._unreadable = False
        self._applied_config: Dict[str, Any] = {}
        self._refused: Dict[str, str] = {}

    def invalidate(self, name: str | None = None) -> None:
        """Read the store again on next use; forget what was applied for *name* (every skill when None)."""
        self._generation += 1
        self._read_at = None
        for seen in (self._applied_config, self._refused):
            if name is None:
                seen.clear()
            else:
                seen.pop(name, None)

    def _fresh(self) -> bool:
        return self._read_at is not None and time.monotonic() - self._read_at < SKILL_STATE_CACHE_TTL_S

    async def refresh(self) -> None:
        """Make the registry follow the store, as of at most the TTL ago. Never raises."""
        if self._fresh():
            return
        async with self._lock:
            if self._fresh():
                return
            if not await self._follow():  # written while reading
                async with self._write_lock:  # no local write can overlap this read
                    await self._follow()

    async def _follow(self) -> bool:
        """Read the store once and apply it; False when a local write made the read stale."""
        generation, started = self._generation, time.monotonic()
        names = [info["name"] for info in self._registry.list_skills()]
        try:
            stored = await asyncio.wait_for(self._read(names), SKILL_STATE_READ_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 -- includes the timeout; the last known state stays
            self._read_at = started
            if not self._unreadable:
                logger.warning("Skill state unreadable, keeping the last known state: %s", type(exc).__name__)
            self._unreadable = True
            return True
        if generation != self._generation:
            return False
        self._read_at = started
        if self._unreadable:
            logger.info("Skill state is readable again")
            self._unreadable = False
        self._apply(stored)
        return True

    async def _client(self) -> Any:
        client = await self._redis_client()
        if client is None:
            raise ConnectionError("Redis is not available")
        return client

    async def _read(self, names: List[str]) -> Stored:
        """Every skill's stored flag and config in one round trip."""
        if not names:
            return {}
        keys = [f"{REDIS_SKILL_ENABLED_PREFIX}{n}" for n in names] + [f"{REDIS_SKILL_PREFIX}{n}" for n in names]
        values = await (await self._client()).mget(keys)
        return dict(zip(names, zip(values[: len(names)], values[len(names) :])))

    async def recorded_enabled(self, name: str) -> bool | None:
        """The stored flag of one skill, read now; None when none is recorded. Raises when unreadable."""
        raw = await (await self._client()).get(f"{REDIS_SKILL_ENABLED_PREFIX}{name}")
        return None if raw is None else bool(json.loads(raw))

    async def write(self, key: str, name: str, value: Any) -> bool:
        """Store *value* for skill *name*; False when it could not be stored."""
        async with self._write_lock:
            self.invalidate(name)
            try:
                client = await self._redis_client()
                return bool(client) and await RedisCache(client).set_json(key, value)
            finally:
                self.invalidate(name)

    async def create_enabled(self, name: str) -> bool:
        """Record *name* as enabled only when no flag is recorded; False when one is. Raises when unwritable."""
        async with self._write_lock:
            self.invalidate(name)
            try:
                client = await self._client()
                return bool(await client.set(f"{REDIS_SKILL_ENABLED_PREFIX}{name}", json.dumps(True), nx=True))
            finally:
                self.invalidate(name)

    def _apply(self, stored: Stored) -> None:
        wanted: Dict[str, tuple[BaseSkill, bool]] = {}
        for name, (flag, config) in stored.items():
            skill = self._registry.get(name)
            if skill is None:
                continue  # unregistered while the store was being read
            try:
                self._apply_config(name, config)
                if flag is not None:
                    wanted[name] = (skill, bool(json.loads(flag)))
            except Exception as exc:  # noqa: BLE001 -- one bad record must not stop the others
                logger.warning("Stored state of skill %s not applied: %s", name, type(exc).__name__)
        self._apply_enabled(wanted)

    def _apply_config(self, name: str, raw: Any) -> None:
        if raw is None or self._applied_config.get(name) == raw:
            return
        self._applied_config[name] = raw  # a refused config is reported once, not on every read
        result = self._registry.update_config(name, json.loads(raw))
        if not result["success"]:
            reason = result.get("errors", result.get("error"))
            logger.warning("Stored config of skill %s was refused: %s", name, reason)

    def _dependency_off(self, skill: BaseSkill) -> bool:
        dependencies = skill.get_manifest().dependencies
        return any(not getattr(self._registry.get(dep), "enabled", False) for dep in dependencies)

    def _apply_enabled(self, wanted: Dict[str, tuple[BaseSkill, bool]]) -> None:
        """Switch skills to their recorded flags; dependencies decide the order, not the list."""
        for name, (skill, enabled) in wanted.items():
            if not enabled and skill.status != SkillStatus.DISABLED:
                self._registry.disable_skill(name)
        on = {name: skill for name, (skill, enabled) in wanted.items() if enabled}
        # A skill whose dependency is off goes off too, so a running worker answers what a restarted one does.
        while blocked := [n for n, skill in on.items() if skill.enabled and self._dependency_off(skill)]:
            for name in blocked:
                self._registry.disable_skill(name)
        pending = [name for name, skill in on.items() if not skill.enabled]
        refused: Dict[str, str] = {}
        while pending:  # each pass enables what it can; a pass that enables nothing ends it (cycles included)
            results = {name: self._registry.enable_skill(name) for name in pending}
            refused = {name: result["error"] for name, result in results.items() if not result["success"]}
            if len(refused) == len(pending):
                break
            pending = list(refused)
        self._report_refused(refused)

    def _report_refused(self, refused: Dict[str, str]) -> None:
        for name, reason in refused.items():
            if self._refused.get(name) != reason:
                logger.warning("Skill %s is recorded enabled but was refused: %s", name, reason)
        self._refused = refused
