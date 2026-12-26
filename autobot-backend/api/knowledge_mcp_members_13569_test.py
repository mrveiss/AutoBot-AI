# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every ``kb.<member>`` that api/knowledge_mcp.py reads exists on KnowledgeBase (#13569).

Two resource sites read members the class never had, so they answered "Internal server
error" on every call. A member is real when the class defines it or ``__init__`` sets it.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from unittest.mock import create_autospec, patch

import pytest

from api import knowledge_mcp
from knowledge_base import KnowledgeBase

_MCP = Path(__file__).with_name("knowledge_mcp.py")
#: Probed with ``hasattr`` before use and never present, so the branch behind it does not run.
#: Shrink-only: remove the entry when the branch is wired to a real model or removed.
_PROBED_AND_ABSENT = frozenset({"llm"})


def _kb_members(source: str) -> set[str]:
    """Attribute names read off a name ``kb``, from the AST so prose does not count."""
    return {
        node.attr
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "kb"
    }


def test_every_kb_member_the_module_uses_exists() -> None:
    used = _kb_members(_MCP.read_text(encoding="utf-8"))
    assert {"search", "get_stats", "redis_index_name"} <= used, f"the detector lost its reach: {sorted(used)}"
    real = set(dir(KnowledgeBase()))
    assert used - real == _PROBED_AND_ABSENT, f"read but not on KnowledgeBase: {sorted(used - real)}"


def test_the_detector_reads_code_and_not_prose() -> None:
    sample = '"""kb.in_docstring"""\n# kb.in_comment\nx = kb.chunk_size\nawait_ = kb.get_memory_usage()\n'
    assert _kb_members(sample) == {"chunk_size", "get_memory_usage"}
    assert _kb_members("other.chunk_size\n") == set()


def _kb():
    kb = create_autospec(KnowledgeBase, instance=True)
    kb.redis_index_name = "idx"  # set in __init__, so autospec does not know it
    kb.get_stats.return_value = {
        "total_documents": 3,
        "vector_store": "chromadb",
        "embedding_model": "m",
        "redis_db": 1,
        "db_size": 2048,
    }
    return kb


@pytest.mark.asyncio
async def test_the_stats_resource_is_json_of_values_that_exist() -> None:
    with patch.object(knowledge_mcp, "get_knowledge_base_async", return_value=_kb()):
        response = await knowledge_mcp.read_kb_resource({"uri": "kb://stats"}, {"user_id": "u"})

    assert response["success"] is True
    assert json.loads(response["content"]) == {
        "total_documents": 3,
        "vector_store_type": "chromadb",
        "embedding_model": "m",
        "index_name": "idx",
    }


@pytest.mark.asyncio
async def test_detailed_stats_add_the_redis_values() -> None:
    request = knowledge_mcp.KnowledgeStatsRequest(include_details=True)
    with patch.object(knowledge_mcp, "get_knowledge_base_async", return_value=_kb()):
        response = await knowledge_mcp.mcp_get_knowledge_stats(request, {"user_id": "u"})

    assert response["success"] is True
    assert (response["stats"]["redis_db"], response["stats"]["memory_usage"]) == (1, 2048)
