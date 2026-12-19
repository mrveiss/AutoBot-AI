# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Issue #6916: regression tests for probe data-payload shapes.

These tests lock down the frontend-backend contract: the ``data`` dict
returned by each enriched health probe must contain the exact keys the
frontend reads from ``/api/system/health``.  Any future change to a probe
``data`` payload that would silently break the frontend must fail here first.

Probes under test
-----------------
* ``probe_batch_jobs``    (api/batch_jobs.py)
* ``probe_long_running``  (api/long_running_operations.py)

Import notes
------------
Both probe modules pull in heavy dependency chains that are not fully
available in the dev/CI venv.  A module-scoped fixture installs the blocking
stubs through ``testkit.probe_module_stubs`` for this file's tests only and
restores ``sys.modules`` afterwards, so nothing leaks into other files (#23287).
The actual I/O paths (redis client, operation manager) are monkeypatched per-test.
"""

import types
from enum import Enum
from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel

from testkit.probe_module_stubs import ProbeModuleStubs

# ---------------------------------------------------------------------------
# Enum stubs — must mirror the real enum values so FastAPI accepts them as
# valid Query parameter types (FastAPI rejects plain Pydantic models as Query
# params, but accepts str-enum subclasses just fine).
# ---------------------------------------------------------------------------


class BatchJobStatus(str, Enum):
    pending = "pending"
    running = "running"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"


class BatchJobType(str, Enum):
    # #14881: mirrors api/schemas_workflows.py exactly. It used to declare
    # ai_task and report -- neither of which exists in production, and neither
    # of which any test referenced -- while omitting file_conversion,
    # report_generation, backup and custom, which do. A stub of a module other
    # collectors import may be a SUBSET of production; it may never invent a
    # member, because a test exercising one asserts against a value the real
    # system cannot produce. Enforced by repo_tests/enum_hand_copy_guard_test.py.
    data_processing = "data_processing"
    file_conversion = "file_conversion"
    report_generation = "report_generation"
    backup = "backup"
    custom = "custom"


# ---------------------------------------------------------------------------
# Schema fallback (only used when api/schemas_workflows.py cannot be loaded)
# ---------------------------------------------------------------------------

_SCHEMA_NAMES = [
    "APIBatchRequest",
    "APIBatchResponse",
    "BatchChatInitResponse",
    "BatchJob",
    "BatchJobCreate",
    "BatchJobDeleteResponse",
    "BatchJobList",
    "BatchLoadResponse",
    "BatchLogEntry",
    "BatchSchedule",
    "BatchScheduleDeleteResponse",
    "BatchScheduleUpdate",
    "BatchStatusResponse",
    "BatchTemplate",
    "BatchTemplateDeleteResponse",
    # Names used by api/long_running_operations.py route decorators
    "CodebaseIndexingRequest",
    "KnowledgeBaseRequest",
    "LongRunningOperationCancelResponse",
    "LongRunningOperationListResponse",
    "LongRunningOperationMigrateResponse",
    "LongRunningOperationResumeResponse",
    "LongRunningOperationStatusResponse",
    "SecurityScanRequest",
    "TestSuiteRequest",
]


def _pydantic_model(name: str) -> type:
    """Create a minimal Pydantic BaseModel subclass that FastAPI accepts as response_model."""
    return type(name, (BaseModel,), {"__annotations__": {}})


def _schemas_workflows_fallback() -> types.ModuleType:
    """Minimal ``api.schemas_workflows`` stand-in: real str-enums for Query params, models otherwise."""
    sw = types.ModuleType("api.schemas_workflows")
    sw.__path__ = []  # type: ignore[attr-defined]
    sw.__package__ = "api"
    sw.BatchJobStatus = BatchJobStatus  # type: ignore[attr-defined]
    sw.BatchJobType = BatchJobType  # type: ignore[attr-defined]
    for name in _SCHEMA_NAMES:
        setattr(sw, name, _pydantic_model(name))
    shared = MagicMock()
    sw.__getattr__ = lambda attr: shared  # type: ignore[attr-defined]
    return sw


@pytest.fixture(scope="module", autouse=True)
def _scoped_probe_stubs():
    """Stubs live for this module's tests only; sys.modules is restored afterwards (#23287)."""
    with ProbeModuleStubs(schemas_fallback=_schemas_workflows_fallback):
        yield


# ---------------------------------------------------------------------------
# probe_batch_jobs — data contract
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_probe_batch_jobs_data_shape_redis_ok(monkeypatch):
    """Happy path: redis ping succeeds — data must carry both required keys."""

    async def _fake_redis(database):
        class _Stub:
            async def ping(self):
                return True

        return _Stub()

    import api.batch_jobs as _bj

    monkeypatch.setattr(_bj, "get_async_redis_client", _fake_redis)

    result = await _bj.probe_batch_jobs(None)

    assert result.data is not None
    assert "redis_connected" in result.data
    assert "service" in result.data


@pytest.mark.asyncio
async def test_probe_batch_jobs_data_shape_redis_ping_fails(monkeypatch):
    """redis ping raises — probe must still return both keys (degraded path)."""

    async def _fake_redis(database):
        class _Stub:
            async def ping(self):
                raise ConnectionError("redis down")

        return _Stub()

    import api.batch_jobs as _bj

    monkeypatch.setattr(_bj, "get_async_redis_client", _fake_redis)

    result = await _bj.probe_batch_jobs(None)

    assert result.data is not None
    assert "redis_connected" in result.data
    assert "service" in result.data
    assert result.data["redis_connected"] is False


@pytest.mark.asyncio
async def test_probe_batch_jobs_data_shape_client_none(monkeypatch):
    """redis client returns None — probe must still return both keys (down path)."""

    async def _fake_redis(database):
        return None

    import api.batch_jobs as _bj

    monkeypatch.setattr(_bj, "get_async_redis_client", _fake_redis)

    result = await _bj.probe_batch_jobs(None)

    assert result.data is not None
    assert "redis_connected" in result.data
    assert "service" in result.data
    assert result.data["redis_connected"] is False


@pytest.mark.asyncio
async def test_probe_batch_jobs_data_service_value(monkeypatch):
    """The ``service`` key must be the canonical identifier the frontend expects."""

    async def _fake_redis(database):
        class _Stub:
            async def ping(self):
                return True

        return _Stub()

    import api.batch_jobs as _bj

    monkeypatch.setattr(_bj, "get_async_redis_client", _fake_redis)

    result = await _bj.probe_batch_jobs(None)

    assert result.data["service"] == "batch_jobs_manager"


# ---------------------------------------------------------------------------
# probe_long_running — data contract
# ---------------------------------------------------------------------------

_LONG_RUNNING_REQUIRED_KEYS = {
    "active_operations",
    "total_operations",
    "redis_connected",
    "background_processor_running",
}


@pytest.mark.asyncio
async def test_probe_long_running_data_shape_operations_unavailable(monkeypatch):
    """When _OPERATIONS_AVAILABLE is False the probe returns zeros — but all
    four required keys must still be present in data."""
    import api.long_running_operations as _lro

    monkeypatch.setattr(_lro, "_OPERATIONS_AVAILABLE", False)

    result = await _lro.probe_long_running(None)

    assert result.data is not None
    for key in _LONG_RUNNING_REQUIRED_KEYS:
        assert key in result.data, f"Missing key: {key!r}"


@pytest.mark.asyncio
async def test_probe_long_running_data_shape_operations_available(monkeypatch):
    """When _OPERATIONS_AVAILABLE is True and a minimal manager stub is provided
    the probe must return all four required keys."""
    import api.long_running_operations as _lro

    class _FakeStatus:
        RUNNING = "running"

    class _FakeManager:
        redis_client = object()  # non-None → redis_connected True

        def get_all_operations(self):
            return []

        def is_background_processor_running(self):
            return True

    monkeypatch.setattr(_lro, "_OPERATIONS_AVAILABLE", True)
    monkeypatch.setattr(_lro, "operation_integration_manager", _FakeManager())
    monkeypatch.setattr(_lro, "OperationStatus", _FakeStatus)

    result = await _lro.probe_long_running(None)

    assert result.data is not None
    for key in _LONG_RUNNING_REQUIRED_KEYS:
        assert key in result.data, f"Missing key: {key!r}"


@pytest.mark.asyncio
async def test_probe_long_running_data_counts_active_operations(monkeypatch):
    """active_operations must count only RUNNING operations; values are accurate."""
    import api.long_running_operations as _lro

    class _FakeStatus:
        RUNNING = "running"

    class _Op:
        def __init__(self, status):
            self.status = status

    class _FakeManager:
        redis_client = None  # None → redis_connected False

        def get_all_operations(self):
            return [
                _Op(_FakeStatus.RUNNING),
                _Op("completed"),
                _Op(_FakeStatus.RUNNING),
            ]

        def is_background_processor_running(self):
            return False

    monkeypatch.setattr(_lro, "_OPERATIONS_AVAILABLE", True)
    monkeypatch.setattr(_lro, "operation_integration_manager", _FakeManager())
    monkeypatch.setattr(_lro, "OperationStatus", _FakeStatus)

    result = await _lro.probe_long_running(None)

    assert result.data["active_operations"] == 2
    assert result.data["total_operations"] == 3
    assert result.data["redis_connected"] is False
    assert result.data["background_processor_running"] is False
