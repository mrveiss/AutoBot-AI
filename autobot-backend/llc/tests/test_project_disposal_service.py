# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Disposal cascade: work-items→sprints→project→linked non-shared source (#11129 P2).

Patch strategy: the code-source outbox (#22642) lazy-imports get_source / delete_source_and_cleanup
inside its removal. The llc/tests/conftest.py ``_shield_codebase_analytics_package``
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

from autobot_shared.after_commit import after_commit_tasks
from llc.services.project_disposal import commit_and_drain, dispose


async def _settle_after_commit() -> None:
    """Await the after-commit tasks ``defer_until_commit`` started (#22587)."""
    await asyncio.gather(*list(after_commit_tasks))


def _project(code_source_id=None):
    return SimpleNamespace(id=uuid.uuid4(), company_id=uuid.uuid4(), code_source_id=code_source_id)


def _async_session_with_empty_children() -> AsyncMock:
    """A session whose id SELECTs return empty lists; ``add`` is synchronous, as on a real session."""
    session = AsyncMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)
    session.add = MagicMock()
    return session


@pytest.mark.asyncio
async def test_dispose_records_the_source_removal_instead_of_dropping_it_inline():
    """#22642: dispose writes an outbox entry in its transaction and touches no source itself."""
    project = _project(code_source_id="src-1")
    session = _async_session_with_empty_children()
    with patch("api.codebase_analytics.source_service.delete_source_and_cleanup", AsyncMock()) as del_src:
        await dispose(project, session)
        await _settle_after_commit()
    del_src.assert_not_awaited()
    (entry,) = [c.args[0] for c in session.add.call_args_list]
    assert (entry.project_id, entry.company_id, entry.code_source_id) == (project.id, project.company_id, "src-1")
    # Three bulk-delete statements (work-items, sprints, project), the 2 id SELECTs (#13920), the project lock and
    # the release of the project's boards (#12695).
    assert session.execute.await_count == 7


@pytest.mark.asyncio
async def test_dispose_no_source_records_no_removal():
    project = _project(code_source_id=None)
    session = _async_session_with_empty_children()
    await dispose(project, session)
    await _settle_after_commit()
    session.add.assert_not_called()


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
    assert out == (*handle, [])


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
        await commit_and_drain(session, [("root", ["e1"], [])])
        assert order == ["commit", "drain"]
        session.commit = AsyncMock(side_effect=RuntimeError("commit failed"))
        get_svc.return_value.drain_after_work_item_delete.reset_mock()
        with pytest.raises(RuntimeError):
            await commit_and_drain(session, [("root", ["e1"], [])])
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
        sync_session=sync,
        execute=AsyncMock(return_value=result),
        commit=AsyncMock(side_effect=_commit),
        add=MagicMock(),
    )


@pytest.mark.asyncio
async def test_failed_commit_never_drops_kb_collections():
    """#22587: the KB drops are deferred to after the commit; a failed commit never runs them."""
    project = _project(code_source_id="src-1")
    session = _real_session_failing_commit(fail=True)
    with (
        patch("api.codebase_analytics.source_service.delete_source_and_cleanup", AsyncMock()) as del_src,
        patch("llc.kb.collections.KbCollectionManager.drop_collection", AsyncMock()) as drop,
    ):
        removals = await dispose(project, session)
        await _settle_after_commit()
        drop.assert_not_awaited()
        with pytest.raises(RuntimeError):
            await commit_and_drain(session, [removals])
        await _settle_after_commit()
    drop.assert_not_awaited()
    del_src.assert_not_awaited()  # #22642: a failed commit removes no source


@pytest.mark.asyncio
async def test_successful_commit_drains_sources_and_drops_kb_after_commit():
    """#22587/#22642: nothing external runs before the commit; after it the source drains and the KB drops run."""
    project = _project(code_source_id="src-1")
    session = _real_session_failing_commit(fail=False)
    with (
        patch("llc.services.project_disposal.drain_source_removals", AsyncMock()) as drain,
        patch("llc.kb.collections.KbCollectionManager.drop_collection", AsyncMock()) as drop,
        patch("llc.services.project_disposal.get_attachment_service", _async_attachment_service()),
    ):
        removals = await dispose(project, session)
        drain.assert_not_awaited()
        drop.assert_not_awaited()
        await commit_and_drain(session, [removals])
        await _settle_after_commit()
    drain.assert_awaited_once_with(session, only_ids=removals[2])
    assert removals[2] == [session.add.call_args.args[0].id]  # this disposal's own entry, no other company's
    drop.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_failed_source_drain_after_commit_does_not_fail_the_disposal():
    """#22642: the project is already gone, so a drain error is logged and the entries wait for the sweep."""
    project = _project(code_source_id="src-1")
    session = _real_session_failing_commit(fail=False)
    session.rollback = AsyncMock()
    with (
        patch("llc.services.project_disposal.drain_source_removals", AsyncMock(side_effect=RuntimeError("db"))),
        patch("llc.kb.collections.KbCollectionManager.drop_collection", AsyncMock()),
        patch("llc.services.project_disposal.get_attachment_service", _async_attachment_service()),
    ):
        removals = await dispose(project, session)
        await commit_and_drain(session, [removals])
        await _settle_after_commit()
    session.rollback.assert_awaited_once()
