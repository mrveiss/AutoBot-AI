# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23731: who a knowledge base add is made as, and a handover whose automatic project is deleted meanwhile."""

import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

from transcriber import handover, handover_run
from transcriber.database import Database
from transcriber.routes import kb as kb_routes


@pytest_asyncio.fixture
async def db(tmp_path):
    database = Database(str(tmp_path / "t.db"))
    await database.connect()
    yield database
    await database.close()


def _stored(path: Path) -> Path:
    path.write_bytes(b"audio")
    return path


@pytest.mark.asyncio
@pytest.mark.parametrize("now", ["user", None, RuntimeError("no store")])
async def test_the_run_takes_the_role_the_account_holds_now(monkeypatch, now):
    failing = isinstance(now, Exception)
    lookup = AsyncMock(side_effect=now) if failing else AsyncMock(return_value=now)
    monkeypatch.setattr(handover_run, "_current_role", lookup)
    note = {"by": {"user_id": "u1", "org_id": "o1", "role": "admin"}}  # what was stored is not believed
    principal = await handover_run._principal_for_run({"id": 1, "user_id": "u1"}, note)
    assert principal == {"user_id": "u1", "org_id": "o1", "role": None if failing else now}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "account, role",
    [
        ({"is_platform_admin": True}, "admin"),
        ({}, "user"),
        ({"is_platform_admin": True, "is_active": False}, None),
        ({"is_platform_admin": True, "deleted_at": "2026-01-01"}, None),
        (None, None),
    ],
)
async def test_the_role_is_read_from_the_account_itself(monkeypatch, account, role):
    from services.workflow_automation import command_step

    @asynccontextmanager
    async def session():
        yield object()

    held = {"is_active": True, "deleted_at": None, "is_platform_admin": False}
    user = None if account is None else SimpleNamespace(**{**held, **account})
    get_user = AsyncMock(return_value=user)
    monkeypatch.setattr(command_step, "db_session_context", session)
    monkeypatch.setattr(command_step.UserService, "get_user", get_user)
    user_id = uuid.uuid4()
    principal = await handover_run._principal_for_run({"id": 1, "user_id": str(user_id)}, {})
    assert principal["role"] == role
    get_user.assert_awaited_once_with(user_id)


@pytest.mark.asyncio
async def test_a_push_by_hand_is_made_as_the_caller_now(db):
    project_id = await db.create_project("P", "", "u1")
    note = '{"kb": {}, "by": {"user_id": "u1", "role": "admin"}}'
    recording_id = await db.create_recording(project_id, "a", "/x/a.wav", "u1", handover=note)
    user = SimpleNamespace(id="u1", principal_id="u1", org_id="o2", is_admin=False, role="user")
    request = SimpleNamespace(state=SimpleNamespace(user=user))
    row = {**await db.get_recording(recording_id), "has_transcript": True}
    added = AsyncMock(return_value=None)
    with (
        patch.object(kb_routes, "add_handed_over", added),
        patch.object(db, "get_recording", AsyncMock(return_value=row)),
    ):
        await kb_routes.kb_push(recording_id, kb_routes.KbPushRequest(), request, db)
    assert added.await_args.kwargs["principal"] == {"user_id": "u1", "org_id": "o2", "role": "user"}


@pytest.mark.asyncio
async def test_an_upload_is_kept_when_the_automatic_project_is_deleted_meanwhile(db, tmp_path):
    upload = _stored(tmp_path / "a.wav")
    insert, seen = db.create_recording, []

    async def the_project_goes_first(project_id, *args, **kwargs):
        seen.append(project_id)
        if len(seen) == 1:
            await db.delete_project(project_id)
        return await insert(project_id, *args, **kwargs)

    new = handover._NewRecording("u1", upload, "a.wav", {}, None)
    with patch.object(db, "create_recording", the_project_goes_first):
        recording_id = await handover._create(db, new)
    assert upload.exists() and (await db.get_recording(recording_id))["project_id"] == seen[1]
