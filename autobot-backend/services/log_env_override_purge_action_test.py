# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The approved-only executor of the env-override log purge (#23456, #17038)."""

import asyncio
import logging
import threading
import uuid
from types import SimpleNamespace

import pytest

from services import approval_execution
from services import log_env_override_purge_action as action
from services.approval_execution import ActionRefused, set_verified_decider
from services.log_env_override_scan import FileMatch, PurgeReport
from services.log_env_override_scan_test import OLD, OTHER, SECRET  # noqa: F401  (fixture-free constants)
from testkit.fake_async_session import FakeAsyncSession


@pytest.fixture
def audit(monkeypatch):
    rows = []

    async def attempt(op, **fields):
        rows.append(("attempt", op, fields))
        return SimpleNamespace(id="a1")

    async def outcome(att, result, failure=None, details=None):
        rows.append(("outcome", result, failure, details))
        return True

    monkeypatch.setattr(action, "record_control_attempt", attempt)
    monkeypatch.setattr(action, "record_control_outcome", outcome)

    async def review(*_a, **_k):
        return False

    monkeypatch.setattr(action, "is_self_approval", review)
    return rows


@pytest.fixture
def logs(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_LOGS_DIR", str(tmp_path))
    (tmp_path / "backend.log.1").write_text(OTHER + OLD, encoding="utf-8")  # noqa: async_blocking_io
    return tmp_path


def _approval(status="approved", decider=True, context=None):
    ap = SimpleNamespace(id=uuid.uuid4(), status=status, context=context or {"action": action.ACTION})
    if decider:
        set_verified_decider(ap, uuid.uuid4())
    return ap


def test_action_registered_server_only_admin_only_with_proposer():
    action.register_log_env_override_purge_action()
    assert approval_execution.is_registered_action(action.ACTION)
    assert approval_execution.is_server_only_action(action.ACTION)
    assert approval_execution.action_needs_elevated_approver(action.ACTION)
    assert approval_execution.registered_action_proposers()[action.ACTION] == action.PROPOSED_BY


@pytest.mark.parametrize("status,decider", [("pending", True), ("approved", False), ("rejected", True)])
async def test_no_purge_without_an_approved_approval(logs, audit, status, decider):
    before = (logs / "backend.log.1").read_bytes()  # noqa: async_blocking_io
    with pytest.raises(ActionRefused):
        await action.execute_log_env_override_purge(_approval(status, decider), FakeAsyncSession())
    assert (logs / "backend.log.1").read_bytes() == before  # noqa: async_blocking_io
    assert audit == []


async def test_execute_purges_and_audits_names_counts_approver(logs, audit):
    session = FakeAsyncSession()
    await action.execute_log_env_override_purge(_approval(), session)
    assert (logs / "backend.log.1").read_text(encoding="utf-8") == OTHER  # noqa: async_blocking_io
    kinds = [r[0] for r in audit]
    assert kinds == ["attempt", "outcome"]
    details = audit[1][3]
    assert details["files"] == [{"name": "backend.log.1", "dropped": 1}]
    assert details["approver"] and details["executed_at"] and details["rotation"].startswith("manual")
    assert SECRET not in repr(audit) and SECRET not in "".join(c.body for c in session.added)


async def test_execute_refuses_when_attempt_audit_unwritable(logs, audit, monkeypatch):
    async def none(*_a, **_k):
        return None

    monkeypatch.setattr(action, "record_control_attempt", none)
    before = (logs / "backend.log.1").read_bytes()  # noqa: async_blocking_io
    with pytest.raises(RuntimeError):
        await action.execute_log_env_override_purge(_approval(), FakeAsyncSession())
    assert (logs / "backend.log.1").read_bytes() == before  # noqa: async_blocking_io


async def test_execute_ignores_payload_files_so_traversal_names_do_nothing(logs, audit, tmp_path_factory):
    outside = tmp_path_factory.mktemp("o") / "victim.log"
    outside.write_text(OLD, encoding="utf-8")  # noqa: async_blocking_io
    ctx = {"action": action.ACTION, "files": [{"name": f"../{outside.parent.name}/victim.log", "matches": 1}]}
    await action.execute_log_env_override_purge(_approval(context=ctx), FakeAsyncSession())
    assert outside.read_text(encoding="utf-8") == OLD  # noqa: async_blocking_io


async def test_comment_states_rotation_is_manual(logs, audit):
    session = FakeAsyncSession()
    await action.execute_log_env_override_purge(_approval(), session)
    assert "manual step" in session.added[0].body and "NOT done" in session.added[0].body


async def test_no_matches_is_noop_success(tmp_path, monkeypatch, audit):
    monkeypatch.setenv("AUTOBOT_LOGS_DIR", str(tmp_path))
    (tmp_path / "a.log.1").write_text(OTHER, encoding="utf-8")  # noqa: async_blocking_io
    await action.execute_log_env_override_purge(_approval(), FakeAsyncSession())
    assert (tmp_path / "a.log.1").read_text(encoding="utf-8") == OTHER  # noqa: async_blocking_io
    assert audit[1][1] == "success" and audit[1][3]["total_dropped"] == 0


def test_review_is_wired_through_the_four_eyes_helper():
    action.register_log_env_override_purge_action()
    assert approval_execution._DECISION_REVIEWS[action.ACTION] is action._review


async def test_review_delegates_to_is_self_approval(monkeypatch):
    seen = {}

    async def fake(approval, session, *, what):
        seen["what"] = what
        return True

    monkeypatch.setattr(action, "is_self_approval", fake)
    assert await action._review(_approval(), FakeAsyncSession()) is True and seen["what"] == "the log purge"


async def test_sole_admin_self_approval_is_flagged_in_audit_and_comment(logs, audit, monkeypatch):
    async def flagged(*_a, **_k):
        return True

    monkeypatch.setattr(action, "is_self_approval", flagged)
    session = FakeAsyncSession()
    await action.execute_log_env_override_purge(_approval(), session)
    assert audit[1][3]["self_approval"] is True and "Self-approved by the only admin" in session.added[0].body


async def test_four_eyes_refusal_rewrites_nothing(logs, audit, monkeypatch):
    async def refuse(*_a, **_k):
        raise ValueError("needs a different admin")

    monkeypatch.setattr(action, "is_self_approval", refuse)
    before = (logs / "backend.log.1").read_bytes()  # noqa: async_blocking_io
    with pytest.raises(ValueError):
        await action.execute_log_env_override_purge(_approval(), FakeAsyncSession())
    assert (logs / "backend.log.1").read_bytes() == before and audit == []  # noqa: async_blocking_io


async def test_cancellation_still_writes_the_outcome_row(logs, audit, monkeypatch):
    def cancelled(*_a, **_k):
        raise asyncio.CancelledError()

    monkeypatch.setattr(action, "purge_all", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await action.execute_log_env_override_purge(_approval(), FakeAsyncSession())
    assert [r[0] for r in audit] == ["attempt", "outcome"] and audit[1][1] == "failed"
    assert audit[1][2] == action.OUTCOME_UNKNOWN  # a CancelledError out of the worker cancels its task


async def test_notes_and_swept_temps_reach_the_audit_row_and_comment(logs, audit):
    (logs / ".backend.log.ab12_cd3.purge.tmp").write_text("x", encoding="utf-8")  # noqa: async_blocking_io
    session = FakeAsyncSession()
    await action.execute_log_env_override_purge(_approval(), session)
    assert audit[1][3]["swept"] == [".backend.log.ab12_cd3.purge.tmp"] and audit[1][3]["notes"] == []
    assert "stale temp files removed" in session.added[0].body


async def test_a_concurrent_purge_is_a_failed_outcome_and_touches_nothing(logs, audit):
    from services import log_env_override_scan as scan

    before = (logs / "backend.log.1").read_bytes()  # noqa: async_blocking_io
    with scan._PURGE_LOCK:
        with pytest.raises(scan.PurgeRefused):
            await action.execute_log_env_override_purge(_approval(), FakeAsyncSession())
    assert [r[0] for r in audit] == ["attempt", "outcome"] and audit[1][1] == "failed"
    assert audit[1][2] == "PurgeRefused" and (logs / "backend.log.1").read_bytes() == before  # noqa: async_blocking_io


async def test_cancellation_waits_for_the_worker_and_records_its_real_outcome(logs, audit, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def slow_purge():
        started.set()
        release.wait(5)
        return PurgeReport(files=[FileMatch("backend.log.1", 2)])

    monkeypatch.setattr(action, "purge_all", slow_purge)
    waiting = _waiting_on_the_worker(monkeypatch)
    task = asyncio.ensure_future(action.execute_log_env_override_purge(_approval(), FakeAsyncSession()))
    await asyncio.to_thread(started.wait, 5)
    task.cancel()
    await asyncio.wait_for(waiting.wait(), 5)
    assert not task.done() and len(audit) == 1  # still waiting for the worker; no outcome yet
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert audit[1][1] == "success" and audit[1][3]["files"] == [{"name": "backend.log.1", "dropped": 2}]


def _waiting_on_the_worker(monkeypatch) -> asyncio.Event:
    """Set once the handler, cancelled, has started waiting for the worker thread: the observable a test awaits
    instead of sleeping a fixed interval (#16255)."""
    entered = asyncio.Event()
    real = action._record_real_outcome

    async def spy(*args, **kwargs):
        entered.set()
        return await real(*args, **kwargs)

    monkeypatch.setattr(action, "_record_real_outcome", spy)
    return entered


async def test_a_cancelled_outcome_write_still_lands(logs, audit, monkeypatch):
    written = []

    async def slow_outcome(att, result, failure=None, details=None):
        await asyncio.sleep(0.05)
        written.append(result)
        return True

    monkeypatch.setattr(action, "record_control_outcome", slow_outcome)
    task = asyncio.ensure_future(action._record_outcome(SimpleNamespace(id="a1"), "success"))
    await asyncio.sleep(0)  # one loop step: the outcome task is created and awaited behind the shield
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert written == ["success"]


async def test_a_baseexception_in_the_outcome_write_is_logged_under_the_marker(audit, monkeypatch, caplog):
    class Boom(BaseException):
        pass

    async def explode(*_a, **_k):
        raise Boom

    monkeypatch.setattr(action, "record_control_outcome", explode)
    with caplog.at_level(logging.ERROR), pytest.raises(Boom):
        await action._record_outcome(SimpleNamespace(id="a1"), "success")
    assert action.OUTCOME_MISSING_MARKER in caplog.text


async def test_a_second_cancellation_still_records_the_real_outcome(logs, audit, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def slow_purge():
        started.set()
        release.wait(5)
        return PurgeReport(files=[FileMatch("backend.log.1", 3)])

    monkeypatch.setattr(action, "purge_all", slow_purge)
    waiting = _waiting_on_the_worker(monkeypatch)
    task = asyncio.ensure_future(action.execute_log_env_override_purge(_approval(), FakeAsyncSession()))
    await asyncio.to_thread(started.wait, 5)
    task.cancel()
    await asyncio.wait_for(waiting.wait(), 5)
    task.cancel()  # cancelled a second time while it waits for the worker
    await asyncio.sleep(0)  # one loop step: the task's wakeup is queued ahead of ours, so the cancel is delivered
    assert not task.done() and len(audit) == 1
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert audit[1][1] == "success" and audit[1][3]["files"] == [{"name": "backend.log.1", "dropped": 3}]


async def test_a_cancelled_worker_task_is_recorded_as_outcome_unknown(logs, audit, monkeypatch):
    async def cancelled_worker(_fn):
        raise asyncio.CancelledError

    # A stub namespace, not the global module: only this action's to_thread is replaced.
    stub = SimpleNamespace(
        ensure_future=asyncio.ensure_future,
        shield=asyncio.shield,
        CancelledError=asyncio.CancelledError,
        to_thread=cancelled_worker,
    )
    monkeypatch.setattr(action, "asyncio", stub)
    with pytest.raises(asyncio.CancelledError):
        await action.execute_log_env_override_purge(_approval(), FakeAsyncSession())
    assert audit[1][1] == "failed" and audit[1][2] == action.OUTCOME_UNKNOWN
