# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Stored role settings: the one home that carries admin-saved role config into every playbook run (#23461, #23316).

Each role that has an admin settings page registers ONE vars provider here. ``PlaybookExecutor`` merges
every provider's vars into every run, so a later run of the role renders the saved values and not the role
defaults. A role var may never share a name with a secret-derived var (``_SECRET_TO_ANSIBLE_VAR``): saving
such a setting is refused when saved, and in a run's merge a secret always wins.
"""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Mapping, Tuple

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.redaction import redact_content, redact_text
from models.database import Node, Setting
from services import database
from services.ansible_secrets import _SECRET_TO_ANSIBLE_VAR, DeploySecretUnavailable, references_names
from services.inventory_builder import _union_roles
from services.rollback_target import deploy_ref_vars

logger = get_logger(__name__)

RoleVarsProvider = Callable[[AsyncSession], Awaitable[Dict[str, Any]]]


@dataclass(frozen=True)
class _Registered:
    """A role's provider and the var names it DECLARED at registration (what a playbook scan looks for)."""

    provider: RoleVarsProvider
    var_names: Tuple[str, ...]


_PROVIDERS: Dict[str, _Registered] = {}


class RoleVarShadowsSecret(ValueError):
    """A role var carries the name of a secret-derived var; secrets are never settable through role settings."""


class RoleSettingsUnavailable(DeploySecretUnavailable):
    """A playbook that references a role's stored vars could not read them; running it would render defaults."""

    def __init__(self, role_name: str, cause: Exception) -> None:
        RuntimeError.__init__(
            self, f"run aborted: the stored settings of role '{role_name}' could not be read ({type(cause).__name__})"
        )
        self.key = None


async def upsert_setting(db: AsyncSession, key: str, value: str, desc: str) -> None:
    """Insert or update a setting row (Issue #2371, #955). The caller commits."""
    result = await db.execute(select(Setting).where(Setting.key == key))
    row = result.scalar_one_or_none()
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value, description=desc))


def register_role_vars_provider(role_name: str, provider: RoleVarsProvider, var_names: Iterable[str]) -> None:
    """Register ``provider`` as the (only) source of ``role_name``'s stored vars; re-registering replaces it.

    ``var_names`` is every var the provider can emit. A playbook that mentions none of them cannot be
    affected by this role's settings, which is what lets a failing provider be survived (see ``merge_run_vars``).
    """
    _PROVIDERS[role_name] = _Registered(provider, tuple(var_names))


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
    role_vars = await _PROVIDERS[role_name].provider(db)
    clash = secret_named_vars(role_vars)
    if clash:
        logger.error("Role '%s' vars named like secrets are dropped, the secrets win: %s", role_name, clash)
    return {k: v for k, v in role_vars.items() if k not in clash}


async def _read_role(role_name: str, ansible_dir: Path, playbook_name: str) -> Dict[str, Any]:
    """One role's stored vars, read in a session of its own so one failure cannot poison the next provider.

    On failure: a playbook that references any of the role's declared vars is refused
    (:class:`RoleSettingsUnavailable`), since it would render the role defaults over what an admin saved.
    A playbook that references none is unaffected: warn and run without them.
    """
    try:
        async with database.db_service.session() as session:
            return await _provider_vars(role_name, session)
    except Exception as exc:
        names = _PROVIDERS[role_name].var_names
        if await asyncio.to_thread(references_names, ansible_dir, ansible_dir / playbook_name, names):
            logger.exception("Stored vars of role '%s' could not be read; %s uses them", role_name, playbook_name)
            raise RoleSettingsUnavailable(role_name, exc) from exc
        logger.warning("Stored vars of role '%s' could not be read; %s does not use them", role_name, playbook_name)
        return {}


async def merge_run_vars(
    secrets: Mapping[str, Any], extra_vars: Mapping[str, Any] | None, ansible_dir: Path, playbook_name: str
) -> Tuple[Dict[str, Any], Tuple[str, ...]]:
    """The extra vars of one playbook run, and the keys whose string values are tagged ``!unsafe``.

    Stored SLM secrets (#3519) + stored role settings (#23461) + a rollback's deploy ref (#20214) + the
    caller's vars, later winning. A role var named like a secret never overrides it. Only the keys the
    caller or a role setting supplies are ``!unsafe`` (#19005); secrets stay plain. Raises
    :class:`RoleSettingsUnavailable` (a ``DeploySecretUnavailable``) when a role's settings that the
    playbook uses cannot be read.
    """
    role_vars: Dict[str, Any] = {}
    for role_name in list(_PROVIDERS):
        role_vars.update(await _read_role(role_name, ansible_dir, playbook_name))
    merged = {
        **secrets,
        **{k: v for k, v in role_vars.items() if k not in secrets},
        **await deploy_ref_vars(playbook_name),
        **(extra_vars or {}),
    }
    return merged, tuple(role_vars) + tuple(extra_vars or ())


def _role_runs_on(node: Node, role_tokens: frozenset[str] | None) -> bool:
    """True when the playbook's role gate selects ``node``; with no gate (``None``) every node.

    ``node_roles`` is the same declared + detected union the inventory stamps for the ``role_*_active`` facts.
    """
    return role_tokens is None or bool(role_tokens & set(_union_roles(node)))


async def _resolve_limit(
    db: AsyncSession, node_ids: List[str] | None, role_tokens: frozenset[str] | None = None
) -> Tuple[List[str] | None, int]:
    """The ansible limit for ``node_ids`` (every node when empty) and how many of those nodes the role changes.

    An explicit selection that matches no node is refused (404): with an empty limit the run would reach
    every node. With a role gate, a run that would change no node is refused the same way.
    """
    query = select(Node).where(Node.node_id.in_(node_ids)) if node_ids else select(Node)
    nodes = (await db.execute(query)).scalars().all()
    if node_ids and not nodes:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="None of the selected nodes exist")
    limit = [n.node_id for n in nodes] if node_ids else None
    count = sum(1 for n in nodes if _role_runs_on(n, role_tokens))
    if role_tokens is not None and not count:
        which = "None of the selected nodes carries" if node_ids else "No node carries"
        detail = f"{which} this role; nothing was applied"
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)
    return limit, count


def _run_message(play_result: Mapping[str, Any]) -> str:
    """What an Apply says: for a failed run the host, the task and ansible's reason, credentials masked (#23316)."""
    if play_result.get("success"):
        return "Apply complete"
    from services.ansible_utils import AnsibleRunFailed, failure_log_text

    return failure_log_text(AnsibleRunFailed(play_result.get("output") or ""))


def _masked_output(output: str | None) -> str | None:
    """A run's output as an Apply answers it: whole, with credentials masked."""
    return None if output is None else redact_text(redact_content(output))


async def apply_role_config(
    db: AsyncSession,
    playbook: str,
    tags: List[str],
    extra_vars: Dict[str, Any],
    node_ids: List[str] | None,
    role_tokens: frozenset[str] | None = None,
) -> Dict[str, Any]:
    """Run a role's config playbook on ``node_ids`` (all nodes when empty); shared by the LLM and TTS Apply.

    ``role_tokens``: what the playbook's role gate accepts (``None``: no gate), so ``node_count`` is the nodes it
    changes. Returns ``success``, ``message``, ``node_count``, ``output``; nothing to change is a 404, a raise a 500.
    """
    from services.playbook_executor import get_playbook_executor  # lazy: the executor imports this module

    limit, node_count = await _resolve_limit(db, node_ids, role_tokens)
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
        "message": _run_message(play_result),
        "node_count": node_count,
        "output": _masked_output(play_result.get("output")),
    }
