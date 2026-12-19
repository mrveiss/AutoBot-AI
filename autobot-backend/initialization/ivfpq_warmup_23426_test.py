# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: a failed engine build in the startup IVFPQ task is retried a bounded number of times, never tight."""

import asyncio
import sys
from types import ModuleType, SimpleNamespace

import pytest

from initialization import ivfpq_warmup


@pytest.fixture
def waits(monkeypatch):
    recorded = []

    async def fake_sleep(seconds):
        recorded.append(seconds)

    monkeypatch.setattr(ivfpq_warmup.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(ivfpq_warmup, "ATTEMPTS", 3)
    monkeypatch.setattr(ivfpq_warmup, "BACKOFF_S", 5)
    return recorded


def test_a_transient_failure_is_retried_with_a_doubling_wait_then_succeeds(monkeypatch, waits):
    outcomes = [RuntimeError("engine down"), RuntimeError("still down"), None]
    calls = []

    async def build_once():
        calls.append(1)
        outcome = outcomes.pop(0)
        if outcome is not None:
            raise outcome

    monkeypatch.setattr(ivfpq_warmup, "_build_once", build_once)
    asyncio.run(ivfpq_warmup._run_ivfpq_build())
    assert len(calls) == 3
    assert waits == [5, 10], "each wait doubles; the loop never spins without sleeping"


def test_the_last_failure_is_raised_after_the_bounded_attempts(monkeypatch, waits):
    calls = []

    async def build_once():
        calls.append(1)
        raise RuntimeError("engine down for good")

    monkeypatch.setattr(ivfpq_warmup, "_build_once", build_once)
    with pytest.raises(RuntimeError):
        asyncio.run(ivfpq_warmup._run_ivfpq_build())
    assert len(calls) == 3 and waits == [5, 10]


def test_a_first_try_success_never_sleeps(monkeypatch, waits):
    async def build_once():
        return None

    monkeypatch.setattr(ivfpq_warmup, "_build_once", build_once)
    asyncio.run(ivfpq_warmup._run_ivfpq_build())
    assert waits == []


def _fake_engine_modules(monkeypatch, builds):
    """Stand-ins for the engine and the faiss flag; ``builds`` is the per-attempt list of failed collections."""
    engine = SimpleNamespace(hybrid_search=SimpleNamespace(chromadb=object()))

    async def get_engine():
        return engine

    async def build_ivfpq_indexes(search):
        return builds.pop(0)

    for name, attrs in (
        ("npu_semantic_search", {"get_npu_search_engine": get_engine}),
        ("utils.gpu_vector_search", {"FAISS_AVAILABLE": True}),
        ("utils.ivfpq_startup", {"build_ivfpq_indexes": build_ivfpq_indexes}),
    ):
        module = ModuleType(name)
        module.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, module)


def test_a_collection_that_failed_on_attempt_one_is_retried_and_succeeds(monkeypatch, waits):
    builds = [["kb"], []]
    _fake_engine_modules(monkeypatch, builds)
    asyncio.run(ivfpq_warmup._run_ivfpq_build())
    assert builds == [] and waits == [5], "one retry after the first attempt reported a failed collection"


def test_collections_still_failing_after_every_attempt_raise_naming_them(monkeypatch, waits):
    _fake_engine_modules(monkeypatch, [["kb"], ["kb"], ["kb", "docs"]])
    with pytest.raises(RuntimeError, match="2 collection.*docs, kb"):
        asyncio.run(ivfpq_warmup._run_ivfpq_build())
    assert waits == [5, 10]
