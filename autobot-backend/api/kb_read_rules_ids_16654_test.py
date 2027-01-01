# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Vectorization status, jobs and organisation statistics follow the same read rules as search (#16654)."""

from __future__ import annotations

import json
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from knowledge.ownership import KnowledgeOwnership
from knowledge.vectorization_jobs import new_job, record_job
from testkit.fake_redis_pipeline import FakePipeline
from testkit.progress_store import use_fake_progress_store

U1 = {"user_id": "u1", "role": "user", "org_id": "org-1"}
U2 = {"user_id": "u2", "role": "user", "org_id": "org-1"}
ADMIN = {"user_id": "a1", "role": "admin", "org_id": "org-1"}
FACTS = {
    "f1": {"metadata": {"owner_id": "u1", "visibility": "private"}},
    "f2": {"metadata": {"owner_id": "u2", "visibility": "private"}},
}
CASES = [(U1, ["f1"]), (U2, ["f2"]), (ADMIN, ["f1", "f2"])]


@pytest.fixture(autouse=True)
def progress_store(monkeypatch):
    return use_fake_progress_store(monkeypatch)


async def _record_failed_jobs() -> None:
    """One failed job of each fact, ids "1" and "2"."""
    for n in (1, 2):
        await record_job({**new_job(str(n), f"f{n}"), "status": "failed"})


def _fact_client() -> MagicMock:
    """A client that holds the metadata of FACTS, read in a pipeline as the ownership manager does."""
    metadata = {f"fact:{key}": json.dumps(fact["metadata"]) for key, fact in FACTS.items()}
    client = MagicMock()
    client.hget = MagicMock(side_effect=lambda key, _field: metadata.get(key))
    client.pipeline = MagicMock(side_effect=lambda **options: FakePipeline(client, **options))
    return client


def _kb(store: dict) -> MagicMock:
    kb = MagicMock(embedding_dimensions=3)
    kb.ownership_manager = KnowledgeOwnership(redis_client=_fact_client())
    kb.redis_client.get = MagicMock(side_effect=store.get)
    kb.redis_client.setex = MagicMock(side_effect=lambda key, _ttl, value: store.__setitem__(key, value))
    return kb


@contextmanager
def _vectorization(store: dict):
    from api import knowledge_vectorization as mod

    with (
        patch.object(mod, "get_or_create_knowledge_base", AsyncMock(return_value=_kb(store))),
        patch.object(mod, "vectorized_ids", AsyncMock(return_value={"f1", "f2"})),
    ):
        yield mod


def _vectorized(answer: dict) -> list:
    return sorted(fact_id for fact_id, status in answer["statuses"].items() if status["vectorized"])


@pytest.mark.asyncio
async def test_a_cached_status_of_one_reader_is_not_served_to_another():
    store: dict = {}
    asked = ["f1", "f1", "f2", "unknown"]
    with _vectorization(store) as mod:
        for cached in (False, True):  # the second round is answered from the cache
            for user, facts in CASES:
                answer = await mod.check_vectorization_status_batch({"fact_ids": asked}, MagicMock(), user)

                assert answer["cached"] is cached
                assert _vectorized(answer) == facts
                assert set(answer["statuses"]) == set(asked)
                assert answer["summary"]["total_checked"] == len(asked)
                assert answer["summary"]["vectorized"] == sum(fact_id in facts for fact_id in asked)


@pytest.mark.asyncio
async def test_a_cached_status_without_dimensions_does_not_answer_a_request_for_them():
    store: dict = {}
    with _vectorization(store) as mod:
        for dimensions in (False, True):
            body = {"fact_ids": ["f1"], "include_dimensions": dimensions}
            answer = await mod.check_vectorization_status_batch(body, MagicMock(), U1)
            assert answer["cached"] is False
            assert ("dimensions" in answer["statuses"]["f1"]) is dimensions


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "facts"), CASES)
async def test_failed_jobs_are_those_of_readable_facts(user, facts):
    await _record_failed_jobs()
    with _vectorization({}) as mod:
        answer = await mod.get_failed_vectorization_jobs(MagicMock(), user)

    assert [job["fact_id"] for job in answer["failed_jobs"]] == facts
    assert answer["total_failed"] == len(facts)


@pytest.mark.asyncio
async def test_an_unreadable_job_answers_like_an_unknown_one():
    await _record_failed_jobs()
    with _vectorization({}) as mod:
        assert (await mod.get_vectorization_job_status("1", MagicMock(), U1))["job"]["fact_id"] == "f1"
        assert (await mod.get_vectorization_job_status("1", MagicMock(), ADMIN))["job"]["fact_id"] == "f1"
        for job_id in ("1", "9"):
            with pytest.raises(HTTPException) as err:
                await mod.get_vectorization_job_status(job_id, MagicMock(), U2)
            assert (err.value.status_code, err.value.detail) == (404, f"Vectorization job {job_id} not found")


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "facts"), CASES)
async def test_organisation_statistics_count_readable_facts(user, facts):
    from api import knowledge_organization as mod

    kb = _kb({})
    kb.ownership_manager.get_organization_facts = AsyncMock(return_value=["f1", "f2", "gone"])
    stored = {f"fact:{key}": {"content": "c", "metadata": json.dumps(f["metadata"])} for key, f in FACTS.items()}
    kb.redis.return_value.hgetall = AsyncMock(side_effect=stored.get)
    with patch.object(mod, "get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        answer = await mod.get_organization_knowledge_stats(MagicMock(), user)

    assert answer.total_facts == len(facts)
    assert answer.user_count == len(facts)
    assert sorted((top["user_id"], top["count"]) for top in answer.top_contributors) == [
        (FACTS[key]["metadata"]["owner_id"], 1) for key in facts
    ]
