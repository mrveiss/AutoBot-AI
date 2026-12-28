# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for _collect_outdated_node_ids — #9996.

Facet A: co-located self-node must be enumerated even when its code_status
         has not yet been updated by heartbeat.
Facet B: currency uses code_version != remote_commit (not code_status) so
         nodes that heartbeat hasn't re-evaluated yet are still included.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from testkit.fake_async_session import FakeAsyncSession

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_BACKEND_ROOT))

# The dev-host has a conflicting `multipart` package that breaks FastAPI's import
# of `starlette.formparsers`. Stub it out before anything imports FastAPI so
# that test collection can proceed. The starlette code path that needs
# python_multipart is never exercised in unit tests (we mock all I/O).
_MP_KEYS = ("multipart", "multipart.multipart")
_MP_SAVED = {_k: sys.modules[_k] for _k in _MP_KEYS if _k in sys.modules}
if "multipart" in sys.modules and not hasattr(sys.modules["multipart"], "multipart"):
    # Conflicting package — replace with an empty stub
    sys.modules.pop("multipart", None)
_mp_stub = types.ModuleType("multipart")
_mp_stub.multipart = types.ModuleType("multipart.multipart")  # type: ignore[attr-defined]
sys.modules.setdefault("multipart", _mp_stub)
sys.modules.setdefault("multipart.multipart", _mp_stub.multipart)  # type: ignore[attr-defined]

# When conftest.py stubs `models.schemas` as a MagicMock, FastAPI cannot build
# request/response fields from MagicMock schema types at router-decoration time
# (`Invalid args for response field`) and api.code_sync fails to import. Swap a
# benign `dict` in for every schema name api/code_sync.py imports from
# models.schemas, before importing it. No-op when models.schemas is the real
# module (#10023).
#
# The names are read straight from api/code_sync.py's `from models.schemas import
# (...)` block rather than hand-listed: a static list silently rots when a new
# schema lands (this is exactly how #11461 broke — the async drift job's
# DriftResolveJobResponse / ComponentSyncJobStatus were added without updating
# the list, so collection aborted). Deriving from the import block covers every
# schema code_sync annotates — request bodies AND response models — automatically.
import ast  # noqa: E402

_code_sync_src = (_BACKEND_ROOT / "api" / "code_sync.py").read_text(encoding="utf-8")
_SCHEMA_NAMES = tuple(
    sorted(
        alias.name
        for node in ast.walk(ast.parse(_code_sync_src))
        if isinstance(node, ast.ImportFrom) and node.module == "models.schemas"
        for alias in node.names
    )
)
_schemas_stub = sys.modules.get("models.schemas")
if isinstance(_schemas_stub, MagicMock):
    for _name in _SCHEMA_NAMES:
        setattr(_schemas_stub, _name, dict)

# The stub is needed only while api.code_sync imports; afterwards the module object is cached. Take the
# keys back out in the same try/finally and put back what was there, so nothing leaks past this file.
try:
    import api.code_sync  # noqa: E402, F401
finally:
    for _k in _MP_KEYS:
        sys.modules.pop(_k, None)
    sys.modules.update(_MP_SAVED)

from api.code_sync import (  # noqa: E402
    UpdateAllJob,
    UpdateAllStage,
    _collect_outdated_node_ids,
)
from models.database import CodeStatus  # noqa: E402

REMOTE_COMMIT = "deadbeef1234deadbeef1234"
SLM_IP = "10.0.1.10"
OTHER_IP = "10.0.1.20"


SELF_NODE_ID = "slm-node"


@pytest.fixture(autouse=True)
def enrollment(monkeypatch):
    """Stand-ins for the services.node_events helpers (stubbed in this unit env; the
    real-ORM behaviour has its own test, #21036).

    ``skip_ids`` are nodes whose enrollment state would skip them, unless exempt, like the
    real split_enrollment_failed(db, node_ids, exempt). ``exempt_calls`` records the exempt
    set the code under test passes. The self node is the first row of the second query, like the real helper.
    """
    state = types.SimpleNamespace(skip_ids=set(), exempt_calls=[])

    async def _split(_db, node_ids, exempt=()):
        exempt = set(exempt)
        state.exempt_calls.append(exempt)
        targets = [n for n in node_ids if n in exempt or n not in state.skip_ids]
        return targets, [n for n in node_ids if n not in targets]

    async def _self_node(db, _external_url):
        rows = (await db.execute(None)).scalars().all()
        return rows[0] if rows else None

    monkeypatch.setattr("api.code_sync.split_enrollment_failed", _split)
    monkeypatch.setattr("api.code_sync.get_slm_self_node", _self_node)
    return state


