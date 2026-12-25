# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The mixins answer "Redis not available" through the KB's own readiness predicate (#23547)."""

import pytest

from knowledge.base import KnowledgeBaseCore
from knowledge.categories import CategoriesMixin
from knowledge.collections import CollectionsMixin
from knowledge.stats import StatsMixin

NOT_AVAILABLE = {"success": False, "message": "Redis not available"}


class _Host(CategoriesMixin, CollectionsMixin, StatsMixin):
    """The real guards and the real predicate, without the rest of the knowledge base."""

    redis_ready = KnowledgeBaseCore.redis_ready
    redis = KnowledgeBaseCore.redis


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,args",
    [
        ("create_category", ("tech",)),
        ("get_category", ("c1",)),
        ("get_category_tree", ()),
        ("create_collection", ("docs",)),
        ("get_collection", ("col1",)),
        ("list_collections", ()),
    ],
)
async def test_a_mixin_method_without_a_client_returns_the_failure_result(method: str, args: tuple) -> None:
    kb = _Host()
    kb._aioredis_client = None

    assert await getattr(kb, method)(*args) == NOT_AVAILABLE


@pytest.mark.asyncio
async def test_stats_verification_without_a_client_returns_its_own_error_result() -> None:
    assert await _Host()._verify_stats_consistency() == {"status": "error", "message": "Redis not available"}


def test_the_predicate_follows_the_client_and_never_raises() -> None:
    kb = _Host()
    assert kb.redis_ready() is False  # not even constructed
    kb._aioredis_client = None
    assert kb.redis_ready() is False
    kb._aioredis_client = client = object()
    assert kb.redis_ready() is True
    assert kb.redis() is client
