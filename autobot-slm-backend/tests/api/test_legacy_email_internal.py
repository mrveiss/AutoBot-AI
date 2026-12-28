# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18395: the SLM lists legacy emails without an email, and rewrites only re-validated ids, only for the key holder."""

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from autobot_shared.user_management.legacy_email_scan import EmailScan

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import import_modules_with_real_orm  # noqa: E402

# The slm-backend conftest stubs ``sqlalchemy`` (a non-package) and the User model; the route builds real ``update()``
# statements the test inspects, so import it, with the real User, against the real ORM (stubs restored afterwards).
_SLM_ROOT = Path(__file__).resolve().parents[2]
# ``user_management.models`` is a non-package stub, so the User model is exec'd from its file (as in the #21018 tests).
# The shared scan module is rebuilt here too: its ``update`` must be the real one, or the statement is a mock.
_USER_MODEL, _SCAN_MODULE, route = import_modules_with_real_orm(
    import_names=("autobot_shared.user_management.legacy_email_scan", "api.legacy_email_internal"),
    path_loaded={"user_management.models.user": _SLM_ROOT / "user_management/models/user.py"},
)

_FIX_A, _FIX_B, _COLLIDE = (uuid.uuid4() for _ in range(3))
_Update = type(route.guarded_rewrite(route.User, _FIX_A, EmailScan(fixable={_FIX_A: "a@example.com"})))
_APPROVAL = uuid.uuid4()


def _scan() -> EmailScan:
    return EmailScan(
        fixable={_FIX_A: "a@example.com", _COLLIDE: "dup@example.com"},
        originals={_FIX_A: "A@Example.com", _COLLIDE: "DUP@Example.com"},
        collisions={_COLLIDE, _FIX_B},
        groups={_COLLIDE: 0, _FIX_B: 0},
    )


def _session() -> SimpleNamespace:
    return SimpleNamespace(execute=AsyncMock(), commit=AsyncMock(), rollback=AsyncMock())


def _body(*ids: uuid.UUID) -> "route.RewriteRequest":
    return route.RewriteRequest(approval_id=_APPROVAL, user_ids=list(ids))


@pytest.mark.asyncio
async def test_the_listing_needs_the_internal_key() -> None:
    session = _session()
    with patch.object(route, "verify_internal_api_key", return_value=False), pytest.raises(HTTPException) as refused:
        await route.list_legacy_emails(session, None)
    assert refused.value.status_code == 403
    session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_listing_never_returns_an_email() -> None:
    with (
        patch.object(route, "verify_internal_api_key", return_value=True),
        patch.object(route, "scan_users", AsyncMock(return_value=_scan())),
    ):
        rows = await route.list_legacy_emails(_session(), "key")
    dumped = repr([r.model_dump() for r in rows])
    assert "@" not in dumped and "example" not in dumped
    by_id = {r.id: r for r in rows}
    assert by_id[_FIX_A].needs_normalising and by_id[_FIX_A].collision_group is None
    assert by_id[_COLLIDE].collision_group == by_id[_FIX_B].collision_group == 0
    assert not by_id[_FIX_B].needs_normalising


@pytest.mark.asyncio
async def test_the_rewrite_needs_the_internal_key_and_writes_nothing_without_it() -> None:
    session = _session()
    with patch.object(route, "verify_internal_api_key", return_value=False), pytest.raises(HTTPException) as refused:
        await route.rewrite_legacy_emails(_body(_FIX_A), session, _session(), None)
    assert refused.value.status_code == 403
    session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_rewrite_revalidates_refuses_collisions_and_sets_only_email() -> None:
    session, audit = _session(), AsyncMock()
    stale = uuid.uuid4()  # listed, but no longer differs
    with (
        patch.object(route, "verify_internal_api_key", return_value=True),
        patch.object(route, "verify_approval", AsyncMock()),
        patch.object(route, "scan_users", AsyncMock(return_value=_scan())),
        patch.object(route, "create_audit_log", audit),
    ):
        result = await route.rewrite_legacy_emails(_body(_FIX_A, _COLLIDE, stale), session, _session(), "key")
    updates = [c.args[0] for c in session.execute.await_args_list if isinstance(c.args[0], _Update)]
    assert len(updates) == 1
    params = updates[0].compile().params
    assert set(params) - {"id_1", "email_1", "updated_at"} == {"email"} and params["email"] == "a@example.com"
    assert params["email_1"] == "A@Example.com"  # the write is guarded by the email the scan read
    assert (result.listed, result.rewritten, result.skipped) == (3, 1, 2)
    assert [c.kwargs["extra_data"]["result"] for c in audit.await_args_list] == ["attempted", "success"]
    assert "@" not in repr(audit.await_args_list)


@pytest.mark.asyncio
async def test_a_failed_write_rolls_back_and_is_audited() -> None:
    session, audit = _session(), AsyncMock()
    session.execute = AsyncMock(side_effect=RuntimeError("db"))
    with (
        patch.object(route, "verify_internal_api_key", return_value=True),
        patch.object(route, "verify_approval", AsyncMock()),
        patch.object(route, "scan_users", AsyncMock(return_value=_scan())),
        patch.object(route, "create_audit_log", audit),
        pytest.raises(HTTPException) as failed,
    ):
        await route.rewrite_legacy_emails(_body(_FIX_A), session, _session(), "key")
    assert failed.value.status_code == 500
    session.rollback.assert_awaited()
    assert [c.kwargs["extra_data"]["result"] for c in audit.await_args_list] == ["attempted", "failed"]


@pytest.mark.asyncio
async def test_an_unverified_approval_is_refused_audited_and_writes_nothing() -> None:
    session, audit = _session(), AsyncMock()
    refusal = route.RewriteRefused(403, "no such approval")
    with (
        patch.object(route, "verify_internal_api_key", return_value=True),
        patch.object(route, "verify_approval", AsyncMock(side_effect=refusal)),
        patch.object(route, "scan_users", AsyncMock(return_value=_scan())) as scan,
        patch.object(route, "create_audit_log", audit),
        pytest.raises(HTTPException) as refused,
    ):
        await route.rewrite_legacy_emails(_body(_FIX_A), session, _session(), "key")
    assert refused.value.status_code == 403
    scan.assert_not_awaited()
    session.execute.assert_not_awaited()
    assert [c.kwargs["extra_data"]["result"] for c in audit.await_args_list] == ["refused"]
    assert audit.await_args_list[0].kwargs["success"] is False


def test_the_id_cap_applies_at_parse_time() -> None:
    too_many = [uuid.uuid4() for _ in range(route.REWRITE_MAX_IDS + 1)]
    with pytest.raises(ValueError):
        route.RewriteRequest(approval_id=_APPROVAL, user_ids=too_many)
    with pytest.raises(ValueError):
        route.RewriteRequest(approval_id=_APPROVAL, user_ids=[])


@pytest.mark.asyncio
async def test_a_row_changed_since_the_scan_is_not_rewritten_nor_counted() -> None:
    session, audit = _session(), AsyncMock()
    session.execute = AsyncMock(return_value=SimpleNamespace(rowcount=0))  # the guard matched nothing
    with (
        patch.object(route, "verify_internal_api_key", return_value=True),
        patch.object(route, "verify_approval", AsyncMock()),
        patch.object(route, "scan_users", AsyncMock(return_value=_scan())),
        patch.object(route, "create_audit_log", audit),
    ):
        result = await route.rewrite_legacy_emails(_body(_FIX_A), session, _session(), "key")
    assert (result.listed, result.rewritten, result.skipped) == (1, 0, 1)
