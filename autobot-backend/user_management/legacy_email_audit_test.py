# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The legacy-email audit proposes and the approved rewrite acts, on ids only (#18395, #17038)."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.sql import Select, Update

from models.approval import ApprovalStatus
from services.approval_execution import ActionRefused, set_verified_decider
from user_management import legacy_email_audit as audit
from user_management import legacy_email_rewrite_action as action

FULLWIDTH = "Ａlice@Example.com"  # differs from its normalised form
PLAIN = "bob@example.com"


def _ids(n: int) -> list[uuid.UUID]:
    return sorted(uuid.uuid4() for _ in range(n))


def _session(*pages: list[tuple]) -> MagicMock:
    """A session whose successive SELECTs return *pages*; every statement is kept in ``statements``."""
    session = MagicMock()
    session.statements = []
    queue = list(pages)

    async def execute(stmt, *a, **k):
        session.statements.append(stmt)
        result = MagicMock()
        result.all.return_value = queue.pop(0) if queue else []
        return result

    session.execute = AsyncMock(side_effect=execute)
    session.commit, session.rollback, session.add = AsyncMock(), AsyncMock(), MagicMock()
    return session


@pytest.mark.asyncio
async def test_scan_finds_rows_that_differ_and_reads_in_batches() -> None:
    a, b, c = _ids(3)
    session = _session([(a, FULLWIDTH), (b, PLAIN)], [(c, "  Padded@Example.com ")], [])
    with patch.object(audit, "BATCH_SIZE", 2):
        scan = await audit.scan_legacy_emails(session)
    assert scan.rewritable() == sorted([a, c])
    assert b not in scan.fixable
    assert session.execute.await_count == 2  # a full first batch, then a short one
    assert scan.collisions == set()


@pytest.mark.asyncio
async def test_two_rows_that_normalise_alike_are_collisions_never_rewritable() -> None:
    a, b, c = _ids(3)
    session = _session([(a, "carol@example.com"), (b, "CAROL@example.com"), (c, FULLWIDTH)])
    scan = await audit.scan_legacy_emails(session)
    assert scan.collisions == {a, b}
    assert scan.rewritable() == [c]  # b differs but collides with a, so it is never listed


@pytest.mark.asyncio
async def test_a_pending_proposal_skips_the_scan() -> None:
    session = _session()
    with (
        patch.object(audit, "pending_approval", AsyncMock(return_value=MagicMock())),
        patch.object(audit, "scan_legacy_emails", AsyncMock()) as scan,
    ):
        counts = await audit.propose_legacy_email_rewrite(session)
    scan.assert_not_awaited()
    assert counts["pending"] == 1 and counts["proposed"] == 0


@pytest.mark.asyncio
async def test_proposal_lists_capped_ids_and_a_digest_but_no_email_and_writes_no_user() -> None:
    a, b, c = _ids(3)
    session = _session([], [(a, FULLWIDTH), (b, "  X@Example.com"), (c, PLAIN)])  # first SELECT: the advisory lock
    create = AsyncMock()
    with (
        patch.object(audit, "pending_approval", AsyncMock(return_value=None)),
        patch.object(audit, "fetch_slm_scan", AsyncMock(return_value=None)),
        patch.object(audit, "LISTED_MAX", 1),
        patch("services.approval_gate_service.ApprovalGateService.create_approval", create),
    ):
        counts = await audit.propose_legacy_email_rewrite(session)
    assert "pg_advisory_xact_lock" in str(session.statements[0])  # the lock is the first statement, ahead of the scan
    assert counts == {
        "rewritable": 2,
        "collisions": 0,
        "slm_rewritable": 0,
        "slm_collisions": 0,
        "proposed": 1,
        "pending": 0,
    }
    assert create.await_count == 1
    context = create.await_args.kwargs["context"]
    assert context["action"] == audit.ACTION
    assert context["count"] == 2 and context["user_ids"] == [str(sorted([a, b])[0])]
    assert context["user_ids_truncated"] is True and len(context["digest"]) == 64
    assert "@" not in repr(context) + create.await_args.kwargs["description"]
    assert all(isinstance(s, (Select,)) or "pg_advisory" in str(s) for s in session.statements)
    assert not any(isinstance(s, Update) for s in session.statements)
    session.add.assert_not_called()


def _approval(listed: list[uuid.UUID]) -> MagicMock:
    approval = MagicMock()
    approval.id, approval.decided_by_user = uuid.uuid4(), "an-admin"
    approval.status = ApprovalStatus.APPROVED.value
    approval.context = {"action": action.ACTION, "user_ids": [str(i) for i in listed], "digest": "d"}
    set_verified_decider(approval, uuid.uuid4())
    return approval


