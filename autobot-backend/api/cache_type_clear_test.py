# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The per-type cache clear reaches each canonical cache and never reports a clear it did not do (#19801)."""

import asyncio
import importlib.util
from pathlib import Path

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
    yield
    ConfigRegistry.clear_cache()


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


def _epoch_client(monkeypatch, accepts: bool) -> list:
    """The registry's async client over a Redis that holds only ``a.b``; returns the keys it was asked to SET."""
    written: list = []

    class _Client:
        async def set(self, key, value):
            if not accepts:
                raise ConnectionError("read only")
            written.append(key)

        async def get(self, key):
            return "fresh" if key == "autobot:config:a.b" else None

    async def client(cls):
        return _Client()

    monkeypatch.setattr(ConfigRegistry, "_aget_redis", classmethod(client))
    return written


def test_config_drops_the_registry_cache_counts_it_and_tells_the_other_processes(monkeypatch):
    written = _epoch_client(monkeypatch, accepts=True)
    ConfigRegistry._cache.clear()
    ConfigRegistry._cache.update({"a.b": 1, "c.d": 2})
    assert _clear("config")["cleared"] == {"config_entries_cleared": 2}
    assert ConfigRegistry._cache == {"a.b": "fresh"}, "the old values are gone; what Redis still holds is read again"
    assert written == ["autobot:config:_registry.epoch"]


def test_a_config_clear_that_reached_only_this_process_is_a_503_and_an_audited_failure(monkeypatch):
    _epoch_client(monkeypatch, accepts=False)
    ConfigRegistry._cache.update({"a.b": 1})
    with pytest.raises(HTTPException) as raised:
        _clear("config")
    assert raised.value.status_code == 503 and "Only the serving API process" in raised.value.detail
    assert _AUDITED[-1]["result"] == "failure"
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


def test_warmup_requires_an_admin():
    route = next(r for r in cache_management.router.routes if r.path == "/warmup")
    assert check_admin_permission in {d.call for d in route.dependant.dependencies}


def test_a_failed_l2_clear_is_a_503_and_an_audited_failure_never_a_success(monkeypatch):
    class _Cache:
        async def clear_all(self):
            raise ConnectionError("redis down")

    monkeypatch.setattr("llm_shared.cache.get_llm_cache", lambda: _Cache())
    with pytest.raises(HTTPException) as raised:
        _clear("llm")
    assert raised.value.status_code == 503
    assert (_AUDITED[-1]["result"], _AUDITED[-1]["resource"]) == ("failure", "backend-cache:llm")


