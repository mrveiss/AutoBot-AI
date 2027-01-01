# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The team memberships of a verified ``TenantContext``, for its KB principal (#19007).

A ``TenantContext`` carries the user and org only, so a route that authorises through
``get_tenant_context`` had a principal with no groups and its users never saw a fact shared to
their team. The memberships come from the canonical team service
(``autobot_shared.user_management.team_service.TeamService.get_user_teams``: live teams only),
the same set ``extract_user_context_from_request`` reads off an ORM ``User``.

A per-(organisation, user) TTL cache keeps this to one query per user per
``KB_TENANT_GROUPS_TTL_SECONDS``. Each entry carries the organisation's membership epoch
(``knowledge.acl_epoch``) it was resolved under, and is served only while that epoch is still the
current one: ``TeamService`` bumps it on a removal or a team delete, so a removed member loses
the team's facts in every worker at once, not when the TTL runs out (#19630). An epoch that cannot be
read serves and fills nothing: the memberships are re-resolved. A lookup that fails resolves to no
groups: logged, never cached, never a broader scope (THREAT_MODEL: fail closed).

A tenant with no organisation (a platform admin, a service principal) resolves to no groups: an
unscoped lookup would return teams of every organisation. A superadmin reads team facts through
an explicit organisation context.

The team lookup is scoped to the tenant's organisation, and the organisation is part of the cache
key, so a team of another organisation can neither be returned nor served from a shared entry.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
from typing import Any, AsyncContextManager, AsyncIterator, Callable

from cachetools import TTLCache

from autobot_shared.env_utils import env_float_clamped, env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.scoping import Principal
from knowledge.acl_epoch import read_membership_epoch
from knowledge.utils import decode_id_list

logger = get_logger(__name__)

#: Seconds a user's resolved team ids are reused (registered in ``env_registry_knowledge``).
KB_TENANT_GROUPS_TTL_SECONDS = env_int_clamped("AUTOBOT_KB_TENANT_GROUPS_TTL_SECONDS", 60, 0, 3600)

#: Seconds a failed lookup is remembered, so an outage is not asked again for every read (#24137).
KB_TENANT_GROUPS_FAILURE_SECONDS = env_int_clamped("AUTOBOT_KB_TENANT_GROUPS_FAILURE_SECONDS", 5, 0, 300)

#: Seconds one lookup may take before it counts as failed (#24137).
KB_TENANT_GROUPS_TIMEOUT_SECONDS = env_float_clamped(
    "AUTOBOT_KB_TENANT_GROUPS_TIMEOUT_SECONDS", 2.0, 0.1, 30.0, positive_finite=True
)

#: Users held at once; the least recently stored entry is evicted past it.
_CACHE_MAX_USERS = 4096

_cache: TTLCache = TTLCache(maxsize=_CACHE_MAX_USERS, ttl=KB_TENANT_GROUPS_TTL_SECONDS)
_failed: TTLCache = TTLCache(maxsize=_CACHE_MAX_USERS, ttl=KB_TENANT_GROUPS_FAILURE_SECONDS)


def _as_uuid(value: Any) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


async def _lookup_team_ids(session: Any, user_id: uuid.UUID, org_id: uuid.UUID) -> tuple[str, ...]:
    """The ids of *user_id*'s live teams in *org_id*, through the canonical team service."""
    from autobot_shared.user_management.base_service import TenantContext  # noqa: PLC0415 -- ORM import on use
    from autobot_shared.user_management.team_service import TeamService  # noqa: PLC0415 -- ORM import on use

    teams = await TeamService(session, TenantContext(org_id=org_id, user_id=user_id)).get_user_teams(user_id)
    return tuple(str(team.id) for team in teams)


def _cached_team_ids(key: tuple[str, str], epoch: str | None) -> tuple[str, ...] | None:
    """The entry for *key* if it was resolved under the current *epoch*; ``None`` re-resolves."""
    if epoch is None:
        return None
    entry = _cache.get(key)
    if entry is None or entry[0] != epoch:
        return None
    return entry[1]


def _log_lookup_failure(exc: Exception) -> None:
    """The type only: an error text can carry a person's id."""
    logger.warning("KB team-membership lookup failed (%s); reading with no groups", type(exc).__name__)


def _ids(user_id: Any, org_id: Any) -> tuple[uuid.UUID, uuid.UUID] | None:
    """Both ids as UUIDs; ``None`` when one is missing or no team row could name it."""
    try:
        return _as_uuid(user_id), _as_uuid(org_id)
    except ValueError:
        return None


async def _read_team_ids(
    key: tuple[str, str],
    ids: tuple[uuid.UUID, uuid.UUID],
    org_id: Any,
    open_session: Callable[[], AsyncContextManager[Any]],
) -> tuple[str, ...]:
    """The team ids from the cache, else from the team service through a session opened only then."""
    epoch = await read_membership_epoch(org_id)  # read BEFORE the lookup: a bump during it orphans the entry it fills
    cached = _cached_team_ids(key, epoch)
    if cached is not None:
        return cached
    async with open_session() as session:
        team_ids = await _lookup_team_ids(session, *ids)
    if epoch is not None:
        _cache[key] = (epoch, team_ids)
    return team_ids


