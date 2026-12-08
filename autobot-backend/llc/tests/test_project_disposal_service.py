# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Disposal cascade: work-items→sprints→project→linked non-shared source (#11129 P2).

Patch strategy: project_disposal lazy-imports get_source / delete_source_and_cleanup
inside _dispose_source. The llc/tests/conftest.py ``_shield_codebase_analytics_package``
hook registers a package stub whose __path__ points at the real directory, so
``patch("api.codebase_analytics.source_storage.get_source")`` loads the REAL submodule
(without running the heavy __init__.py) and auto-restores at the end of each ``with`` —
no module-level sys.modules surgery, so nothing leaks into sibling analytics suites.
"""

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from llc.services.after_commit import after_commit_tasks
from llc.services.project_disposal import commit_and_drain, dispose


async def _settle_after_commit() -> None:
    """Await the after-commit tasks ``defer_until_commit`` started (#22587)."""
    await asyncio.gather(*list(after_commit_tasks))


def _project(code_source_id=None):
    return SimpleNamespace(id=uuid.uuid4(), company_id=uuid.uuid4(), code_source_id=code_source_id)


@pytest.mark.asyncio
async def test_dispose_deletes_children_then_project_and_source():
    project = _project(code_source_id="src-1")
    session = AsyncMock()
    # #13920: dispose() now SELECTs the child work-item and sprint ids before
    # deleting them, so their KB collections can be dropped. A bare AsyncMock
    # makes result.scalars() a coroutine; shape the result so `.scalars().all()`
    # returns a real (empty) list.
    _result = MagicMock()
    _result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=_result)
    non_shared_source = SimpleNamespace(id="src-1", shared_with=[])
    with (
        patch("api.codebase_analytics.source_storage.get_source", AsyncMock(return_value=non_shared_source)),
        patch(
            "api.codebase_analytics.source_service.delete_source_and_cleanup", AsyncMock(return_value=True)
        ) as del_src,
    ):
        await dispose(project, session)
        await _settle_after_commit()
    del_src.assert_awaited_once_with("src-1")
    # Exactly three bulk-delete statements: work-items, sprints, then project.
    # 3 deletes + the 2 id SELECTs added by #13920
    assert session.execute.await_count == 5


@pytest.mark.asyncio
async def test_dispose_keeps_shared_source():
    project = _project(code_source_id="src-2")
    session = AsyncMock()
    # #13920: dispose() now SELECTs the child work-item and sprint ids before
    # deleting them, so their KB collections can be dropped. A bare AsyncMock
    # makes result.scalars() a coroutine; shape the result so `.scalars().all()`
    # returns a real (empty) list.
    _result = MagicMock()
    _result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=_result)
    shared = SimpleNamespace(id="src-2", shared_with=["someone-else"])
    with (
        patch("api.codebase_analytics.source_storage.get_source", AsyncMock(return_value=shared)),
        patch("api.codebase_analytics.source_service.delete_source_and_cleanup", AsyncMock()) as del_src,
    ):
        await dispose(project, session)
        await _settle_after_commit()
    del_src.assert_not_awaited()


@pytest.mark.asyncio
async def test_dispose_no_source_is_noop_on_source():
    project = _project(code_source_id=None)
    session = AsyncMock()
    # #13920: dispose() now SELECTs the child work-item and sprint ids before
    # deleting them, so their KB collections can be dropped. A bare AsyncMock
    # makes result.scalars() a coroutine; shape the result so `.scalars().all()`
    # returns a real (empty) list.
    _result = MagicMock()
    _result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=_result)
    with patch("api.codebase_analytics.source_service.delete_source_and_cleanup", AsyncMock()) as del_src:
        await dispose(project, session)
        await _settle_after_commit()
    del_src.assert_not_awaited()


@pytest.mark.asyncio
async def test_dispose_records_one_removal_per_attachment_of_every_disposed_item():
    """#20160: the bulk delete cascades the attachment rows, so their file removals are recorded first."""
    project = _project()
    item_ids = [uuid.uuid4(), uuid.uuid4()]
    session = AsyncMock()
    _result = MagicMock()
    _result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=_result)
    handle = ("root", ["e1", "e2", "e3"])
    with (
        patch("llc.services.project_disposal.select"),
        patch("llc.services.project_disposal.get_attachment_service") as get_svc,
    ):
        _result.scalars.return_value.all.side_effect = [item_ids, []]
        get_svc.return_value.record_removals_for_work_items = AsyncMock(return_value=handle)
        out = await dispose(project, session)
    get_svc.return_value.record_removals_for_work_items.assert_awaited_once_with(
        session, str(project.company_id), item_ids
    )
    assert out == handle