def _job() -> UpdateAllJob:
    return UpdateAllJob(
        job_id="test-job",
        status="running",
        created_at="2026-01-01T00:00:00+00:00",
        stages=[
            UpdateAllStage(name="github_fetch", status="success"),
            UpdateAllStage(name="code_source_pull", status="success"),
            UpdateAllStage(name="slm_self_update", status="running"),
            UpdateAllStage(name="fleet_nodes"),
        ],
    )


def _node(node_id: str, ip: str, code_version: str | None, code_status: str) -> Any:
    # SimpleNamespace, not models.database.Node: the real ORM model needs
    # autobot_shared on the path, which the conftest-stubbed unit env lacks.
    # The impl (#9996-B) keys off code_version, so code_status is documentation
    # only and never compared.
    return types.SimpleNamespace(
        node_id=node_id,
        hostname=f"host-{node_id}",
        ip_address=ip,
        code_version=code_version,
        code_status=code_status,
    )


def _db_service_mock(query_results: List[Any], slm_node: Any | None = None) -> Any:
    """Build a db_service mock that returns query_results for the version query
    and slm_node for the self-node lookup."""
    db_service_ref = MagicMock()

    # First call: version-comparison query; every later call: the self-node IP lookup.
    self_node_rows = [] if slm_node is None else [slm_node]
    ctx = FakeAsyncSession(results=[list(query_results), self_node_rows], default_result=self_node_rows)
    db_service_ref.session.return_value = ctx
    return db_service_ref


# ---------------------------------------------------------------------------
# Bug B: version comparison, not code_status
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_b_includes_node_with_old_version_but_up_to_date_status():
    """Nodes with code_version != remote_commit are outdated regardless of code_status.

    Regression for #9996-B: heartbeat hasn't fired since stage-1 updated
    slm_agent_latest_commit, so code_status still shows UP_TO_DATE.
    """
    stale_node = _node("worker-1", OTHER_IP, "oldsha123", CodeStatus.UP_TO_DATE.value)

    job = _job()
    with (
        patch("api.code_sync.settings") as mock_settings,
        patch("api.code_sync._compute_deps_changed", new=AsyncMock(return_value=False)),
    ):
        mock_settings.external_url = f"http://{SLM_IP}"
        db_svc = _db_service_mock(query_results=[stale_node], slm_node=None)
        result = await _collect_outdated_node_ids(job, REMOTE_COMMIT, db_svc)

    assert "worker-1" in result


@pytest.mark.asyncio
async def test_b_excludes_node_already_at_remote_commit():
    """Nodes at remote_commit are not reported as outdated.

    The version query returns an empty list (no rows differ from remote_commit),
    so the result must not contain worker-2.
    """
    # worker-2 is at remote_commit — the DB query (code_version != remote) excludes it
    # We pass an empty query_results to simulate that
    job = _job()
    with (
        patch("api.code_sync.settings") as mock_settings,
        patch("api.code_sync._compute_deps_changed", new=AsyncMock(return_value=False)),
    ):
        mock_settings.external_url = f"http://{SLM_IP}"
        db_svc = _db_service_mock(query_results=[], slm_node=None)
        result = await _collect_outdated_node_ids(job, REMOTE_COMMIT, db_svc)

    assert "worker-2" not in result


# ---------------------------------------------------------------------------
# Bug A: co-located self-node inclusion
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_self_node_included_when_not_in_version_query():
    """Self-node with UP_TO_DATE code_status but stale code_version is included.

    Regression for #9996-A: after stage-1 updates slm_agent_latest_commit,
    the heartbeat hasn't run yet so the SLM node row has code_status=UP_TO_DATE
    and code_version=<old_sha> — the version query returns it, and it must
    appear in the result.
    """
    # The self-node has a stale version — version query DOES return it
    self_node = _node("slm-node", SLM_IP, "oldsha456", CodeStatus.UP_TO_DATE.value)

    job = _job()
    with (
        patch("api.code_sync.settings") as mock_settings,
        patch("api.code_sync._compute_deps_changed", new=AsyncMock(return_value=False)),
    ):
        mock_settings.external_url = f"http://{SLM_IP}"
        # Version query returns self_node (old version); slm_node lookup also returns it
        db_svc = _db_service_mock(query_results=[self_node], slm_node=self_node)
        result = await _collect_outdated_node_ids(job, REMOTE_COMMIT, db_svc)

    assert "slm-node" in result