async def _resolve_team_ids(
    user_id: Any, org_id: Any, open_session: Callable[[], AsyncContextManager[Any]]
) -> tuple[str, ...] | None:
    """The live team ids, cached; ``None`` when they are unknown, which is not the same as none.

    One time limit covers the whole lookup: the epoch read, the session and the query.
    """
    ids = _ids(user_id, org_id)
    if ids is None:
        return ()
    key = (str(org_id), str(user_id))
    if key in _failed:
        return None
    try:
        return await asyncio.wait_for(_read_team_ids(key, ids, org_id, open_session), KB_TENANT_GROUPS_TIMEOUT_SECONDS)
    except Exception as exc:
        _failed[key] = True
        _log_lookup_failure(exc)
        return None


@asynccontextmanager
async def _own_session() -> AsyncIterator[Any]:
    """A database session for a lookup whose caller brings none."""
    from user_management.database import db_session_context  # noqa: PLC0415 -- ORM import on use

    async with db_session_context() as session:
        yield session


async def tenant_team_ids(tenant: Any, session: Any) -> list[str] | None:
    """The team ids of *tenant*'s user in its organisation, cached; ``[]`` with no user, ``None`` when unknown."""
    user_id, org_id = getattr(tenant, "user_id", None), getattr(tenant, "org_id", None)
    team_ids = await _resolve_team_ids(user_id, org_id, lambda: nullcontext(session))
    return None if team_ids is None else list(team_ids)


async def tenant_group_ids(tenant: Any, session: Any) -> list[str]:
    """:func:`tenant_team_ids` with a failed lookup as no teams."""
    return await tenant_team_ids(tenant, session) or []


async def team_ids_of(user_id: str | None, org_id: str | None) -> list[str] | None:
    """:func:`tenant_team_ids` for a sign-in that brings no database session (#24137).

    No user or no organisation resolves to no groups; ``None`` means the lookup failed.
    """
    if not user_id or not org_id:
        return []
    team_ids = await _resolve_team_ids(user_id, org_id, _own_session)
    return None if team_ids is None else list(team_ids)


@dataclass(frozen=True)
class TeamPrincipal(Principal):
    """A principal whose teams were looked up, once; ``lookup_failed``: they are unknown, not none."""

    lookup_failed: bool = False


def teams_not_known(principal: Principal) -> TeamPrincipal:
    """*principal* marked as looked up without an answer, so nothing later in the read asks again."""
    return TeamPrincipal(
        principal.user_id,
        principal.company_id,
        frozenset(),
        principal.is_authenticated,
        principal.is_superadmin,
        lookup_failed=True,
    )


async def with_team_groups(principal: Any) -> Any:
    """*principal* with its teams, where it was built without a way to look them up (#24137).

    Call it once where a read starts and hand the result on, so a cache key and the filter see one answer.
    A principal already looked up or carrying teams, and the system scope, come back unchanged.
    """
    if not isinstance(principal, Principal) or isinstance(principal, TeamPrincipal) or principal.group_ids:
        return principal
    team_ids = await team_ids_of(principal.user_id, principal.company_id)
    if team_ids is None:
        return teams_not_known(principal)
    return TeamPrincipal(
        principal.user_id,
        principal.company_id,
        frozenset(team_ids),
        principal.is_authenticated,
        principal.is_superadmin,
    )


def teams_unknown(principal: Any) -> bool:
    """Whether *principal*'s team lookup failed: nothing read for it may be cached."""
    return isinstance(principal, TeamPrincipal) and principal.lookup_failed


async def all_teams_of_organization(team_ids: list[str] | None, org_id: str | None) -> bool:
    """Whether every id names a live team of *org_id*; no organisation, or nothing decided, is ``False``."""
    team_ids = decode_id_list(team_ids)  # a JSON or comma-joined string is judged by its ids, as a read does
    if not team_ids:
        return True
    if not org_id:
        return False
    try:
        from autobot_shared.user_management.base_service import TenantContext  # noqa: PLC0415 -- ORM on use
        from autobot_shared.user_management.team_service import TeamService  # noqa: PLC0415 -- ORM on use
        from user_management.database import db_session_context  # noqa: PLC0415 -- ORM import on use

        async with db_session_context() as session:
            service = TeamService(session, TenantContext(org_id=_as_uuid(org_id)))
            for team_id in set(team_ids):
                lookup = service.get_team(_as_uuid(team_id))
                if await asyncio.wait_for(lookup, KB_TENANT_GROUPS_TIMEOUT_SECONDS) is None:
                    return False
        return True
    except Exception as exc:  # undecided refuses
        logger.warning("KB team check failed (%s); the team is refused", type(exc).__name__)
        return False
