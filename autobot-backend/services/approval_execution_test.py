# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the post-approval execution registry itself (#17038, #17043, #17141)."""

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from services import approval_execution
from testkit.fake_async_session import FakeAsyncSession

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _clean_registry(monkeypatch):
    monkeypatch.setattr(approval_execution, "_REGISTRY", {})
    # #17315: and the proposer map alongside it. These tests register fake
    # actions; left in the real dict they would reach
    # approval_execution_proposer_test, which asserts every registered action
    # names an importable production proposer.
    monkeypatch.setattr(approval_execution, "_PROPOSERS", {})


@pytest.fixture(autouse=True)
def _fake_audit_log(monkeypatch):
    """Every dispatch-failure test asserts on this instead of a live audit backend."""
    calls = []

    async def _audit_log(operation, **kwargs):
        calls.append({"operation": operation, **kwargs})
        return True

    monkeypatch.setattr(approval_execution, "audit_log", _audit_log)
    return calls


@pytest.fixture(autouse=True)
def _published(monkeypatch):
    """Every ``(channel, event_type, payload)`` the dispatcher publishes, in order, on the live-event bus (#21946)."""
    events = []

    async def _publish_event(channel, event_type, payload, *, persist=None):
        events.append((channel, event_type, payload))

    monkeypatch.setattr("events.bus.publish_event", _publish_event)
    return events


def _approval(context, decided_by_user="alice"):
    return SimpleNamespace(id=uuid.uuid4(), context=context, decided_by_user=decided_by_user)


class TestRunPostApprovalActions:
    async def test_an_approval_with_no_context_action_is_a_no_op(self):
        await approval_execution.run_post_approval_actions(_approval({}), session=None)
        # No handler registered anywhere; reaching here without raising is the proof.

    async def test_an_unregistered_action_is_recorded_as_an_anomaly_not_a_no_op(self, _fake_audit_log):
        """#17141 AC2: an approved action naming no registered handler is a
        recorded deployment defect, not silence -- it means the module that
        would have registered it was never imported."""
        approval_execution.register_post_approval_action(
            "known", lambda a, s: None, proposed_by="services.approval_execution_test"
        )
        approval = _approval({"action": "unknown"})
        session = FakeAsyncSession()

        await approval_execution.run_post_approval_actions(approval, session)

        assert session.commits == 1
        comment = session.added[0]
        assert comment.approval_id == approval.id
        assert comment.author_type == "system"
        assert "unknown" in comment.body
        assert "no handler registered" in comment.body

        assert len(_fake_audit_log) == 1
        entry = _fake_audit_log[0]
        assert entry["operation"] == "approval.post_action_failed"
        assert entry["result"] == "error"
        assert entry["user_id"] == "alice"
        assert entry["resource"] == "unknown"
        assert entry["details"]["approval_id"] == str(approval.id)

    async def test_a_registered_action_runs_with_the_approval_and_session(self):
        calls = []

        async def handler(approval, session):
            calls.append((approval, session))

        approval_execution.register_post_approval_action(
            "do-thing", handler, proposed_by="services.approval_execution_test"
        )
        approval = _approval({"action": "do-thing"})
        sentinel_session = object()

        await approval_execution.run_post_approval_actions(approval, sentinel_session)

        assert calls == [(approval, sentinel_session)]

    async def test_a_handler_exception_is_caught_not_raised_but_recorded(self, _fake_audit_log):
        """#17141 AC1: a broken action must never take the approve() response
        down with it (#17038 rule 1) -- AND must leave a durable trail, not
        just a log line, on the approval it failed under."""

        async def handler(approval, session):
            raise RuntimeError("boom")

        approval_execution.register_post_approval_action(
            "do-thing", handler, proposed_by="services.approval_execution_test"
        )
        approval = _approval({"action": "do-thing"})
        session = FakeAsyncSession()

        await approval_execution.run_post_approval_actions(approval, session)
        # No raise reaching here is half the assertion; the rest is the trail:

        assert session.commits == 1
        comment = session.added[0]
        assert comment.approval_id == approval.id
        assert "do-thing" in comment.body
        assert "RuntimeError" in comment.body

        assert _fake_audit_log[0]["result"] == "error"
        assert _fake_audit_log[0]["resource"] == "do-thing"

    async def test_a_handler_raising_an_oserror_never_leaks_its_path_into_the_trail(self, _fake_audit_log):
        """#17141 review: an exception's own text can carry a host filesystem
        path (str(OSError) appends .filename) -- the recorded reason must not."""
        import errno

        async def handler(approval, session):
            raise OSError(errno.EACCES, "Permission denied", "/opt/autobot/data/code-sources/abc123")

        approval_execution.register_post_approval_action(
            "do-thing", handler, proposed_by="services.approval_execution_test"
        )
        approval = _approval({"action": "do-thing"})
        session = FakeAsyncSession()

        await approval_execution.run_post_approval_actions(approval, session)

        comment = session.added[0]
        assert "/opt/autobot" not in comment.body
        assert "abc123" not in comment.body
        assert "Permission denied" in comment.body

        details = _fake_audit_log[0]["details"]
        assert "/opt/autobot" not in details["reason"]
        assert "abc123" not in details["reason"]

    async def test_registering_the_same_action_twice_replaces_the_handler(self):
        calls = []
        approval_execution.register_post_approval_action(
            "do-thing", lambda a, s: calls.append("first"), proposed_by="services.approval_execution_test"
        )

        async def second(approval, session):
            calls.append("second")

        approval_execution.register_post_approval_action(
            "do-thing", second, proposed_by="services.approval_execution_test"
        )
        await approval_execution.run_post_approval_actions(_approval({"action": "do-thing"}), session=None)

        assert calls == ["second"]

    async def test_a_failure_to_record_the_trail_itself_never_raises(self, _fake_audit_log):
        """The recording path shares the same never-crash-approve() guarantee
        as dispatch itself: a session that cannot commit must not surface."""

        async def handler(approval, session):
            raise RuntimeError("boom")

        approval_execution.register_post_approval_action(
            "do-thing", handler, proposed_by="services.approval_execution_test"
        )

        await approval_execution.run_post_approval_actions(
            _approval({"action": "do-thing"}), FakeAsyncSession(commit_error=RuntimeError("db is down"))
        )
        # No raise reaching here is the assertion.