@pytest.mark.asyncio
async def test_a_self_node_added_when_code_version_is_none():
    """Self-node with no code_version recorded is added explicitly.

    Covers the case where the node was never synced — code_version IS NULL.
    The version query (code_version != remote_commit OR is NULL) captures it;
    the self-node fallback is a safety net for edge cases.
    """
    # Node has no code_version at all
    self_node = _node("slm-node-fresh", SLM_IP, None, CodeStatus.UNKNOWN.value)

    job = _job()
    with (
        patch("api.code_sync.settings") as mock_settings,
        patch("api.code_sync._compute_deps_changed", new=AsyncMock(return_value=False)),
    ):
        mock_settings.external_url = f"http://{SLM_IP}"
        # Version query includes self_node (NULL version); slm_node lookup same
        db_svc = _db_service_mock(query_results=[self_node], slm_node=self_node)
        result = await _collect_outdated_node_ids(job, REMOTE_COMMIT, db_svc)

    assert "slm-node-fresh" in result


@pytest.mark.asyncio
async def test_a_self_node_added_only_via_ip_match():
    """#9996-A regression guard: the self-node ABSENT from the version query is
    still added by the IP-match branch — the branch that actually fixed #9996.

    The other facet-A tests place the self-node in the version-query results
    too, so they pass even if the IP-append branch is removed; this one isolates
    that branch (version query returns only the worker).
    """
    worker = _node("worker-1", OTHER_IP, "oldsha", CodeStatus.UP_TO_DATE.value)
    self_node = _node("slm-node", SLM_IP, None, CodeStatus.UNKNOWN.value)

    job = _job()
    with (
        patch("api.code_sync.settings") as mock_settings,
        patch("api.code_sync._compute_deps_changed", new=AsyncMock(return_value=False)),
    ):
        mock_settings.external_url = f"http://{SLM_IP}"
        # Version query returns ONLY the worker; the self-node is reachable only
        # through the IP lookup.
        db_svc = _db_service_mock(query_results=[worker], slm_node=self_node)
        result = await _collect_outdated_node_ids(job, REMOTE_COMMIT, db_svc)

    assert "slm-node" in result, (
        "co-located self-node missing — #9996-A regression: self-node invisible "
        "to _collect_outdated_node_ids when not in the version-comparison set"
    )


@pytest.mark.asyncio
async def test_a_self_node_not_duplicated_when_already_in_version_list():
    """Self-node already captured by version query is NOT duplicated."""
    self_node = _node("slm-node", SLM_IP, "oldsha789", CodeStatus.OUTDATED.value)

    job = _job()
    with (
        patch("api.code_sync.settings") as mock_settings,
        patch("api.code_sync._compute_deps_changed", new=AsyncMock(return_value=False)),
    ):
        mock_settings.external_url = f"http://{SLM_IP}"
        db_svc = _db_service_mock(query_results=[self_node], slm_node=self_node)
        result = await _collect_outdated_node_ids(job, REMOTE_COMMIT, db_svc)

    assert result.count("slm-node") == 1


@pytest.mark.asyncio
async def test_a_and_b_mixed_fleet():
    """Full fleet: stale worker + current worker + stale self-node all handled correctly."""
    stale_worker = _node("worker-stale", OTHER_IP, "oldsha", CodeStatus.UP_TO_DATE.value)
    self_node = _node("slm-node", SLM_IP, "oldsha", CodeStatus.UP_TO_DATE.value)
    # current_worker at remote_commit is NOT returned by the version query

    job = _job()
    with (
        patch("api.code_sync.settings") as mock_settings,
        patch("api.code_sync._compute_deps_changed", new=AsyncMock(return_value=False)),
    ):
        mock_settings.external_url = f"http://{SLM_IP}"
        # Version query returns both stale nodes; self-node lookup returns self_node
        db_svc = _db_service_mock(query_results=[stale_worker, self_node], slm_node=self_node)
        result = await _collect_outdated_node_ids(job, REMOTE_COMMIT, db_svc)

    assert "worker-stale" in result
    assert "slm-node" in result
    assert result.count("slm-node") == 1


# ---------------------------------------------------------------------------
# #21036: enrollment skip, self-node exemption
# ---------------------------------------------------------------------------


