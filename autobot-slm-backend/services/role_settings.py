# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Stored role settings: the one home that carries admin-saved role config into every playbook run (#23461, #23316).

Each role that has an admin settings page registers ONE vars provider here. ``PlaybookExecutor`` merges
every provider's vars into every run, so a later run of the role renders the saved values and not the role
defaults. A role var may never share a name with a secret-derived var (``_SECRET_TO_ANSIBLE_VAR``): saving
such a setting is refused, and a run merges secrets last, so a secret always wins.
"""

from typing import Any, Awaitable, Callable, Dict, List, Mapping, Tuple

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from models.database import Node, Setting
from services import database
from services.ansible_secrets import _SECRET_TO_ANSIBLE_VAR

logger = get_logger(__name__)

RoleVarsProvider = Callable[[AsyncSession], Awaitable[Dict[str, Any]]]

_PROVIDERS: Dict[str, RoleVarsProvider] = {}


class RoleVarShadowsSecret(ValueError):
    """A role var carries the name of a secret-derived var; secrets are never settable through role settings."""


async def upsert_setting(db: AsyncSession, key: str, value: str, desc: str) -> None:
    """Insert or update a setting row (Issue #2371, #955). The caller commits."""
    result = await db.execute(select(Setting).where(Setting.key == key))
    row = result.scalar_one_or_none()
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value, description=desc))


def register_role_vars_provider(role_name: str, provider: RoleVarsProvider) -> None:
    """Register ``provider`` as the (only) source of ``role_name``'s stored vars; re-registering replaces it."""
    _PROVIDERS[role_name] = provider


def unregister_role_vars_provider(role_name: str) -> None:
    """Remove a role's provider (a no-op when none is registered)."""
    _PROVIDERS.pop(role_name, None)


def secret_named_vars(role_vars: Mapping[str, Any]) -> List[str]:
    """The names in ``role_vars`` that a stored secret also provides."""
    return sorted(set(role_vars) & set(_SECRET_TO_ANSIBLE_VAR.values()))


def refuse_secret_named_vars(role_name: str, role_vars: Mapping[str, Any]) -> None:
    """The write-time check: raise :class:`RoleVarShadowsSecret` if ``role_vars`` carries a secret's var name."""
    clash = secret_named_vars(role_vars)
    if clash:
        raise RoleVarShadowsSecret(f"role '{role_name}' settings would override secret var(s): {', '.join(clash)}")


async def _provider_vars(role_name: str, db: AsyncSession) -> Dict[str, Any]:
    """One role's vars with secret-named keys dropped, loudly: at merge time the secrets win."""
    role_vars = await _PROVIDERS[role_name](db)
    clash = secret_named_vars(role_vars)
    if clash:
        logger.error("Role '%s' vars named like secrets are dropped, the secrets win: %s", role_name, clash)
    return {k: v for k, v in role_vars.items() if k not in clash}


async def collect_role_vars(db: AsyncSession) -> Dict[str, Any]:
    """Merge every registered provider's vars, secret-named vars dropped."""
    merged: Dict[str, Any] = {}
    for role_name in list(_PROVIDERS):
        merged.update(await _provider_vars(role_name, db))
    return merged


async def _run_role_vars() -> Dict[str, Any]:
    """Every role's stored vars for a run, read in a session of its own like ``fetch_deploy_secrets``.

    A provider that fails is logged and its role runs with the role defaults: one unreadable
    setting must not stop every other playbook, the SLM self-update included.
    """
    merged: Dict[str, Any] = {}
    async with database.db_service.session() as session:
        for role_name in list(_PROVIDERS):
            try:
                merged.update(await _provider_vars(role_name, session))
            except Exception:
                logger.exception("Stored vars for role '%s' could not be read; its defaults apply", role_name)
    return merged


async def merge_run_vars(
    secrets: Mapping[str, Any], deploy_ref: Mapping[str, Any], extra_vars: Mapping[str, Any] | None
) -> Tuple[Dict[str, Any], Tuple[str, ...]]:
    """The extra vars of one playbook run, and the keys whose string values are tagged ``!unsafe``.

    Stored SLM secrets (#3519) + stored role settings (#23461) + a rollback's deploy ref (#20214) + the
    caller's vars, later winning. A role var named like a secret never overrides it. Only the keys the
    caller or a role setting supplies are ``!unsafe`` (#19005); secrets stay plain.
    """
    role_vars = await _run_role_vars()
    merged = {**secrets, **{k: v for k, v in role_vars.items() if k not in secrets}, **deploy_ref, **(extra_vars or {})}
    return merged, tuple(role_vars) + tuple(extra_vars or ())


async def _resolve_limit(db: AsyncSession, node_ids: List[str] | None) -> Tuple[List[str] | None, int]:
    """The ansible limit and the number of target nodes for ``node_ids`` (every node when empty)."""
    if node_ids:
        nodes = (await db.execute(select(Node).where(Node.node_id.in_(node_ids)))).scalars().all()
        limit = [n.node_id for n in nodes]
        return limit, len(limit)
    return None, len((await db.execute(select(Node))).scalars().all())


async def apply_role_config(
    db: AsyncSession, playbook: str, tags: List[str], extra_vars: Dict[str, Any], node_ids: List[str] | None
) -> Dict[str, Any]:
    """Run a role's config playbook on ``node_ids`` (all nodes when empty); shared by the LLM and TTS Apply.

    Returns ``success``, ``message``, ``node_count`` and ``output``; any failure is a 500.
    """
    from services.playbook_executor import get_playbook_executor  # lazy: the executor imports this module

    limit, node_count = await _resolve_limit(db, node_ids)
    try:
        play_result = await get_playbook_executor().execute_playbook(
            playbook_name=playbook, limit=limit, tags=tags, extra_vars=extra_vars
        )
    except Exception as exc:
        logger.error("Config apply of %s failed: %s", playbook, exc)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error") from exc
    logger.info("Config applied: playbook=%s nodes=%d success=%s", playbook, node_count, play_result.get("success"))
    return {
        "success": play_result.get("success", False),
        "message": play_result.get("message", "Apply complete"),
        "node_count": node_count,
        "output": play_result.get("output"),
    }
