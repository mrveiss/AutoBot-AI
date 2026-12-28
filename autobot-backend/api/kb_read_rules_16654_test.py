# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""These knowledge routes follow the same read rules as search (#16654).

Two users, each with one private fact, and an administrator. The tests use the real ``KnowledgeOwnership``
access check.
"""

from __future__ import annotations

import inspect
import json
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from auth_middleware import check_admin_permission
from autobot_shared.ssot_config import config
from knowledge.ownership import KnowledgeOwnership
from testkit.fake_redis_pipeline import FakeAsyncPipeline

U1 = {"user_id": "u1", "role": "user", "org_id": "org-1"}
U2 = {"user_id": "u2", "role": "user", "org_id": "org-1"}
ADMIN = {"user_id": "a1", "role": "admin", "org_id": "org-1"}
FACTS = {
    "f1": {"metadata": {"owner_id": "u1", "visibility": "private", "type": "manual_page"}},
    "f2": {"metadata": {"owner_id": "u2", "visibility": "private", "type": "manual_page"}},
}
CASES = [(U1, ["f1"]), (U2, ["f2"]), (ADMIN, ["f1", "f2"])]


@pytest.fixture(autouse=True)
def audit():
    with patch("knowledge.search_filters.audit_admin_read", AsyncMock(return_value=True)) as recorded:
        yield recorded


def _kb() -> MagicMock:
    kb = MagicMock()
    kb.ownership_manager = KnowledgeOwnership(redis_client=object())
    kb.get_fact = MagicMock(side_effect=FACTS.get)
    return kb


def _graph_redis() -> MagicMock:
    """Entities e1 and e3 come from u1's fact, e2 from u2's; r1 joins e1 to e2 and r2 joins e1 to e3."""
    sources = {"e1": "f1", "e2": "f2", "e3": "f1"}
    records = {f"entity:{e}": {"id": e, "name": e, "source_document_id": f} for e, f in sources.items()}
    records["relationship:r1"] = {"id": "r1", "source_entity_id": "e1", "target_entity_id": "e2"}
    records["relationship:r2"] = {"id": "r2", "source_entity_id": "e1", "target_entity_id": "e3"}
    redis = MagicMock()
    redis.scan = AsyncMock(return_value=(0, ["entity:e1", "entity:e2"]))
    redis.smembers = AsyncMock(return_value={"r1", "r2"})
    redis.json.return_value.get = AsyncMock(side_effect=records.get)
    redis.pipeline = MagicMock(side_effect=lambda **options: FakeAsyncPipeline(redis, **options))
    return redis


@contextmanager
def _graph():
    with (
        patch("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=_graph_redis())),
        patch("knowledge.get_knowledge_base", AsyncMock(return_value=_kb())),
    ):
        yield


@pytest.mark.parametrize(
    ("module", "route", "parameter"),
    [
        ("api.knowledge_maintenance", "get_synthesis_log", "admin_check"),
        ("api.knowledge_cognition", "get_cognition_store_status", "_user"),
    ],
)
def test_the_log_and_the_status_route_require_an_administrator(module, route, parameter):
    handler = getattr(__import__(module, fromlist=[route]), route)

    assert inspect.signature(handler).parameters[parameter].default.dependency is check_admin_permission


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "facts"), CASES)
async def test_graph_entities_are_those_of_readable_facts(user, facts):
    from api import knowledge_graph_routes as mod

    with _graph():
        answer = await mod.list_entities(entity_type=None, query=None, limit=10, current_user=user)

    assert [entity["source_document_id"] for entity in answer["entities"]] == facts
    assert answer["total"] == len(facts)


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "shown"), [(U1, ["r2"]), (U2, []), (ADMIN, ["r1", "r2"])])
async def test_a_relationship_needs_both_end_entities_readable(user, shown):
    from api import knowledge_graph_routes as mod

    with _graph():
        answer = await mod.get_entity_relationships(entity_id="e1", relationship_type=None, limit=10, current_user=user)

    assert sorted(rel["id"] for rel in answer["relationships"]) == shown


@pytest.mark.asyncio
async def test_an_admin_entity_read_is_audited_with_the_source_fact_ids(audit):
    from api import knowledge_graph_routes as mod

    with _graph():
        await mod.list_entities(entity_type=None, query=None, limit=10, current_user=ADMIN)

    audit.assert_awaited_once_with("a1", {"fact_ids": ["f1", "f2"], "count": 2})


async def _permission_changes(user, fact_id: str):
    from api import knowledge_audit as mod

    kb = _kb()
    stored = FACTS.get(fact_id)
    kb.redis.return_value.hget = AsyncMock(return_value=json.dumps(stored["metadata"]) if stored else None)
    log = MagicMock(get_permission_changes=AsyncMock(return_value=[]))
    with (
        patch.object(mod, "get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        patch.object(mod, "_get_audit_log", AsyncMock(return_value=log)),
    ):
        return await mod.get_permission_changes(request=MagicMock(), current_user=user, fact_id=fact_id, limit=10)


@pytest.mark.asyncio
async def test_the_owner_sees_the_permission_changes_of_a_fact():
    assert (await _permission_changes(U1, "f1"))["count"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("fact_id", ["f1", "unknown"])
async def test_an_unreadable_fact_and_an_unknown_one_answer_alike(fact_id):
    with pytest.raises(HTTPException) as err:
        await _permission_changes(U2, fact_id)

    assert err.value.status_code == 404


@pytest.mark.asyncio
async def test_a_reader_who_is_not_the_owner_is_refused_the_permission_changes():
    with pytest.raises(HTTPException) as err:
        await _permission_changes(ADMIN, "f1")

    assert err.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "organization", "status"),
    [("org_admin", "org-1", 503), ("org_admin", "org-2", 403), ("admin", "org-2", 503), ("user", "org-1", 403)],
)
async def test_a_compliance_report_is_for_the_own_organisation_or_a_platform_admin(role, organization, status):
    from api import knowledge_audit as mod

    report = MagicMock(organization_id=organization)
    with patch.object(mod, "get_or_create_knowledge_base", AsyncMock(return_value=None)):
        with pytest.raises(HTTPException) as err:
            await mod.generate_compliance_report(report, MagicMock(), {"role": role, "org_id": "org-1"})

    assert err.value.status_code == status  # 503: the role and organisation checks were passed


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "shown"), [(U1, False), (U2, False), (ADMIN, True)])
async def test_other_peoples_query_text_is_given_to_administrators_only(user, shown):
    from api.knowledge_search_analytics import get_search_analytics

    stats = {"total_searches": 3, "popular_queries": ["a"], "recent_failed_queries": ["b"]}
    analytics = MagicMock(get_search_performance_stats=MagicMock(return_value=stats))
    with patch("knowledge.search_quality.get_search_analytics", return_value=analytics):
        answer = (await get_search_analytics(current_user=user))["analytics"]

    assert answer["total_searches"] == 3
    assert ("popular_queries" in answer, "recent_failed_queries" in answer) == (shown, shown)


def _hits() -> list:
    return [{"id": fact_id, "metadata": fact["metadata"]} for fact_id, fact in FACTS.items()]


async def _man_pages(user):
    from api import knowledge as mod

    kb = _kb()
    kb.search = AsyncMock(return_value=_hits())
    with patch.object(mod, "get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        answer = await mod.search_man_pages(admin_check=True, req=MagicMock(), query="q", limit=5, current_user=user)
    return [hit["id"] for hit in answer["results"]]


def _node(node_id: str, **metadata) -> dict:
    return {"id": node_id, "metadata": json.dumps({**FACTS.get(node_id, {}).get("metadata", {}), **metadata})}


async def _hybrid(user, *extra_nodes):
    from api import knowledge_relations as mod

    kb = _kb()
    nodes = [_node("f1"), _node("f2"), *extra_nodes]
    kb.hybrid_search = AsyncMock(return_value={"success": True, "vector_results": _hits(), "graph_expanded": nodes})
    with patch.object(mod, "get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        answer = await mod.hybrid_search(MagicMock(), mod.HybridSearchRequest(query="q"), current_user=user)
    return [hit["id"] for hit in answer["vector_results"]], [node["id"] for node in answer["graph_expanded"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "facts"), CASES)
async def test_man_page_search_returns_the_readable_pages(user, facts):
    assert await _man_pages(user) == facts


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "facts"), CASES)
async def test_hybrid_search_filters_matches_and_expanded_facts(user, facts):
    assert await _hybrid(user) == (facts, facts)


@pytest.mark.asyncio
async def test_a_quarantined_expanded_fact_is_withheld_even_from_an_admin():
    quarantined = _node("q1", owner_id="a1", collection=config.research_quarantine_collection)

    assert (await _hybrid(ADMIN, quarantined))[1] == ["f1", "f2"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("read", "ids"), [(_man_pages, ["f1", "f2"]), (_hybrid, ["f1", "f2", "f1", "f2"])])
async def test_an_admin_search_is_audited_with_the_fact_ids(audit, read, ids):
    await read(ADMIN)

    audit.assert_awaited_once_with("a1", {"fact_ids": ids, "count": len(ids)})


@pytest.mark.asyncio
@pytest.mark.parametrize("read", [_man_pages, _hybrid])
async def test_an_admin_search_is_withheld_when_it_cannot_be_audited(audit, read):
    audit.return_value = False

    with pytest.raises(HTTPException) as err:
        await read(ADMIN)

    assert err.value.status_code == 503


@pytest.mark.asyncio
async def test_a_caller_with_no_user_id_is_refused():
    with pytest.raises(HTTPException) as err:
        await _man_pages({"role": "user"})

    assert err.value.status_code == 401


@pytest.mark.asyncio
async def test_result_groups_are_ordered_by_the_score_of_what_is_left():
    from knowledge.serving import readable_answer

    hidden = {"id": "hidden", "score": 0.9}
    low = {"topic": "low", "results": [hidden, {"id": "a", "score": 0.2}], "avg_score": 0.55, "result_count": 2}
    high = {"topic": "high", "results": [{"id": "b", "score": 0.5}], "avg_score": 0.5, "result_count": 1}

    async def read(hits: list) -> list:
        return [hit for hit in hits if hit["id"] != "hidden"]

    answer = await readable_answer({"results": [], "clusters": [low, high]}, read)

    assert [group["topic"] for group in answer["clusters"]] == ["high", "low"]
