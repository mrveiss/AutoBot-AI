# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A cached story is rebuilt after a chat delete and belongs to one user and membership (#23894).

The real story generator and the real delete route; only Redis is in memory.
"""

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import memory.essential_story as story_module
from api import chat_memory_cleanup_test as memory_world
from api import chat_sessions
from autobot_shared.scoping import Principal
from knowledge import acl_epoch, retrieval_invalidation
from testkit.redis_standin import hand_out

SID, _chat = memory_world.SID, memory_world._chat
world = memory_world.world  # the stored chats and memory stores of the #23894 tests
_REAL_SESSION_CLEANUP = chat_sessions._perform_all_session_cleanup  # ``world`` replaces it
_STORY_REDIS = None  # set by ``stories``


class _StoryRedis:
    """The epoch key and the cached stories."""

    def __init__(self) -> None:
        self.data: dict = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, nx=False):
        if not (nx and key in self.data):
            self.data[key] = value

    async def setex(self, key, ttl, value):
        self.data[key] = value


class _KnowledgeBase:
    """The one KB write a chat delete makes; the composed class wraps it the same way (#20958)."""

    @retrieval_invalidation.invalidates_retrieval_caches("session_facts_deleted")
    async def delete_facts_by_session(self, session_id, preserve_important=True):
        return {"deleted_count": 1, "preserved_count": 0, "errors": []}


@pytest.fixture
def stories(monkeypatch) -> list:
    """A story generator over a fake Redis; the returned list holds what the next build renders."""
    redis = _StoryRedis()
    for module in (acl_epoch, retrieval_invalidation):
        hand_out(monkeypatch, redis, module)
    content = ["before the delete"]

    async def _build(_self, _model, principal):
        return f"{content[0]} for {principal.user_id}"

    monkeypatch.setattr(story_module.EssentialStoryGenerator, "_build", _build)
    monkeypatch.setattr(sys.modules[__name__], "_STORY_REDIS", redis)
    return content


async def _story(user_id: str, company_id: str | None = None, groups: tuple = ()) -> str:
    principal = Principal(user_id=user_id, company_id=company_id, group_ids=frozenset(groups))
    # The story imports its factory inside the call; patched only here, so the delete itself sees no client.
    with pytest.MonkeyPatch.context() as patch:
        hand_out(patch, _STORY_REDIS)
        return await story_module.EssentialStoryGenerator().generate("m", principal=principal)


@pytest.mark.asyncio
async def test_a_story_cached_before_a_chat_delete_is_not_served_after_it(world, stories, monkeypatch):
    await _chat(world, SID)
    request = MagicMock()
    request.app.state = SimpleNamespace(knowledge_base=_KnowledgeBase(), context={})
    monkeypatch.setattr(chat_sessions, "_perform_all_session_cleanup", _REAL_SESSION_CLEANUP)
    monkeypatch.setattr(chat_sessions, "dispose_session_transcript", AsyncMock(return_value={}))
    assert await _story("alice") == "before the delete for alice"
    stories[0] = "after the delete"
    assert await _story("alice") == "before the delete for alice", "control: the story is cached"

    await chat_sessions.delete_session.__wrapped__(
        SID, request, ownership={"authorized": True, "reason": "owner_match"}, file_action="delete", file_options=None
    )

    assert await _story("alice") == "after the delete for alice"


@pytest.mark.asyncio
async def test_a_cached_story_is_not_shared_between_users_or_memberships(stories):
    assert await _story("alice", company_id="c1", groups=("g1",)) == "before the delete for alice"
    stories[0] = "rebuilt"

    assert await _story("bob", company_id="c1", groups=("g1",)) == "rebuilt for bob"
    assert await _story("alice", company_id="c2", groups=("g1",)) == "rebuilt for alice"
    assert await _story("alice", company_id="c1") == "rebuilt for alice"
