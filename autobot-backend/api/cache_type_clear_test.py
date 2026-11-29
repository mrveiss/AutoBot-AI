# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The per-type cache clear reaches each canonical cache and never reports a clear it did not do (#19801)."""

import asyncio

import pytest
from fastapi import HTTPException

from api import cache_management, cache_type_clear
from auth_middleware import check_admin_permission, get_current_user
from config.registry import ConfigRegistry

_ADMIN = {"username": "ops-admin"}
_AUDITED: list = []


async def _record_audit(**entry):
    _AUDITED.append(entry)
    return True


@pytest.fixture(autouse=True)
def audit(monkeypatch):
    _AUDITED.clear()
    monkeypatch.setattr(cache_type_clear, "audit_log", _record_audit)


def _clear(cache_type: str) -> dict:
    return asyncio.run(cache_management.clear_cache_type(cache_type, admin_check=True, current_user=_ADMIN))


def test_llm_clears_through_the_llm_response_cache(monkeypatch):
    class _Cache:
        async def clear_all(self):
            return {"l1_cleared": 3, "l2_cleared": 5}

    monkeypatch.setattr("llm_shared.cache.get_llm_cache", lambda: _Cache())
    response = _clear("llm")
    assert (response["status"], response["cleared"]) == ("success", {"l1_cleared": 3, "l2_cleared": 5})
    assert (_AUDITED[-1]["user_id"], _AUDITED[-1]["resource"], _AUDITED[-1]["result"]) == (
        "ops-admin",
        "backend-cache:llm",
        "success",
    )


def test_knowledge_replaces_the_retrieval_epoch(monkeypatch):
    reasons = []

    async def invalidate(reason):
        reasons.append(reason)
        return True

    monkeypatch.setattr("knowledge.retrieval_invalidation.invalidate_retrieval_caches", invalidate)
    assert _clear("knowledge")["cleared"] == {"retrieval_epoch_replaced": 1}
    assert reasons == ["admin_cache_clear"]


def test_a_rejected_epoch_bump_is_a_503_and_an_audited_failure_not_a_success(monkeypatch):
    async def invalidate(reason):
        return False

    monkeypatch.setattr("knowledge.retrieval_invalidation.invalidate_retrieval_caches", invalidate)
    with pytest.raises(HTTPException) as raised:
        _clear("knowledge")
    assert raised.value.status_code == 503
    assert _AUDITED[-1]["result"] == "failure"


def test_config_drops_the_registry_cache_and_counts_it():
    ConfigRegistry._cache.clear()
    ConfigRegistry._cache.update({"a.b": 1, "c.d": 2})
    assert _clear("config")["cleared"] == {"config_entries_cleared": 2}
    assert ConfigRegistry._cache == {}


def test_an_unknown_type_is_a_400_listing_the_valid_types_and_audits_nothing():
    with pytest.raises(HTTPException) as raised:
        _clear("bogus")
    assert raised.value.status_code == 400
    assert all(t in raised.value.detail for t in ("knowledge", "llm", "config"))
    assert _AUDITED == []


def test_every_type_has_a_clearer():
    assert set(cache_type_clear.clearable_cache_types()) == {"knowledge", "llm", "config"}


def test_the_route_requires_an_admin_and_an_authenticated_user():
    route = next(r for r in cache_management.router.routes if r.path == "/clear/{cache_type}")
    deps = {d.call for d in route.dependant.dependencies}
    assert {check_admin_permission, get_current_user} <= deps
