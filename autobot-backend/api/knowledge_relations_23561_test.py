# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Missing relation facts retain their identity through the API."""

from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from api.knowledge_relations import _relation_result
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.relations import RelationsMixin


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["source", "target", "start"])
async def test_missing_relation_fact(role):
    kb = RelationsMixin()
    kb.ensure_initialized = Mock()
    missing_id = f"{role}:42"
    kb._fact_exists = AsyncMock(side_effect=lambda fid: fid != missing_id)
    if role == "start":
        result = await kb.traverse_relations(missing_id)
    else:
        result = await kb.create_fact_relation("source:42", "target:42", "related_to")

    assert result == {"success": False, "message": FACT_NOT_FOUND, "fact_id": missing_id, "role": role}
    with pytest.raises(HTTPException) as exc:
        _relation_result(result, "fallback")
    assert (exc.value.status_code, exc.value.detail) == (400, result)


def test_longer_message_is_not_a_missing_fact():
    message = f"{FACT_NOT_FOUND}: extra"
    with pytest.raises(HTTPException) as exc:
        _relation_result({"success": False, "message": message}, "fallback")
    assert exc.value.detail == message


@pytest.mark.asyncio
async def test_created_relation_can_be_traversed():
    kb = RelationsMixin()
    kb.ensure_initialized = Mock()
    kb._fact_exists = AsyncMock(return_value=True)
    kb.redis = Mock()
    redis = kb.redis()
    pipe = redis.pipeline()
    pipe.execute = AsyncMock()

    created = await kb.create_fact_relation("a", "b", "relates_to")
    assert _relation_result(created, "fallback")["relation"]["type"] == "related_to"
    pipe.execute.assert_awaited_once()
    key, entry = pipe.rpush.call_args_list[0].args
    redis.lrange = AsyncMock(return_value=[entry])

    traversal = await kb.traverse_relations("a", max_depth=1, relation_types=["relates_to"])
    redis.lrange.assert_awaited_once_with(key, 0, -1)
    assert traversal["nodes_visited"] == 2
    assert traversal["edges"] == [{"from": "a", "to": "b", "type": "related_to"}]