class TestCompletionEvent:
    """#21946: one completion event per run action, after the action, with an outcome and a fixed reason code."""

    async def test_done_is_published_after_the_action_ran(self, _published):
        order = []

        async def handler(approval, session):
            order.append(("handler", len(_published)))

        approval_execution.register_post_approval_action("act", handler, proposed_by="services.approval_execution_test")
        approval = _approval({"action": "act"})

        await approval_execution.run_post_approval_actions(approval, FakeAsyncSession())

        assert order == [("handler", 0)]  # nothing was published before the handler ran
        assert _published == [
            (
                "global",
                "approval_action_completed",
                {"approval_id": str(approval.id), "outcome": "done", "reason": None},
            )
        ]

    async def test_a_handler_error_is_reported_failed_without_its_text(self, _published):
        async def handler(approval, session):
            raise OSError("/srv/secret/path exploded")

        approval_execution.register_post_approval_action("act", handler, proposed_by="services.approval_execution_test")
        approval = _approval({"action": "act"})

        await approval_execution.run_post_approval_actions(approval, FakeAsyncSession())

        assert _published == [
            (
                "global",
                "approval_action_completed",
                {"approval_id": str(approval.id), "outcome": "failed", "reason": "handler_error"},
            )
        ]
        assert "secret" not in repr(_published)

    async def test_a_cancelled_action_publishes_one_failed_completion_and_still_cancels(self, _published):
        async def handler(approval, session):
            raise asyncio.CancelledError

        approval_execution.register_post_approval_action("act", handler, proposed_by="services.approval_execution_test")
        approval = _approval({"action": "act"})

        with pytest.raises(asyncio.CancelledError):
            await approval_execution.run_post_approval_actions(approval, FakeAsyncSession())

        assert _published == [
            (
                "global",
                "approval_action_completed",
                {"approval_id": str(approval.id), "outcome": "failed", "reason": "cancelled"},
            )
        ]

    async def test_a_deliberate_refusal_is_reported_refused(self, _published):
        async def handler(approval, session):
            raise approval_execution.ActionRefused("the scope is not the code's")

        approval_execution.register_post_approval_action("act", handler, proposed_by="services.approval_execution_test")
        approval = _approval({"action": "act"})

        await approval_execution.run_post_approval_actions(approval, FakeAsyncSession())

        assert _published[0][2] == {"approval_id": str(approval.id), "outcome": "refused", "reason": "refused"}

    async def test_an_action_outside_the_route_allow_list_is_reported_refused(self, _published):
        approval = _approval({"action": "other"})

        await approval_execution.run_post_approval_actions(approval, FakeAsyncSession(), only=frozenset({"act"}))

        assert _published[0][2] == {
            "approval_id": str(approval.id),
            "outcome": "refused",
            "reason": "action_not_allowed",
        }

    async def test_an_unregistered_action_is_reported_failed(self, _published):
        approval = _approval({"action": "unknown"})

        await approval_execution.run_post_approval_actions(approval, FakeAsyncSession())

        assert _published[0][2] == {"approval_id": str(approval.id), "outcome": "failed", "reason": "no_handler"}

    async def test_no_action_publishes_nothing(self, _published):
        await approval_execution.run_post_approval_actions(_approval({}), session=None)

        assert _published == []

    async def test_a_publish_failure_never_raises(self, monkeypatch):
        async def boom(*args, **kwargs):
            raise RuntimeError("bus down")

        monkeypatch.setattr("events.bus.publish_event", boom)

        async def handler(approval, session):
            return None

        approval_execution.register_post_approval_action("act", handler, proposed_by="services.approval_execution_test")

        await approval_execution.run_post_approval_actions(_approval({"action": "act"}), FakeAsyncSession())


async def test_add_system_comment_adds_one_system_row_and_commits():
    """#22561: the one approval-action note helper."""
    approval = _approval({})
    session = FakeAsyncSession()

    await approval_execution.add_system_comment(approval, session, "Done.")

    [row] = session.added
    assert (row.approval_id, row.author, row.author_type, row.body) == (approval.id, "system", "system", "Done.")
    assert session.commits == 1
