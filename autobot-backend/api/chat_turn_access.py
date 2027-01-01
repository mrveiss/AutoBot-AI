# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A turn's chat id is checked before it is used, and a chat the turn starts keeps its owner (#14010).

The routes that name the chat in their path check it with a dependency. The turn routes that take it in the body
call ``check_turn_session`` first, with the same validator, before the message is scanned, stored or answered.
Every route whose turn can start a chat records the new chat's owner here, before the turn stores anything.
"""

import asyncio

from fastapi import HTTPException, Request

from autobot_shared.logging_manager import get_logger
from chat_history.legacy_transcripts import legacy_transcript_file
from chat_history.session_file import chat_is_stored, session_file_exists
from chat_history.session_lease import session_lease
from security.session_owner_claim import release_owner_claim
from security.session_ownership import SessionOwnershipValidator, build_owner_metadata
from utils.chat_utils import validate_chat_session_id

logger = get_logger(__name__)

#: The validator's answers under which a chat that is not stored yet is the caller's new chat. A share, an
#: organisation admin or a violation let through by ``log_only`` does not make the caller its owner.
_CREATOR_REASONS = frozenset({"legacy_migration", "owner_match", "enforcement_disabled", "auth_disabled"})


async def _drop_cached_claim(session_id: str, username: str) -> None:
    """Remove the ownership cache entry while it still names *username*, so the next check reads the chat file."""
    from autobot_shared.redis_client import get_redis_client  # noqa: PLC0415

    try:
        redis = await get_redis_client(async_client=True, database="main")
    except Exception as exc:  # the refusal stands whether or not the cache answers
        logger.warning("No cache to drop the claim on session %s... from: %s", session_id[:8], type(exc).__name__)
        return
    await release_owner_claim(SessionOwnershipValidator(redis), session_id, username)


async def _refuse_unless_recorded_for(manager, session_id: str, username: str) -> None:
    """The refusal for a chat that someone else stored while this turn was being admitted."""
    if await manager.get_session_owner(session_id) != username:
        await _drop_cached_claim(session_id, username)
        raise HTTPException(status_code=403, detail="You do not have permission to access this conversation")


async def record_new_chat_owner(session_id: str, request: Request, ownership: dict) -> None:
    """Write the durable owner of a chat this turn starts, as ``POST /chat/sessions`` does.

    A stored chat is left as it is and takes no lease. So is an id that only a legacy transcript holds.
    """
    from api import chat as chat_api  # tests patch the manager there

    reason = ownership.get("reason")
    if reason not in _CREATOR_REASONS:
        return
    owner = build_owner_metadata(ownership.get("user_data"))
    if not owner:
        return
    manager = chat_api.get_chat_history_manager(request)
    if await chat_is_stored(manager, session_id):
        # ``legacy_migration`` says there was no chat file: one that is there now was written since.
        if reason == "legacy_migration" and await session_file_exists(manager, session_id):
            await _refuse_unless_recorded_for(manager, session_id, owner["owner"])
        return
    if await asyncio.to_thread(legacy_transcript_file, session_id) is not None:
        return
    async with session_lease(session_id, "record_chat_owner"):  # serialised with create and delete on this id
        if await chat_is_stored(manager, session_id):
            await _refuse_unless_recorded_for(manager, session_id, owner["owner"])
        else:
            await manager.save_session(session_id, messages=[], append=True, metadata=owner)


async def check_turn_session(session_id: str | None, request: Request) -> None:
    """Refuse a chat the caller may not use, and record who a new one belongs to.

    A missing or badly formed id is left to the route, which answers it as it always has.
    """
    from api import chat as chat_api  # the one check lives there, and tests patch it there

    if not session_id or not validate_chat_session_id(session_id):
        return
    ownership = await chat_api.validate_chat_ownership(session_id, request)
    await record_new_chat_owner(session_id, request, ownership)