@pytest.mark.asyncio
async def test_commit_and_drain_drains_only_after_a_successful_commit():
    """#20160: the files are unlinked after the commit; a failed commit drains nothing."""
    order: list[str] = []
    session = AsyncMock()
    session.commit = AsyncMock(side_effect=lambda: order.append("commit"))

    async def drain(*_args):
        order.append("drain")

    with patch("llc.services.project_disposal.get_attachment_service") as get_svc:
        get_svc.return_value.drain_after_work_item_delete = AsyncMock(side_effect=drain)
        await commit_and_drain(session, [("root", ["e1"])])
        assert order == ["commit", "drain"]
        session.commit = AsyncMock(side_effect=RuntimeError("commit failed"))
        get_svc.return_value.drain_after_work_item_delete.reset_mock()
        with pytest.raises(RuntimeError):
            await commit_and_drain(session, [("root", ["e1"])])
        get_svc.return_value.drain_after_work_item_delete.assert_not_awaited()


def _async_attachment_service() -> MagicMock:
    """A ``get_attachment_service`` mock: its service's awaited methods are AsyncMock, as ``dispose`` awaits them."""
    get_svc = MagicMock()
    svc = get_svc.return_value
    svc.record_removals_for_work_items = AsyncMock(return_value=("root", []))
    svc.drain_after_work_item_delete = AsyncMock()
    return get_svc


def _real_session_failing_commit(fail: bool):
    """A session whose ``sync_session`` is a real SQLAlchemy ``Session``, so the after-commit hooks apply.

    With *fail* its commit raises before it completes, as a database error at COMMIT would."""
    from sqlalchemy import event  # noqa: PLC0415

    sync = Session()
    if fail:

        def _boom(_session):
            raise RuntimeError("commit failed")

        event.listen(sync, "before_commit", _boom)
    result = MagicMock()
    result.scalars.return_value.all.return_value = []

    async def _commit():
        sync.commit()

    return SimpleNamespace(
        sync_session=sync, execute=AsyncMock(return_value=result), commit=AsyncMock(side_effect=_commit)
    )


@pytest.mark.asyncio
async def test_failed_commit_never_drops_kb_collections():
    """#22587: the KB drops are deferred to after the commit; a failed commit never runs them."""
    project = _project(code_source_id="src-1")
    session = _real_session_failing_commit(fail=True)
    source = SimpleNamespace(id="src-1", shared_with=[])
    with (
        patch("api.codebase_analytics.source_storage.get_source", AsyncMock(return_value=source)),
        patch("api.codebase_analytics.source_service.delete_source_and_cleanup", AsyncMock()) as del_src,
        patch("llc.kb.collections.KbCollectionManager.drop_collection", AsyncMock()) as drop,
    ):
        removals = await dispose(project, session)
        # The source drop is inline (retried on failure); the KB drops wait for the commit.
        await _settle_after_commit()
        del_src.assert_awaited_once_with("src-1")
        drop.assert_not_awaited()
        with pytest.raises(RuntimeError):
            await commit_and_drain(session, [removals])
        await _settle_after_commit()
    drop.assert_not_awaited()


@pytest.mark.asyncio
async def test_successful_commit_drops_source_inline_and_kb_after_commit():
    """#22587: the source is deleted inline; the KB drops run only once the commit succeeds."""
    project = _project(code_source_id="src-1")
    session = _real_session_failing_commit(fail=False)
    source = SimpleNamespace(id="src-1", shared_with=[])
    with (
        patch("api.codebase_analytics.source_storage.get_source", AsyncMock(return_value=source)),
        patch("api.codebase_analytics.source_service.delete_source_and_cleanup", AsyncMock()) as del_src,
        patch("llc.kb.collections.KbCollectionManager.drop_collection", AsyncMock()) as drop,
        patch("llc.services.project_disposal.get_attachment_service", _async_attachment_service()),
    ):
        removals = await dispose(project, session)
        del_src.assert_awaited_once_with("src-1")
        drop.assert_not_awaited()
        await commit_and_drain(session, [removals])
        await _settle_after_commit()
    del_src.assert_awaited_once_with("src-1")
    drop.assert_awaited_once()


@pytest.mark.asyncio
async def test_source_drop_failure_raises_and_registers_no_kb_drop():
    """#22587: a failing source drop aborts dispose (the sweep retries); no KB drop is left pending."""
    project = _project(code_source_id="src-1")
    session = _real_session_failing_commit(fail=False)
    source = SimpleNamespace(id="src-1", shared_with=[])
    with (
        patch("api.codebase_analytics.source_storage.get_source", AsyncMock(return_value=source)),
        patch(
            "api.codebase_analytics.source_service.delete_source_and_cleanup",
            AsyncMock(side_effect=RuntimeError("clone busy")),
        ),
        patch("llc.kb.collections.KbCollectionManager.drop_collection", AsyncMock()) as drop,
        patch("llc.services.project_disposal.get_attachment_service", _async_attachment_service()),
    ):
        with pytest.raises(RuntimeError):
            await dispose(project, session)
        await session.commit()
        await _settle_after_commit()
    drop.assert_not_awaited()
