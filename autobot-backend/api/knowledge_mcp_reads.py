# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who the knowledge MCP routes read and write for, and when an empty search is a failed one (#16665).

Only a person who signed in directly, by a verified method, keeps the admin read-all and an admin's say over
a fact's owner and reach. Anything else, a run JWT above all (the model calling for a chat user), does not.
"""

import asyncio
from typing import Any, Dict, List

from autobot_shared.auth.permissions import Role
from knowledge.quarantine import servable_unquarantined
from knowledge.root_read import VERIFIED_AUTH_METHODS
from knowledge.search_filters import filter_for_caller, filter_for_user_id, scoped_reader


def _is_model_call(current_user: Dict[str, Any]) -> bool:
    return current_user.get("auth_method") not in VERIFIED_AUTH_METHODS  # missing or unknown: the narrow side


async def visible_to_caller(results: List[Dict], kb, current_user) -> List[Dict]:
    """*results* a read route may return: scoped for a model call, the caller's own view otherwise."""
    if _is_model_call(current_user):
        return await filter_for_user_id(results, kb, scoped_reader(current_user))
    return await filter_for_caller(results, kb, current_user)


def writer_for(current_user: Dict[str, Any]) -> Dict[str, Any]:
    """The principal a write route writes as: a model call writes as its user, never as an admin."""
    return {**current_user, "role": Role.USER.value} if _is_model_call(current_user) else current_user


async def readable_fact_content(kb, fact_id: str, current_user) -> "str | None":
    """The text of fact *fact_id* if a search would serve it to this caller, else None (#13569)."""
    fact = await asyncio.to_thread(kb.get_fact, fact_id)
    hits = servable_unquarantined([{**fact, "id": fact_id}] if fact else [])  # #13009: the search path's gate
    hits = await visible_to_caller(hits, kb, current_user)
    return hits[0].get("content", "") if hits else None


def require_searched(results, kb) -> None:
    """Raise when *results* are empty because there was nothing to search: not "nothing found" (#22373)."""
    if not results and getattr(kb, "vector_store", True) is None:
        raise RuntimeError("knowledge search could not run: no vector store")
