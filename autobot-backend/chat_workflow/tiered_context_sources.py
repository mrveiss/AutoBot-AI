# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Data sources for the tiered L0-L4 context stack (#5066).

The layers in :mod:`chat_history.layers` are pure renderers — they read what the
caller puts in the context dict and render nothing when it is absent. L2
OnDemand was therefore permanently silent in production: `llm_handler` read
``memory_graph`` off the chat *workflow* manager, which has no such attribute
(#13686). The graph lives on the chat *history* manager.

L4 GoalAncestry (#13687) is wired as of #13704, which supplied the two things
it needed: a server-side session→work-item binding
(:mod:`chat_workflow.session_work_item`) and a tenant-scoped goal lookup. The
work item is never read from the client-supplied request context — that would
have made an unscoped cross-tenant read out of a rendering fix.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once, rearm_once
from autobot_shared.security.failure_description import describe_failure
from chat_workflow.session_work_item import SessionWorkItemBinding, turn_binding
from module_connections import CHAT_GOAL_SERVICE, CHAT_MEMBERSHIP_SERVICE, connections

logger = get_logger(__name__)

_LOOKUP_FAILED = "goal_ancestry_lookup_failed"


async def resolve_memory_graph() -> Any | None:
    """Return the app's initialised memory graph, or None (#13686).

    Reads ``.memory_graph`` off the process-wide ``ChatHistoryManager`` — the
    object that constructs and owns it (``chat_history/base.py:244``) behind an
    idempotent init and the ``memory_graph_enabled`` gate. No graph is
    constructed here; when the manager is absent or its graph failed to
    initialise, L2 degrades to an empty string exactly as designed.
    """
    try:
        from utils.resource_factory import ResourceFactory

        chm = ResourceFactory.get_initialized_chat_history_manager()
        if chm is None:
            logger.debug("Memory graph unavailable: no initialised ChatHistoryManager")
            return None
        return getattr(chm, "memory_graph", None)
    except Exception as exc:
        logger.warning("Memory graph resolution failed: %s", exc)
        return None


def resolve_owner_scope(principal: Any) -> Any | None:
    """OwnerScope of the turn's principal, or None (#18825, #23822).

    ``None`` makes L2 skip the memory graph rather than read unscoped.
    """
    from autobot_memory_graph.owner_scope import OwnerScope, OwnerScopeRequired

    user_id = str(getattr(principal, "user_id", "") or "")  # SYSTEM_SCOPE has none
    if not user_id:
        return None
    try:
        return OwnerScope.for_user(user_id, principal.company_id or None)  # same key graph_owner.py stamps
    except OwnerScopeRequired:
        return None


async def resolve_goal_ancestry(binding: SessionWorkItemBinding) -> list | None:
    """Return the root-first goal ancestry chain for the turn's binding, or None (#13687).

    Both the work item **and** the company come from the server-side session
    binding (:class:`chat_workflow.session_work_item.SessionWorkItemService`),
    which the bind endpoint wrote only after verifying the caller owns the
    session and the work item belongs to their company. It was read once, at the
    start of the turn (#13803).

    Nothing here is taken from the request context bag's own values, nor from
    ``session.metadata["company_id"]``: neither can serve as a tenant scope.

    A turn with no binding is the common case and must cost **no** DB round-trip,
    which is why the falsy check precedes the session factory. Returns None on
    any failure so a goal-lookup error leaves L4 silent rather than failing the
    turn; a continuing failure is logged once until a lookup works again.
    """
    work_item_id, company_id = binding.work_item_id, binding.company_id
    if not work_item_id or not company_id:
        return None
    try:
        # Reject a malformed id before the membership round-trip (#13729): a
        # client-shaped mistake should not cost a query.
        if not _is_uuid(work_item_id):
            logger.debug("Ignoring malformed work_item_id for goal ancestry: %r", work_item_id)
            return None
        if not await _authorisation_still_holds(company_id, binding.user_id):
            return None
        chain = await _query_goal_ancestry(str(work_item_id), company_id)
    except Exception as exc:
        message = "Goal ancestry lookup failed for work item %s: %s"
        log_once(logger, logging.WARNING, _LOOKUP_FAILED, message, work_item_id, describe_failure(exc))
        return None
    rearm_once(logger.name, _LOOKUP_FAILED)
    return chain


def _is_uuid(value: str) -> bool:
    """True when *value* parses as a UUID."""
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError):
        return False


async def _authorisation_still_holds(company_id: str, user_id: str | None) -> bool:
    """Re-check the bound user's access to *company_id* at resolve time (#13729).

    The binding recorded a decision the bind endpoint made, and nothing expired
    it before ``SESSION_WORK_ITEM_TTL_SECONDS`` — so a user removed from the
    company kept receiving its goal chain for up to a day. This closes that
    window at the cost of one indexed membership lookup, and only on sessions
    that actually have a binding.

    Bindings written before #13729 carry no ``user_id``. They are refused rather
    than grandfathered: they expire within the TTL, and the alternative is to
    keep honouring exactly the unverifiable claim this fixes.

    A platform admin may bind a company they are not a member of, so the current
    admin flag is checked too — read from the database, never from the stored
    binding, so losing admin takes effect on the next turn as well.
    """
    if not user_id:
        logger.debug("Goal ancestry: binding predates user recording (#13729); treating as unauthorised")
        return False

    membership = connections.provider(CHAT_MEMBERSHIP_SERVICE)
    if membership is None:
        return False  # nothing can say who is in the company, so not even an admin gets its goal chain

    from user_management.database import get_async_session_factory
    from user_management.platform_admin import is_platform_admin

    factory = get_async_session_factory()
    async with factory() as session:
        if await membership().is_member(session, company_id, user_id):
            return True
        if await is_platform_admin(session, user_id):
            return True

    logger.info("Goal ancestry: user %s is no longer scoped to company %s; chain withheld", user_id, company_id)
    return False


async def _query_goal_ancestry(work_item_id: str, company_id: str | None) -> list | None:
    """The goal chain of *work_item_id*'s goal, scoped to *company_id*.

    Split out to keep both functions inside the 30-line limit; the goal service
    comes from whatever module offers it (#23842). ``user_management``
    (``database`` and ``platform_admin``, which imports it) stays lazy for the
    same reason: ``database`` pulls in ``config_manager`` and the DB pool settings,
    and no other import in this module loads them at import time.
    """
    if not _is_uuid(work_item_id):
        # A malformed id is a client-shaped problem, not a system failure —
        # debug, not a warning. Also checked by the caller, before the
        # membership round-trip; kept here for any direct caller.
        logger.debug("Ignoring malformed work_item_id for goal ancestry: %r", work_item_id)
        return None

    goals = connections.provider(CHAT_GOAL_SERVICE)
    if goals is None:
        return None

    from user_management.database import get_async_session_factory

    factory = get_async_session_factory()
    async with factory() as session:
        chain = await goals().get_goal_ancestry_of_work_item(session, work_item_id, company_id=company_id)
        return chain or None


__all__ = ["resolve_goal_ancestry", "resolve_memory_graph"]


async def build_tiered_context(
    session: Any, message: str, model_name: str, principal: Any, context: dict | None = None
) -> str:
    """Render the tiered L0-L4 context for one turn (moved out of ``llm_handler`` in #18825).

    #13686: the memory graph was read off an object that never had it, so L2 returned "" on
    every turn. #13687/#13704: the goal ancestry comes from the *server-side* session binding,
    never the request body, and both hops are company-scoped. #18825: L2 reads the graph only
    within the turn principal's scope. Every resolver degrades to None rather than failing the
    turn.
    """
    from chat_history.layers import TieredContextBuilder

    return await TieredContextBuilder().build(
        user_message=message,
        model_name=model_name,
        session_id=session.session_id,
        memory_graph=await resolve_memory_graph(),
        owner=resolve_owner_scope(principal),
        principal=principal,  # #16664: L3 retrieves as the turn's user (SYSTEM_SCOPE if none)
        # #13742: deliberately NOT self.knowledge_service. The RAG path retrieves for every
        # use_knowledge turn via the same conversation_aware_retrieve L3 would call, then applies
        # budget_grounded_context for trimming and citation rebinding (#3770/#10837). Handing L3
        # the service here bought a second identical vector search and the same chunks twice in
        # the prompt -- with the copy inside the tiered block escaping that budgeting entirely.
        # L3 keeps its retrieval path for callers that have no separate RAG stage; at this call
        # site the main path owns retrieval, so L3 correctly stays silent.
        knowledge_service=None,
        goal_ancestry=await resolve_goal_ancestry(turn_binding(context)),
    )


def _turn_user_principal(principal: Any):
    """The turn's user principal, or None when the turn has no user: no ``SYSTEM_SCOPE`` fallback (#16665)."""
    from knowledge.search_filters import SYSTEM_SCOPE

    return None if principal is SYSTEM_SCOPE else principal


async def append_memory_context(
    system_prompt: str, session: Any, message: str, model_name: str, principal: Any, context: dict | None = None
) -> str:
    """Append the memory context after the stable system prompt; any failure leaves it unchanged.

    The block is re-ranked against the clock every turn, so it goes last: a prefix cache
    reuses only the common leading bytes and the stable text must come first (#17278).

    When ``TIERED_CONTEXT_ENABLED`` the TieredContextBuilder owns all context appending
    (L0 identity + L1 essential story + L2/L3 on-demand); otherwise the pre-existing
    unconditional EssentialStory path is used. Moved out of ``llm_handler`` in #18825.
    """
    try:
        from chat_history.layers import TIERED_CONTEXT_ENABLED

        if TIERED_CONTEXT_ENABLED:
            prefix = await build_tiered_context(session, message, model_name, principal, context)
        else:
            # Issue #3787: legacy always-loaded compact memory summary.
            from memory.essential_story import EssentialStoryGenerator

            prefix = await EssentialStoryGenerator().generate(
                model_name=model_name, principal=_turn_user_principal(principal)
            )
        return system_prompt + "\n\n" + prefix if prefix else system_prompt
    except Exception as ctx_exc:
        logger.warning("Context injection failed: %s", ctx_exc)
        return system_prompt
