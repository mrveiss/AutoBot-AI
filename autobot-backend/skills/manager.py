# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Skill Manager (Issue #731)

High-level manager for the skills system. Handles initialization,
per-user skill preferences (via Redis), and skill execution routing.
"""

import time
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_management.cache_wrapper import RedisCache
from autobot_shared.singleton_factory import lazy_singleton
from skills.registry import SkillRegistry, get_skill_registry
from skills.state_sync import REDIS_SKILL_ENABLED_PREFIX, REDIS_SKILL_PREFIX, SkillStateSync

logger = get_logger(__name__)

#: Why a change was refused when the store did not take it (#24534).
STATE_NOT_SAVED = "The skill state could not be saved, so nothing was changed"
REDIS_USER_SKILLS_PREFIX = "skills:user:"


class SkillManager:
    """Manages skill lifecycle, configuration persistence, and execution.

    Uses Redis for persistent storage of skill configs and user preferences.
    Includes metrics tracking for skill performance monitoring (Issue #4339).
    """

    def __init__(self, registry: SkillRegistry | None = None) -> None:
        self._registry = registry or get_skill_registry()
        self._metrics: Any | None = None
        self._state = SkillStateSync(self._registry, lambda: _get_redis())

    @property
    def registry(self) -> SkillRegistry:
        """Access the underlying skill registry."""
        return self._registry

    async def initialize(self) -> Dict[str, Any]:
        """Initialize the skills system: discover and load all skills."""
        count = self._registry.discover_builtin_skills()
        custom = await self._load_custom_definitions()
        self._state.invalidate()
        await self.refresh_state()

        return {
            "skills_discovered": count,
            "custom_reregistered": custom,
            "total_registered": self._registry.skill_count,
            "categories": list(self._registry.categories),
        }

    async def _load_custom_definitions(self) -> int:
        """Re-register custom/hub skill definitions so they survive restart (#11277 T0).

        Hub skills persist to Redis but are otherwise lost from the in-process
        registry on restart. Re-register each as a declarative descriptor so it
        reappears in list/route. (MCP process reattachment is handled in T2.2.)
        """
        from skills.base_skill import SkillManifest
        from skills.hub import SkillHub

        registered = 0
        try:
            installed = await SkillHub().list_installed()
        except Exception:
            logger.exception("Failed to list hub skills during reload")
            return 0
        for rec in installed:
            manifest = SkillManifest(
                name=rec.name,
                version=rec.version or "1.0.0",
                description=f"Hub skill {rec.name}",
                category="hub",
            )
            if self._registry.register_declarative(manifest, source="hub"):
                registered += 1
        if registered:
            logger.info("Re-registered %d custom/hub skill(s) at boot", registered)
        return registered

    async def execute_skill(
        self,
        skill_name: str,
        action: str,
        params: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Execute a skill action.

        Args:
            skill_name: Name of the skill to execute.
            action: Tool/action name within the skill.
            params: Parameters for the action.

        Returns:
            Result dict from the skill execution.
        """
        await self.refresh_state()
        skill = self._registry.get(skill_name)
        if not skill:
            return {"success": False, "error": f"Skill '{skill_name}' not found"}
        if not skill.enabled:
            return {"success": False, "error": f"Skill '{skill_name}' is disabled"}

        manifest = skill.get_manifest()
        if action not in manifest.tools:
            return {
                "success": False,
                "error": f"Unknown action '{action}' for skill '{skill_name}'",
            }

        # Track execution with metrics (Issue #4339)
        start_time = time.time()
        result = None
        error_type = None

        try:
            result = await skill.execute(action, params)
            success = result.get("success", True)
            return result
        except Exception as e:
            logger.exception("Skill execution failed: %s.%s", skill_name, action)
            success = False
            error_type = type(e).__name__
            return {
                "success": False,
                "error": f"Execution failed for {skill_name}.{action}",
            }
        finally:
            # Log metrics asynchronously (non-blocking)
            duration_ms = (time.time() - start_time) * 1000
            try:
                metrics = await self._get_metrics()
                if metrics:
                    await metrics.log_invocation(
                        skill_id=skill_name,
                        action=action,
                        success=success,
                        duration_ms=duration_ms,
                        error_type=error_type,
                    )
            except Exception as e:
                logger.debug("Failed to log skill metrics: %s", e)

    async def get_user_skill_preferences(self, user_id: str) -> Dict[str, bool]:
        """Get per-user skill enable/disable preferences from Redis.

        Returns mapping of skill_name -> enabled.
        """
        redis_client = await _get_redis()
        if not redis_client:
            return {}
        cache = RedisCache(redis_client)
        return await cache.get_json(f"{REDIS_USER_SKILLS_PREFIX}{user_id}", default={})

    async def save_user_skill_preferences(self, user_id: str, preferences: Dict[str, bool]) -> bool:
        """Save per-user skill preferences to Redis."""
        redis_client = await _get_redis()
        if not redis_client:
            return False
        cache = RedisCache(redis_client)
        return await cache.set_json(f"{REDIS_USER_SKILLS_PREFIX}{user_id}", preferences)

    async def refresh_state(self) -> None:
        """Bring the registry up to the stored skill state before it is read (#24534)."""
        await self._state.refresh()

    async def set_enabled(self, skill_name: str, enabled: bool) -> Dict[str, Any]:
        """Enable or disable a skill here and in the store; a change the store does not take does not stand.

        The one write path of the flag. A refusal for a failed save carries ``not_saved``.
        """
        await self.refresh_state()
        if enabled:  # switched on only after the store took it
            result = self._registry.check_enable(skill_name)
            if not result["success"]:
                return result
            if not await self.persist_skill_enabled(skill_name, True):
                return _not_saved()
            return self._registry.enable_skill(skill_name)
        skill = self._registry.get(skill_name)
        was_enabled = bool(skill and skill.enabled)
        result = self._registry.disable_skill(skill_name)
        if not result["success"] or await self.persist_skill_enabled(skill_name, False):
            return result
        if was_enabled:
            self._registry.enable_skill(skill_name)
        return _not_saved()

    async def recorded_enabled(self, skill_name: str) -> bool | None:
        """The stored flag, read now; None when none is recorded. Raises when the store cannot be read."""
        return await self._state.recorded_enabled(skill_name)

    async def restore_enabled(self, skill_name: str, recorded: bool | None, was_enabled: bool) -> bool:
        """Undo an enable: put the stored flag back as it was (none, if none was) and the skill off if it was.

        A flag that reads as disabled by now was switched off elsewhere meanwhile, and stays.
        """
        try:
            current = await self._state.recorded_enabled(skill_name)
        except Exception as exc:  # noqa: BLE001 -- what cannot be read is not overwritten
            logger.warning("Stored state of skill %s unreadable: %s", skill_name, type(exc).__name__)
            return False
        if current is False:
            saved = True
        elif recorded is None:
            saved = await self._state.forget_enabled(skill_name)
        else:
            saved = await self.persist_skill_enabled(skill_name, recorded)
        if saved and not was_enabled:
            return self._registry.disable_skill(skill_name)["success"]
        return saved

    async def auto_enable(self, skill_name: str) -> Dict[str, Any]:
        """Enable a skill without an admin asking: a recorded disable stands (#24534).

        A flag is written only when none is recorded, and never over one that appeared in the meantime.
        """
        await self.refresh_state()
        try:
            recorded = await self._state.recorded_enabled(skill_name)
            if recorded is None:
                result = self._registry.check_enable(skill_name)
                if not result["success"]:
                    return result
                if await self._state.create_enabled(skill_name):
                    return self._registry.enable_skill(skill_name)
                recorded = await self._state.recorded_enabled(skill_name)
        except Exception as exc:  # unknown is not "allowed"
            logger.warning("Cannot tell whether skill %s is disabled: %s", skill_name, type(exc).__name__)
            return _not_saved()
        if not recorded:
            return {"success": False, "error": f"Skill '{skill_name}' was disabled and stays disabled"}
        return self._registry.enable_skill(skill_name)

    async def set_config(self, skill_name: str, config: Dict[str, Any]) -> Dict[str, Any]:
        """Apply and store a skill's configuration; a config the store does not take is undone."""
        await self.refresh_state()
        skill = self._registry.get(skill_name)
        previous = skill.config if skill else {}
        result = self._registry.update_config(skill_name, config)
        if not result["success"] or await self.persist_skill_config(skill_name, config):
            return result
        if skill:
            skill.apply_config(previous)
        return _not_saved()

    async def persist_skill_config(self, skill_name: str, config: Dict[str, Any]) -> bool:
        """Persist a skill's configuration to Redis."""
        return await self._state.write(f"{REDIS_SKILL_PREFIX}{skill_name}", skill_name, config)

    async def persist_skill_enabled(self, skill_name: str, enabled: bool) -> bool:
        """Persist a skill's enabled/disabled state to Redis (Issue #993)."""
        return await self._state.write(f"{REDIS_SKILL_ENABLED_PREFIX}{skill_name}", skill_name, enabled)

    def list_skills_by_category(self) -> Dict[str, List[Dict[str, Any]]]:
        """Group all skills by their category."""
        by_category: Dict[str, List[Dict[str, Any]]] = {}
        for skill_info in self._registry.list_skills():
            category = skill_info["category"]
            by_category.setdefault(category, []).append(skill_info)
        return by_category

    async def sync_external_repo(self, repo_id: str) -> List[Dict[str, Any]]:
        """Import skill packages from an external SkillRepo and persist them.

        Looks up the SkillRepo by *repo_id*, delegates to
        :class:`~skills.external_importer.ExternalSkillImporter` for git repos
        or HTTP catalogs, persists the resulting SkillPackage rows (SANDBOXED),
        and updates the repo's ``skill_count`` and ``last_synced`` timestamp.

        Args:
            repo_id: Primary key of the SkillRepo to sync.

        Returns:
            List of dicts ``{"name": ..., "version": ..., "id": ...}`` for
            each newly imported package.

        Raises:
            ValueError: If the repo is not found or its type is unsupported.
            RuntimeError: If the underlying import fails (e.g. git not available).
        """
        from sqlalchemy import select

        from autobot_shared.time_utils import now_utc
        from skills.db import skills_session_context
        from skills.external_importer import ExternalSkillImporter
        from skills.models import RepoType, SkillPackage, SkillRepo

        async with skills_session_context() as session:
            result = await session.execute(select(SkillRepo).where(SkillRepo.id == repo_id))
            repo = result.scalar_one_or_none()
            if repo is None:
                raise ValueError(f"SkillRepo '{repo_id}' not found")

            importer = ExternalSkillImporter()
            if repo.repo_type == RepoType.GIT:
                packages = await importer.import_git_repo(repo.url, repo_id=repo_id)
            elif repo.repo_type == RepoType.HTTP_CATALOG:
                catalog_entries = await importer.import_http_catalog(repo.url)
                packages = []
                for entry in catalog_entries:
                    try:
                        pkg = await importer.install_from_catalog(entry.get("name", "unknown"), entry, repo_id=repo_id)
                        packages.append(pkg)
                    except ValueError as exc:
                        logger.warning("Skipping catalog entry: %s", exc)
            else:
                raise ValueError(
                    f"sync_external_repo does not support repo_type '{repo.repo_type}'"
                    " — use skills.sync for GIT/LOCAL/MCP repo discovery"
                )

            imported: List[Dict[str, Any]] = []
            for pkg in packages:
                existing = await session.scalar(select(SkillPackage).where(SkillPackage.name == pkg.name))
                if existing is not None:
                    logger.debug("Skill '%s' already in DB, skipping", pkg.name)
                    continue
                session.add(pkg)
                imported.append({"name": pkg.name, "version": pkg.version, "id": pkg.id})

            repo.skill_count = len(imported)
            repo.last_synced = now_utc()

        logger.info(
            "sync_external_repo: imported %d package(s) from repo %s",
            len(imported),
            repo_id,
        )
        return imported

    async def install_from_hub(self, skill_id: str) -> Dict[str, Any]:
        """Install a skill from the community hub registry.

        Delegates to :class:`~skills.hub.SkillHub`, which handles registry
        lookup, governance, Redis persistence, and MCP process startup.

        Args:
            skill_id: Registry id or name of the skill to install.

        Returns:
            Dict with ``id``, ``name``, ``mcp_url``, ``version``, and ``installed_at``.
        """
        from skills.hub import SkillHub

        hub = SkillHub()
        installed = await hub.install(skill_id)
        return {
            "id": installed.id,
            "name": installed.name,
            "mcp_url": installed.mcp_url,
            "version": installed.version,
            "installed_at": installed.installed_at,
        }

    def search_skills(self, query: str) -> List[Dict[str, Any]]:
        """Search skills by name, description, or tags."""
        query_lower = query.lower()
        results = []
        for skill_info in self._registry.list_skills():
            if _matches_query(skill_info, query_lower):
                results.append(skill_info)
        return results

    async def _get_metrics(self) -> Any | None:
        """Get or create the SkillMetrics instance (lazy initialization)."""
        if self._metrics is None:
            try:
                from services.skill_management.skill_metrics import SkillMetrics

                self._metrics = SkillMetrics()
            except ImportError:
                logger.debug("SkillMetrics not available")
                return None
        return self._metrics


def _not_saved() -> Dict[str, Any]:
    """The refusal for a change the store did not take."""
    return {"success": False, "error": STATE_NOT_SAVED, "not_saved": True}


def _matches_query(skill_info: Dict[str, Any], query: str) -> bool:
    """Check if a skill matches a search query.

    Helper for search_skills (Issue #731).
    """
    if query in skill_info["name"].lower():
        return True
    if query in skill_info["description"].lower():
        return True
    for tag in skill_info.get("tags", []):
        if query in tag.lower():
            return True
    return False


#: Process-wide SkillManager (#14406).  api/skills.py, api/onboarding.py and
#: skills/trigger_dispatcher.py each used to construct their own, so a
#: trigger-driven invocation and an API-driven one were metered by different
#: instances.  They wrap the same registry singleton, so one manager is correct.
get_skill_manager = lazy_singleton(SkillManager)


async def _get_redis():
    """Get async Redis client, returning None if unavailable.

    Helper for SkillManager Redis operations (Issue #731).
    """
    try:
        from autobot_shared.redis_client import get_async_redis_client

        return await get_async_redis_client(database="main")
    except Exception:
        logger.debug("Redis not available for skill persistence")
        return None