def _real_llm_cache_module():
    """Load llm_shared/cache.py from disk: conftest stubs ``llm_shared.cache`` with a MagicMock class."""
    path = Path(__file__).resolve().parent.parent / "llm_shared" / "cache.py"
    spec = importlib.util.spec_from_file_location("llm_shared_cache_real_19801", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _llm_cache_with_redis(monkeypatch, client):
    llm_cache = _real_llm_cache_module()

    async def get_client(database):
        return client

    monkeypatch.setattr(llm_cache, "get_async_redis_client", get_client)
    return llm_cache.LLMResponseCache(memory_cache_max_size=2, redis_ttl=1)


def test_clear_l2_raises_when_redis_fails_and_when_it_is_unavailable(monkeypatch):
    class _Broken:
        def scan_iter(self, match):
            raise ConnectionError("redis down")

    with pytest.raises(ConnectionError):
        asyncio.run(_llm_cache_with_redis(monkeypatch, _Broken()).clear_l2())
    with pytest.raises(RuntimeError):
        asyncio.run(_llm_cache_with_redis(monkeypatch, None).clear_l2())


def test_clear_l2_returns_the_deleted_count_and_zero_for_an_empty_cache(monkeypatch):
    class _Redis:
        def __init__(self, keys):
            self.keys = keys

        async def scan_iter(self, match):
            for key in self.keys:
                yield key

        async def delete(self, *keys):
            return len(keys)

    assert asyncio.run(_llm_cache_with_redis(monkeypatch, _Redis(["a", "b"])).clear_l2()) == 2
    assert asyncio.run(_llm_cache_with_redis(monkeypatch, _Redis([])).clear_l2()) == 0


def test_the_config_clear_states_the_scope_it_covers(monkeypatch):
    _epoch_client(monkeypatch, accepts=True)
    message = _clear("config")["message"]
    assert "every other API and worker process within about 5 seconds" in message and "#" not in message
    assert cache_type_clear.clear_message("llm") == "Cleared llm cache"


def test_stats_report_the_real_llm_cache_state(monkeypatch):
    class _Cache:
        def get_stats(self):
            return {"size": 4, "max_size": 100, "hit_rate": 0.5}

    monkeypatch.setattr("llm_shared.cache.get_llm_cache", lambda: _Cache())
    assert cache_type_clear.llm_cache_status() == {"active": True, "l1_size": 4, "l1_max_size": 100, "hit_rate": 0.5}

    def broken():
        raise RuntimeError("no cache")

    monkeypatch.setattr("llm_shared.cache.get_llm_cache", broken)
    assert cache_type_clear.llm_cache_status() == {"active": False}


def _warmup(monkeypatch, outcomes):
    async def warm(data_type, force_refresh=False):
        return outcomes[data_type]

    monkeypatch.setattr(cache_management, "_warm_data_type", warm)
    return asyncio.run(cache_management.warmup_caches())


def test_warmup_reports_what_was_really_warmed_and_never_simulates(monkeypatch):
    ok = {"templates": True, "system_status": False, "project_status": True}
    response = _warmup(monkeypatch, ok)
    assert response["status"] == "partial"
    assert {w["cache_type"]: w["status"] for w in response["warmed_caches"]} == {
        "templates": "warmed",
        "system_status": "failed",
        "project_status": "warmed",
    }
    assert "simulated" not in str(response)
    assert _warmup(monkeypatch, dict.fromkeys(ok, True))["status"] == "success"


def test_warmup_where_nothing_warmed_is_a_503(monkeypatch):
    with pytest.raises(HTTPException) as raised:
        _warmup(monkeypatch, {"templates": False, "system_status": False, "project_status": False})
    assert raised.value.status_code == 503


def _stub_llm_clear(monkeypatch, calls):
    class _Cache:
        async def clear_all(self):
            calls.append("clear")
            return {"l1_cleared": 1, "l2_cleared": 1}

    monkeypatch.setattr("llm_shared.cache.get_llm_cache", lambda: _Cache())


def _audit_failing_on(monkeypatch, phase, calls):
    async def audit(**entry):
        calls.append(entry["details"]["phase"])
        return entry["details"]["phase"] != phase

    monkeypatch.setattr(cache_type_clear, "audit_log", audit)


def test_the_clear_is_audited_durably_intent_first_then_outcome(monkeypatch):
    calls = []
    _stub_llm_clear(monkeypatch, calls)
    _clear("llm")
    assert [e["details"]["phase"] for e in _AUDITED] == ["intent", "completion"]
    assert [e["result"] for e in _AUDITED] == ["attempted", "success"]  # nothing is claimed done before it is
    assert all(e["durable"] is True for e in _AUDITED)


def test_an_uncommitted_intent_row_means_no_clear_and_a_503(monkeypatch):
    calls = []
    _stub_llm_clear(monkeypatch, calls)
    _audit_failing_on(monkeypatch, "intent", calls)
    with pytest.raises(HTTPException) as raised:
        _clear("llm")
    assert raised.value.status_code == 503
    assert calls == ["intent"]


def test_an_uncommitted_outcome_row_is_never_a_plain_success(monkeypatch):
    calls = []
    _stub_llm_clear(monkeypatch, calls)
    _audit_failing_on(monkeypatch, "completion", calls)
    with pytest.raises(HTTPException) as raised:
        _clear("llm")
    assert raised.value.status_code == 500
    assert "WAS cleared" in raised.value.detail and "not recorded" in raised.value.detail
    assert calls == ["intent", "clear", "completion"]


def test_a_failed_clear_with_a_lost_failure_row_still_raises_the_clear_error(monkeypatch):
    calls = []
    _audit_failing_on(monkeypatch, "completion", calls)

    async def invalidate(reason):
        return False

    monkeypatch.setattr("knowledge.retrieval_invalidation.invalidate_retrieval_caches", invalidate)
    with pytest.raises(HTTPException) as raised:
        _clear("knowledge")
    assert raised.value.status_code == 503 and "Retrieval caches" in raised.value.detail


def test_a_templates_warmup_with_a_failed_write_is_not_warmed(monkeypatch):
    import sys
    import types

    class _Template:
        id = "t1"

        def to_summary_dict(self):
            return {"id": "t1"}

        def to_detail_dict(self):
            return {"id": "t1", "steps": []}

    manager = types.SimpleNamespace(list_templates=lambda: [_Template()], get_template=lambda _id: _Template())
    monkeypatch.setitem(sys.modules, "workflow_templates", types.SimpleNamespace(workflow_template_manager=manager))
    results = {"list:all": True, "detail:t1": True}

    async def write(data_type, key, data, **kwargs):
        return results[key]

    monkeypatch.setattr(cache_management.advanced_cache, "set", write)
    assert asyncio.run(cache_management._warm_templates_cache()) is True
    results["detail:t1"] = False
    assert asyncio.run(cache_management._warm_templates_cache()) is False
    results.update({"list:all": False, "detail:t1": True})
    assert asyncio.run(cache_management._warm_templates_cache()) is False


def _shim_module(monkeypatch, name, **attrs):
    import sys
    import types

    monkeypatch.setitem(sys.modules, name, types.SimpleNamespace(**attrs))


def _record_writes(monkeypatch, outcomes):
    calls = []

    async def write(data_type, key, data, **kwargs):
        calls.append(key)
        return outcomes[len(calls) - 1]

    monkeypatch.setattr(cache_management.advanced_cache, "set", write)
    return calls


def test_a_system_status_warmup_with_a_failed_write_is_not_warmed(monkeypatch):
    async def status():
        return {"status": "ok"}

    tester = type("ConnectionTester", (), {})
    tester.get_fast_health_status = staticmethod(status)
    tester.get_comprehensive_health_status = staticmethod(status)
    _shim_module(monkeypatch, "utils.connection_utils", ConnectionTester=tester)
    calls = _record_writes(monkeypatch, [True, False])
    assert asyncio.run(cache_management._warm_system_status_cache()) is False
    assert len(calls) == 2
    _record_writes(monkeypatch, [True, True])
    assert asyncio.run(cache_management._warm_system_status_cache()) is True


def test_a_project_status_warmup_attempts_both_writes_and_reports_a_failure(monkeypatch):
    manager = type("Manager", (), {"get_project_status": lambda self, use_cache=True: {"ok": use_cache}})()
    _shim_module(monkeypatch, "project_state_manager", get_project_state_manager=lambda: manager)
    calls = _record_writes(monkeypatch, [True, False])
    assert asyncio.run(cache_management._warm_project_status_cache()) is False
    assert len(calls) == 2
    _record_writes(monkeypatch, [True, True])
    assert asyncio.run(cache_management._warm_project_status_cache()) is True