async def _collect(query_results: List[Any], slm_node: Any | None = None):
    job = _job()
    with (
        patch("api.code_sync.settings") as mock_settings,
        patch("api.code_sync._compute_deps_changed", new=AsyncMock(return_value=False)),
    ):
        mock_settings.external_url = f"http://{SLM_IP}"
        db_svc = _db_service_mock(query_results=query_results, slm_node=slm_node)
        return job, await _collect_outdated_node_ids(job, REMOTE_COMMIT, db_svc)


@pytest.mark.asyncio
async def test_self_node_is_exempt_and_collected_despite_enrollment_skip(enrollment):
    """The self-node id is passed as exempt, so it is kept even when its state would skip it."""
    self_node = _node(SELF_NODE_ID, SLM_IP, "oldsha", CodeStatus.OUTDATED.value)
    worker = _node("worker-pending", OTHER_IP, "oldsha", CodeStatus.OUTDATED.value)
    enrollment.skip_ids = {SELF_NODE_ID, "worker-pending"}

    _job_, result = await _collect([worker, self_node], slm_node=self_node)

    assert enrollment.exempt_calls == [{SELF_NODE_ID}]
    assert SELF_NODE_ID in result
    assert "worker-pending" not in result


@pytest.mark.asyncio
async def test_never_heartbeated_node_is_collected():
    """A node that has never sent a heartbeat is not skipped (owner ruling, #21036)."""
    never = _node("worker-new", OTHER_IP, None, CodeStatus.UNKNOWN.value)
    never.last_heartbeat = None

    _job_, result = await _collect([never])

    assert "worker-new" in result


@pytest.mark.asyncio
async def test_enrollment_skipped_nodes_are_recorded_on_the_job(enrollment):
    worker = _node("worker-failed", OTHER_IP, "oldsha", CodeStatus.OUTDATED.value)
    enrollment.skip_ids = {"worker-failed"}

    job, result = await _collect([worker])

    assert result == []
    assert job.enrollment_skipped_nodes == ["worker-failed"]


# ---------------------------------------------------------------------------
# #21334: a failed collection is never reported as "nothing to update"
# ---------------------------------------------------------------------------


async def _collect_with_deps_error(exc: Exception):
    job = _job()
    worker = _node("worker-1", OTHER_IP, "oldsha", CodeStatus.OUTDATED.value)
    with (
        patch("api.code_sync.settings") as mock_settings,
        patch("api.code_sync._compute_deps_changed", new=AsyncMock(side_effect=exc)),
    ):
        mock_settings.external_url = f"http://{SLM_IP}"
        db_svc = _db_service_mock(query_results=[worker], slm_node=None)
        return job, await _collect_outdated_node_ids(job, REMOTE_COMMIT, db_svc)


@pytest.mark.asyncio
async def test_programming_error_propagates_instead_of_an_empty_list():
    """A TypeError in the collection must not become [] (which reads as "all current")."""
    with pytest.raises(TypeError):
        await _collect_with_deps_error(TypeError("object is not awaitable"))


@pytest.mark.asyncio
async def test_operational_error_fails_the_job_as_could_not_determine():
    from api.code_sync import _StageStatus

    job, result = await _collect_with_deps_error(OSError("disk"))

    assert result == []
    assert job.status == "failed"
    assert job.failure_reason.startswith("Could not determine outdated nodes")
    fleet = next(s for s in job.stages if s.name == "fleet_nodes")
    assert fleet.status == _StageStatus.FAILED
    assert fleet.message.startswith("Could not determine")


@pytest.mark.asyncio
async def test_db_session_error_stops_the_pipeline_before_any_stage_runs():
    """update-all halts on a DB error: no SLM update, no 'already current' verdict."""
    from sqlalchemy.exc import OperationalError

    import api.code_sync as cs

    db_svc = MagicMock()
    db_svc.session.side_effect = OperationalError("select", {}, Exception("db down"))
    job = _job()
    slm = AsyncMock(return_value=False)
    fleet = AsyncMock()
    with (
        patch.object(cs, "_run_github_stage", new=AsyncMock(return_value=REMOTE_COMMIT)),
        patch.object(cs, "_run_pull_stage", new=AsyncMock(return_value=REMOTE_COMMIT)),
        patch.object(cs, "_run_slm_stage", new=slm),
        patch.object(cs, "_run_fleet_stage_or_already_current", new=fleet),
    ):
        await cs._run_update_all_orchestration(job, db_svc)

    assert job.status == "failed"
    assert job.status not in ("already_current", "completed")
    slm.assert_not_awaited()
    fleet.assert_not_awaited()