@pytest.mark.asyncio
async def test_rewrite_revalidates_skips_collisions_and_sets_only_email() -> None:
    fix, collided, healed, unknown = _ids(4)
    scan = audit.EmailScan(
        fixable={fix: "alice@example.com", collided: "dup@example.com"},
        originals={fix: "Alice@Example.com", collided: "DUP@Example.com"},
        collisions={collided},
    )
    session = _session()
    marker = MagicMock()
    outcome, attempt = AsyncMock(return_value=True), AsyncMock(return_value=marker)
    with (
        patch.object(action, "scan_legacy_emails", AsyncMock(return_value=scan)),
        patch.object(action, "record_control_outcome", outcome),
        patch.object(action, "record_control_attempt", attempt),
    ):
        await action.execute_legacy_email_rewrite(_approval([fix, collided, healed, unknown]), session)
    updates = [s for s in session.statements if isinstance(s, Update)]
    assert len(updates) == 1  # only the id that still differs and collides with nothing
    # ``email`` is the only column written; ``updated_at`` is the model's own onupdate stamp, added at compile.
    assert set(updates[0].compile().params) - {"id_1", "email_1", "updated_at"} == {"email"}
    assert updates[0].compile().params["email"] == "alice@example.com"
    assert updates[0].compile().params["email_1"] == "Alice@Example.com"  # guarded by the email the scan read
    attempt.assert_awaited_once()
    assert attempt.await_args.kwargs["details"]["listed"] == 4
    assert outcome.await_count == 1  # ONE terminal outcome, linked to the attempt by the helper
    linked, result, failure, details = outcome.await_args.args
    assert linked is marker and result == "success" and failure is None
    assert details["skipped"] == 3 and "phase" not in details
    assert "@" not in repr(outcome.await_args_list)


@pytest.mark.asyncio
async def test_a_backend_write_failure_is_a_failed_outcome_for_the_backend_phase() -> None:
    fix = _ids(1)[0]
    scan = audit.EmailScan(fixable={fix: "a@example.com"}, originals={fix: "A@Example.com"})
    marker, session = MagicMock(), _session()
    outcome = AsyncMock(return_value=True)
    with (
        patch.object(action, "scan_legacy_emails", AsyncMock(return_value=scan)),
        patch.object(action, "_write", AsyncMock(side_effect=RuntimeError("boom"))),
        patch.object(action, "record_control_outcome", outcome),
        patch.object(action, "record_control_attempt", AsyncMock(return_value=marker)),
        pytest.raises(RuntimeError),
    ):
        await action.execute_legacy_email_rewrite(_approval([fix]), session)
    session.rollback.assert_awaited_once()
    assert outcome.await_count == 1
    linked, result, failure, details = outcome.await_args.args
    assert linked is marker and result == "failed" and failure == "RuntimeError" and details["phase"] == "backend"


@pytest.mark.asyncio
async def test_rewrite_writes_nothing_when_the_intent_entry_is_not_durable() -> None:
    fix = _ids(1)[0]
    session = _session()
    scan = audit.EmailScan(fixable={fix: "a@example.com"})
    with (
        patch.object(action, "scan_legacy_emails", AsyncMock(return_value=scan)),
        patch.object(action, "record_control_attempt", AsyncMock(return_value=None)),
        pytest.raises(ActionRefused),
    ):
        await action.execute_legacy_email_rewrite(_approval([fix]), session)
    assert not any(isinstance(s, Update) for s in session.statements)


@pytest.mark.asyncio
async def test_rewrite_refuses_without_a_verified_decider() -> None:
    approval = _approval(_ids(1))
    set_verified_decider(approval, None)
    with pytest.raises(ActionRefused):
        await action.execute_legacy_email_rewrite(approval, _session())


@pytest.mark.asyncio
async def test_a_scan_failure_rolls_back_and_closes_the_attempt_with_one_failed_outcome() -> None:
    marker, session, outcome = MagicMock(), _session(), AsyncMock(return_value=True)
    slm = AsyncMock()
    with (
        patch.object(action, "scan_legacy_emails", AsyncMock(side_effect=ConnectionError("down"))),
        patch.object(action, "record_control_outcome", outcome),
        patch.object(action, "record_control_attempt", AsyncMock(return_value=marker)),
        patch.object(action, "request_slm_rewrite", slm),
        pytest.raises(ConnectionError),
    ):
        await action.execute_legacy_email_rewrite(_approval(_ids(1)), session)
    session.rollback.assert_awaited_once()
    assert outcome.await_count == 1
    linked, result, failure, details = outcome.await_args.args
    assert linked is marker and result == "failed" and failure == "ConnectionError" and details["phase"] == "backend"
    slm.assert_not_awaited()  # a backend failure never proceeds to the SLM


@pytest.mark.asyncio
async def test_a_failing_rollback_still_writes_the_one_failed_outcome() -> None:
    fix = _ids(1)[0]
    scan = audit.EmailScan(fixable={fix: "a@example.com"}, originals={fix: "A@Example.com"})
    marker, session, outcome = MagicMock(), _session(), AsyncMock(return_value=True)
    session.rollback = AsyncMock(side_effect=ConnectionError("rollback"))
    with (
        patch.object(action, "scan_legacy_emails", AsyncMock(return_value=scan)),
        patch.object(action, "_write", AsyncMock(side_effect=RuntimeError("boom"))),
        patch.object(action, "record_control_outcome", outcome),
        patch.object(action, "record_control_attempt", AsyncMock(return_value=marker)),
        pytest.raises(ConnectionError),  # the rollback's error replaces the write's, the outcome is written regardless
    ):
        await action.execute_legacy_email_rewrite(_approval([fix]), session)
    assert outcome.await_count == 1
    linked, result, failure, details = outcome.await_args.args
    assert linked is marker and result == "failed" and failure == "RuntimeError" and details["phase"] == "backend"
