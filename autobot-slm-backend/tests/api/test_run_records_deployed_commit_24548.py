# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#24548: after a run, the SLM records the commit that run deployed, and the status that follows from it."""

import asyncio
import contextlib
import importlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _code_sync_import import import_code_sync  # noqa: E402
from _real_orm_import import build_real_modules, real_modules_swapped  # noqa: E402

code_sync = import_code_sync()
prp = importlib.import_module("services.pending_role_provisioning")
_REAL = build_real_modules(("models.database", "services.code_status"))
_LATEST, _OLDER, _MOVED = "a" * 40, "b" * 40, "c" * 40


def _node():
    return SimpleNamespace(code_version=_LATEST, code_status="up_to_date")


def _db(*rows):
    results = []
    for row in rows:
        result = MagicMock()
        result.scalar_one_or_none.return_value = row
        results.append(result)
    return MagicMock(execute=AsyncMock(side_effect=results), commit=AsyncMock(), refresh=AsyncMock())


def _service(db):
    @contextlib.asynccontextmanager
    async def _session():
        yield db

    return SimpleNamespace(session=_session)


def _moved_head():
    return MagicMock(get_local_commit=AsyncMock(return_value=_MOVED))


def _run(make_coro, db):
    """Run one of the three writers; HEAD has moved on, and the latest commit is not the one rolled back to."""
    tracker = _moved_head()
    real = {"services.code_status": _REAL["services.code_status"]}
    database = {"services.database": SimpleNamespace(db_service=_service(db))}
    with (
        real_modules_swapped(_REAL),
        patch.dict(sys.modules, real | database),
        patch.object(code_sync, "select", MagicMock()),
        patch.object(code_sync, "get_git_tracker", return_value=tracker),
        patch.object(code_sync, "_write_slm_deployed_commit_marker", AsyncMock()),
    ):
        asyncio.run(make_coro())
    tracker.get_local_commit.assert_not_awaited()


_LATEST_ROW = SimpleNamespace(value=_LATEST)


def test_a_single_node_sync_of_a_rollback_leaves_it_outdated_at_the_deployed_commit() -> None:
    node, db = _node(), _db(_LATEST_ROW)
    _run(lambda: code_sync._update_node_version_after_sync(db, node, "n1", _OLDER), db)
    assert (node.code_version, node.code_status) == (_OLDER, "outdated")
    db.refresh.assert_awaited_once_with(node)


def test_a_fleet_run_of_a_rollback_leaves_it_outdated_at_the_deployed_commit() -> None:
    node = _node()
    db = _db(node, _LATEST_ROW)
    _run(lambda: code_sync._update_fleet_node_version("n1", _OLDER), db)
    assert (node.code_version, node.code_status) == (_OLDER, "outdated")


def test_the_self_sync_of_an_earlier_commit_leaves_it_outdated() -> None:
    node = _node()
    db = _db(node, _LATEST_ROW)
    _run(lambda: code_sync._mark_slm_node_up_to_date(_service(db), "n1", _OLDER), db)
    assert (node.code_version, node.code_status) == (_OLDER, "outdated")


def test_a_failed_service_keeps_its_status_on_the_same_commit() -> None:
    node = SimpleNamespace(code_version=_LATEST, code_status="code_current_service_failed")
    db = _db(node, _LATEST_ROW)
    _run(lambda: code_sync._update_fleet_node_version("n1", _LATEST), db)
    assert node.code_status == "code_current_service_failed"


@pytest.mark.parametrize("deployed", (_OLDER, None))
def test_the_fleet_job_passes_on_the_commit_its_run_reports(deployed) -> None:
    result = {"success": True, "output": "", "deployed_commit": deployed}
    node_state = SimpleNamespace(node_id="n1")
    with (
        patch.object(code_sync, "run_update_all_nodes", AsyncMock(return_value=result)),
        patch.object(code_sync, "summarize_playbook_failure", MagicMock(return_value="")),
        patch.object(code_sync, "_update_fleet_node_version", AsyncMock()) as update,
    ):
        asyncio.run(code_sync._sync_single_node(MagicMock(), node_state, True))
    update.assert_awaited_once_with("n1", deployed)


@pytest.mark.parametrize("deployed", (_OLDER, None))
def test_the_update_all_fleet_stage_passes_on_the_commit_its_run_reports(deployed) -> None:
    result = {"success": True, "output": "", "deployed_commit": deployed}
    job = SimpleNamespace(completed_fleet_nodes=0)
    with (
        patch.object(code_sync, "_stage_log", MagicMock()),
        patch.object(code_sync, "_update_fleet_node_version", AsyncMock()) as update,
    ):
        asyncio.run(code_sync._record_fleet_node_outcome(MagicMock(), "n1", job, MagicMock(), False, result))
    update.assert_awaited_once_with("n1", deployed)


def test_a_single_node_sync_passes_on_the_commit_its_run_reports() -> None:
    result = {"success": True, "output": "", "deployed_commit": _OLDER}
    node, db = SimpleNamespace(node_id="n1"), MagicMock()
    with (
        patch.object(code_sync, "run_update_all_nodes", AsyncMock(return_value=result)),
        patch.object(code_sync, "_update_node_version_after_sync", AsyncMock()) as update,
    ):
        request = SimpleNamespace(restart=True)
        asyncio.run(code_sync._execute_node_playbook(MagicMock(), node, "n1", request, None, db))
    update.assert_awaited_once_with(db, node, "n1", _OLDER)


def test_provisioning_around_the_run_keeps_the_deployed_commit(monkeypatch) -> None:
    async def _provisioned(_node_id, **_kwargs):
        return "provisioned newly assigned role(s) vnc"

    result = {"success": True, "output": "ran", "deployed_commit": _OLDER}
    executor = SimpleNamespace(execute_playbook=AsyncMock(return_value=result))
    monkeypatch.setattr(prp, "provision_pending_roles", _provisioned)
    answer = asyncio.run(prp.run_update_all_nodes(executor, "n1", ["localhost", "n1"], True))
    assert answer["output"] != "ran"  # the messages were added to the run's result
    assert answer["deployed_commit"] == _OLDER


@pytest.mark.parametrize("is_local", (True, False))
def test_the_self_sync_reads_the_head_of_the_checkout_it_copies(is_local) -> None:
    local, remote = AsyncMock(return_value=_OLDER), AsyncMock(return_value=_MOVED)
    status = _REAL["services.code_status"]
    with patch("services.code_tree_lock.head_commit", local):
        commit = asyncio.run(status.copied_source_commit(remote, ("198.51.100.7", "svc", "/src"), is_local))
    if is_local:
        assert commit == _OLDER
        local.assert_awaited_once_with(Path("/src"))
        remote.assert_not_awaited()
    else:
        assert commit == _MOVED
        remote.assert_awaited_once_with("198.51.100.7", "svc", "/src")
        local.assert_not_awaited()


@pytest.mark.parametrize("is_local, unread", ((True, ""), (False, None)))
def test_an_unreadable_source_head_records_nothing_and_warns(is_local, unread, caplog) -> None:
    status = _REAL["services.code_status"]
    read = AsyncMock(return_value=unread)
    with patch("services.code_tree_lock.head_commit", read):
        assert asyncio.run(status.copied_source_commit(read, ("198.51.100.7", "svc", "/src"), is_local)) is None
    assert "could not be read" in caplog.text

    node = _node()
    db = _db(node)
    _run(lambda: code_sync._mark_slm_node_up_to_date(_service(db), "n1", None), db)
    assert (node.code_version, node.code_status) == (_LATEST, "up_to_date")
    db.execute.assert_not_awaited()
