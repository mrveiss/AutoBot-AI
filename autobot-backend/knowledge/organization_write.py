# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""For which organization a person may file knowledge (#24050).

An entry's ``organization_id`` gives it to that organization's members, so a caller names only

- their own organization, or
- one a module's rule allows (``knowledge.organization_write``), such as a company below their own, or
- any, as a platform-wide administrator: the user's stored flag, or a role in ``CROSS_ORG_KB_ROLES``.

Everything else is refused, also when no module is installed, when its rule cannot be loaded and when the caller has no
organization. ``admin`` alone is not enough: that role is an administrator *within* an organization (#12786).

A route that takes an ``organization_id`` calls :func:`require_writable_organization`, or with caller-supplied
metadata :func:`require_writable_ownership`, which holds ``group_ids`` to the same organization (#24137).
``store_fact`` and ``update_fact`` ask once more through :func:`own_organization` for every write made in a caller's
scope, or in :func:`organization_checked_writes`; there an administrator's metadata is otherwise stored as given.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, Optional

from fastapi import HTTPException

from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import resolve_principal_id
from knowledge import tenant_groups
from knowledge.utils import compared_team_id, decode_id_list
from knowledge.write_scope import CallerWrite, KbWriteDenied, current_caller_write
from module_connections import KNOWLEDGE_ORGANIZATION_WRITE, connections

logger = get_logger(__name__)

#: "May write knowledge across an organization boundary" (#12786): not the same question as ``is_admin_role``, whose
#: ``admin`` is absent here on purpose. ``platform_admin``: no code mints this role string, the platform-wide flag is
#: ``users.is_platform_admin``; it stays so that a deployment that does set it keeps its meaning.
CROSS_ORG_KB_ROLES: frozenset[str] = frozenset({"platform_admin", "superadmin"})

_REFUSED = "You can add knowledge only for your own organization or for one below it"

_NO_TEAM = "Team not found"

_CHECKED_WRITER: ContextVar[Optional[CallerWrite]] = ContextVar("kb_organization_checked_writer", default=None)


def _principal(user: Optional[Dict[str, Any]]) -> CallerWrite:
    user = user or {}
    return CallerWrite(resolve_principal_id(user), user.get("org_id"), user.get("role"))


def _is_stored_spelling(organization_id: Any) -> bool:
    """Whether *organization_id* is spelled as members' ids are; any other spelling is stored and matches nobody."""
    try:
        return str(uuid.UUID(str(organization_id))) == str(organization_id)
    except ValueError:
        return False


async def _is_platform_wide(caller: CallerWrite) -> bool:
    from user_management.platform_admin import is_platform_admin  # noqa: PLC0415 -- the database layer, on use

    return caller.role in CROSS_ORG_KB_ROLES or await is_platform_admin(None, caller.user_id)


async def may_write_for_organization(caller: CallerWrite, organization_id: Any) -> bool:
    """Whether *caller* may file an entry under *organization_id*, by the rule at the top of this module."""
    if caller.org_id and str(caller.org_id) == str(organization_id):
        return True
    if not _is_stored_spelling(organization_id):
        return False
    if await _is_platform_wide(caller):
        return True
    module_rule = connections.provider(KNOWLEDGE_ORGANIZATION_WRITE)
    if not caller.org_id or module_rule is None:
        return False
    return await module_rule(str(caller.org_id), str(organization_id)) is True


async def _may_name_teams(caller: CallerWrite, team_ids: Any) -> bool:
    """Whether every team is a live one of *caller*'s organization, or *caller* is a platform-wide administrator."""
    return await tenant_groups.all_teams_of_organization(team_ids, caller.org_id) or await _is_platform_wide(caller)


async def require_writable_organization(user: Optional[Dict[str, Any]], organization_id: Any) -> None:
    """HTTP 403 unless the signed-in *user* may file an entry under *organization_id*; none named is fine."""
    if organization_id and not await may_write_for_organization(_principal(user), organization_id):
        logger.warning("Refused a knowledge write that names an organization its caller may not write for")
        raise HTTPException(status_code=403, detail=_REFUSED)


async def require_own_teams(
    team_ids: Any, org_id: Any, *, unless_platform_wide: Optional[Dict[str, Any]] = None
) -> None:
    """HTTP 404 unless every named team is a live team of *org_id*; an unknown team gets the same answer (#24137).

    A route that stores an entry passes its signed-in user as *unless_platform_wide*: a platform-wide
    administrator may name any team there, as with an organization.
    Share and permissions pass none: on purpose, they hold platform administrators to their own organisation.
    """
    if not team_ids or await tenant_groups.all_teams_of_organization(team_ids, org_id):
        return
    if unless_platform_wide is None or not await _is_platform_wide(_principal(unless_platform_wide)):
        raise HTTPException(status_code=404, detail=_NO_TEAM)


async def require_writable_ownership(user: Optional[Dict[str, Any]], metadata: Dict[str, Any]) -> None:
    """The route check for caller-supplied *metadata*: its organization (403), then its teams (404)."""
    await require_writable_organization(user, metadata.get("organization_id"))
    await require_own_teams(metadata.get("group_ids"), (user or {}).get("org_id"), unless_platform_wide=user)


@contextmanager
def organization_checked_writes(user: Optional[Dict[str, Any]]) -> Iterator[None]:
    """Hold every write in this block to the organizations *user* may write for; it changes nothing else.

    For a route that hands over many entries at once (an import). :func:`~knowledge.write_scope.caller_write_scope`
    would also narrow which duplicates are found.
    """
    token = _CHECKED_WRITER.set(_principal(user))
    try:
        yield
    finally:
        _CHECKED_WRITER.reset(token)


def _with_compared_teams(metadata: Optional[Dict[str, Any]], held: set[str]) -> Optional[Dict[str, Any]]:
    """*metadata* with each newly named team spelled as memberships are; a *held* one stays as stored (#24137)."""
    if not metadata or not metadata.get("group_ids"):
        return metadata
    teams = decode_id_list(metadata["group_ids"])
    return {**metadata, "group_ids": [team if team in held else compared_team_id(team) for team in teams]}


async def own_organization(
    metadata: Optional[Dict[str, Any]], stored: Optional[Dict[str, Any]] = None
) -> Optional[Dict[str, Any]]:
    """*metadata* as it is to be stored; ``KbWriteDenied`` for an organization or team the caller may not write for.

    A non-admin's ownership fields are dropped right after this, so only an administrator's are looked up. A write
    outside both scopes is the system's own and is not asked about. On an edit, *stored* is the fact's metadata:
    a team it already holds is not asked about again.
    """
    held = set(decode_id_list((stored or {}).get("group_ids")))
    metadata = _with_compared_teams(metadata, held)
    organization_id = (metadata or {}).get("organization_id")
    caller = current_caller_write()
    if caller is not None and not is_admin_role(caller.role):
        return metadata
    caller = caller or _CHECKED_WRITER.get()
    if organization_id and caller and not await may_write_for_organization(caller, organization_id):
        raise KbWriteDenied(_REFUSED)
    added = [team for team in decode_id_list((metadata or {}).get("group_ids")) if team not in held]
    if added and caller and not await _may_name_teams(caller, added):
        raise KbWriteDenied(_NO_TEAM)
    return metadata
