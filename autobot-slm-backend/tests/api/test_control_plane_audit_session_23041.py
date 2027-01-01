# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23041: the control-plane audit table is read and written on its own session, never on the users one.

Two real databases, each with only its own tables, so a query or a row sent to the wrong session fails here
as it does in production. The write failures are SQLite triggers on the real tables.
"""

import sys
import types
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
sys.path.insert(0, str(_HERE.parent))
import test_slm_vault_double as _slm_double  # noqa: E402
from _real_orm_import import REAL_MODULES, import_modules_with_real_orm, real_modules_swapped  # noqa: E402

from autobot_shared.testkit.module_loader import load_module_from_path  # noqa: E402


async def _unused_dependency():
    raise AssertionError("every test overrides or never calls this dependency")


@contextmanager
def _stand_ins(modules: dict):
    """Swap only these ``sys.modules`` keys: ``patch.dict`` would also drop whatever is first imported inside."""
    previous = {name: sys.modules.get(name) for name in modules}
    sys.modules.update(modules)
    try:
        yield
    finally:
        for name, module in previous.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


def _stand_in(name: str, **attributes) -> types.ModuleType:
    module = types.ModuleType(name)
    vars(module).update(attributes)
    return module


# ``services.database`` is the real one. It names these models only to register their tables, and a second load
# of them on the one real ``Base`` would declare those tables twice (#17455), so each gets a stand-in.
_UNUSED_MODELS = {
    "models.auth_revocation": ("PasswordEpoch", "RevokedToken"),
    "models.backend_copy_tombstone": ("BackendCopyTombstone",),
    "models.pending_backend_copy_delete": ("PendingBackendCopyDelete",),
    "models.slm_vault_secret": ("SlmVaultSecret",),
}
_STAND_INS = {name: _stand_in(name, **{c: MagicMock() for c in classes}) for name, classes in _UNUSED_MODELS.items()}
_STAND_INS["services.auth"] = _stand_in("services.auth", get_current_user=_unused_dependency)

_IMPORT_NAMES = (
    "user_management",
    "user_management.models",
    "user_management.models.api_key",
    "user_management.models.sso",
    "user_management.models.user",
    "user_management.database",
    "autobot_shared.user_management.legacy_email_scan",
    "services.legacy_email_approval",
    "api.security",
    "api.legacy_email_internal",
)
with _stand_ins(_STAND_INS):
    _LOADED = import_modules_with_real_orm(
        import_names=_IMPORT_NAMES,
        path_loaded={"services.database": _HERE.parents[1] / "services" / "database.py"},
    )
_BY_NAME = dict(zip(("services.database", *_IMPORT_NAMES), _LOADED))

database = _BY_NAME["services.database"]
User = _BY_NAME["user_management.models.user"].User
SSOProvider = _BY_NAME["user_management.models.sso"].SSOProvider
security = _BY_NAME["api.security"]
route = _BY_NAME["api.legacy_email_internal"]
_APPROVAL_GLOBALS = route.verify_approval.__globals__
_CLAIM_GLOBALS = _APPROVAL_GLOBALS["claim_at_queue"].__globals__  # the shared approval client the claim goes through
_control = REAL_MODULES["models.database"]

with real_modules_swapped():
    from sqlalchemy import select, text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.ext.compiler import compiles


@compiles(type(User.metadata.tables["organizations"].c.settings.type), "sqlite")
def _jsonb_as_json(element, compiler, **kw):  # noqa: ANN001
    return "JSON"


@pytest_asyncio.fixture
async def databases(monkeypatch):
    """``(users, control)`` session makers over two separate in-memory databases.

    The control one is what the real ``DatabaseService`` hands out, as in production.
    """
    with real_modules_swapped():
        engines, makers = [], []
        for metadata in (User.metadata, _control.Base.metadata):
            engine = create_async_engine("sqlite+aiosqlite://")  # canonical: ignore py-adhoc-db-engine
            async with engine.begin() as conn:
                await conn.run_sync(metadata.create_all)
            engines.append(engine)
            makers.append(async_sessionmaker(engine, expire_on_commit=False))  # canonical: ignore py-adhoc-db-engine
        monkeypatch.setattr(database.db_service, "session_factory", makers[1])
        monkeypatch.setattr(database.db_service, "_initialized", True)
        yield tuple(makers)
        for engine in engines:
            await engine.dispose()


async def _seed_user(users) -> uuid.UUID:
    user_id = uuid.uuid4()
    async with users() as db:
        db.add(User(id=user_id, username="alice", email="Alice@Example.test", password_hash="x"))
        await db.commit()
    return user_id


async def _email(users, user_id: uuid.UUID) -> str:
    async with users() as db:
        return (await db.execute(select(User.email).where(User.id == user_id))).scalar_one()


async def _results(control) -> list[tuple[str, bool]]:
    """``(result, success)`` of each rewrite entry, oldest first."""
    async with control() as db:
        rows = await db.execute(select(_control.SlmNodeAuditLog).order_by(_control.SlmNodeAuditLog.id))
        return [(row.extra_data["result"], row.success) for row in rows.scalars()]


async def _trigger(maker, event: str, table: str, when: str = "1") -> None:
    async with maker() as db:
        await db.execute(
            text(f"CREATE TRIGGER t BEFORE {event} ON {table} WHEN {when} BEGIN SELECT RAISE(ABORT, 'no'); END")
        )
        await db.commit()


def _refuse_entry(result: str) -> str:
    return f"json_extract(NEW.extra_data, '$.result') = '{result}'"


async def _post(databases, user_id: uuid.UUID, approval_id: uuid.UUID | None = None):
    """POST the rewrite with the backend approving; the users session is the only dependency replaced."""
    users, _control_maker = databases

    async def _users_session():
        async with users() as db:
            yield db

    approval = {"status": "approved", "action": route.REWRITE_ACTION, "slm_ids": [str(user_id)]}
    backend = AsyncMock(return_value=SimpleNamespace(status_code=200, json=lambda: approval))
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[route.get_slm_db] = _users_session
    body = {"approval_id": str(approval_id or uuid.uuid4()), "user_ids": [str(user_id)]}
    with (
        patch.object(route, "verify_internal_api_key", return_value=True),
        patch.dict(
            _APPROVAL_GLOBALS,
            {"call_main_backend": backend, "assert_egress_policy": AsyncMock(), "backend_url": lambda: "https://b"},
        ),
        patch.dict(_CLAIM_GLOBALS, {"post_to_queue": backend}),
    ):
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://slm") as client:
            return await client.post("/internal/legacy-emails/rewrite", json=body)


@pytest.mark.asyncio
async def test_the_rewrite_changes_users_and_records_it_in_the_control_plane_database(databases) -> None:
    users, control = databases
    user_id = await _seed_user(users)
    response = await _post(databases, user_id)
    assert response.status_code == 200 and response.json()["rewritten"] == 1
    assert await _email(users, user_id) == "alice@example.test"
    assert await _results(control) == [("attempted", True), ("success", True)]


@pytest.mark.asyncio
async def test_the_replay_guard_reads_the_control_plane_database(databases, caplog) -> None:
    users, control = databases
    user_id, approval_id = await _seed_user(users), uuid.uuid4()
    assert (await _post(databases, user_id, approval_id)).status_code == 200
    replay = await _post(databases, user_id, approval_id)
    assert replay.status_code == 403 and replay.json()["detail"] == "approval already used"
    assert (await _results(control))[-1] == ("refused", False)
    assert "Database session error" not in caplog.text  # a refusal is not a database fault


@pytest.mark.asyncio
async def test_no_user_changes_when_the_attempt_cannot_be_recorded(databases) -> None:
    users, control = databases
    user_id = await _seed_user(users)
    await _trigger(control, "INSERT", "slm_node_audit_logs", _refuse_entry("attempted"))
    assert (await _post(databases, user_id)).status_code == 500
    assert await _email(users, user_id) == "Alice@Example.test"
    assert await _results(control) == []


@pytest.mark.asyncio
async def test_a_lost_outcome_entry_leaves_the_attempt_and_answers_what_happened(databases) -> None:
    users, control = databases
    user_id = await _seed_user(users)
    await _trigger(control, "INSERT", "slm_node_audit_logs", _refuse_entry("success"))
    response = await _post(databases, user_id)
    assert response.status_code == 200 and response.json()["rewritten"] == 1
    assert await _email(users, user_id) == "alice@example.test"
    assert await _results(control) == [("attempted", True)]


@pytest.mark.asyncio
async def test_a_failed_user_write_is_recorded_as_failed(databases) -> None:
    users, control = databases
    user_id = await _seed_user(users)
    await _trigger(users, "UPDATE", "users")
    assert (await _post(databases, user_id)).status_code == 500
    assert await _email(users, user_id) == "Alice@Example.test"
    assert await _results(control) == [("attempted", True), ("failed", False)]


@pytest.mark.asyncio
async def test_a_commit_that_raises_is_not_recorded_as_a_known_outcome(databases, monkeypatch) -> None:
    users, control = databases
    user_id = await _seed_user(users)
    async with users() as session, control() as audit_db:
        monkeypatch.setattr(session, "commit", AsyncMock(side_effect=RuntimeError("connection lost")))
        scan = await route.scan_users(session, User, route.BATCH_SIZE)
        body = route.RewriteRequest(approval_id=uuid.uuid4(), user_ids=[user_id])
        with pytest.raises(route.HTTPException):
            await route._rewrite(session, audit_db, body, route._plan(body.user_ids, scan), scan)
    assert await _results(control) == [("attempted", True), ("unconfirmed", False)]


@pytest.mark.asyncio
async def test_a_failing_update_puts_no_email_in_the_log(databases, caplog) -> None:
    users, _control_maker = databases
    user_id = await _seed_user(users)
    await _trigger(users, "UPDATE", "users")  # the database error carries the statement's parameters: the emails
    assert (await _post(databases, user_id)).status_code == 500
    assert "Database session error" in caplog.text  # the session's own log line was captured
    assert "example.test" not in caplog.text.lower()


@pytest.mark.asyncio
async def test_a_failing_user_scan_puts_no_email_in_the_log(databases, monkeypatch, caplog) -> None:
    users, _control_maker = databases
    user_id = await _seed_user(users)
    monkeypatch.setattr(route, "scan_users", AsyncMock(side_effect=ValueError("alice@example.test")))
    assert (await _post(databases, user_id)).status_code == 500
    assert "example.test" not in caplog.text.lower()


def _load_rotation(monkeypatch):
    """``sso_rotation`` with a vault that rewraps, over the real control-plane ``db_service``."""
    monkeypatch.setitem(sys.modules, "api.security", security)
    monkeypatch.setitem(sys.modules, "user_management.models.sso", _BY_NAME["user_management.models.sso"])
    monkeypatch.setitem(sys.modules, "services.database", database)
    path = _HERE.parents[1] / "user_management/services/sso_rotation.py"
    with _slm_double.import_seams():
        rotation = load_module_from_path("_sso_rotation_23041", path, register=False)
    vault = SimpleNamespace(rewrap_secret=AsyncMock(return_value=True))
    monkeypatch.setattr(
        rotation, "slm_vault", SimpleNamespace(rotation=lambda: vault, SERVICE_ACTOR="service", SlmVaultError=KeyError)
    )
    monkeypatch.setattr(rotation, "_slm_located", AsyncMock(return_value={"vault_id": "v", "vault_name": "n"}))
    monkeypatch.setattr(rotation, "SSOProvider", SSOProvider)
    monkeypatch.setattr(rotation, "select", select)
    return rotation


@pytest.mark.asyncio
async def test_an_sso_key_rotation_saves_the_provider_and_records_it(databases, monkeypatch) -> None:
    users, control = databases
    provider_id = uuid.uuid4()
    async with users() as db:
        db.add(SSOProvider(id=provider_id, name="idp", provider_type="oidc", config={}))
        await db.commit()
    rotation = _load_rotation(monkeypatch)

    async with users() as db:
        await rotation.rotate_kek(db, provider_id=provider_id, field="client_secret", new_root_key_b64="k")
        await db.commit()

    async with users() as db:
        config = (await db.execute(select(SSOProvider.config).where(SSOProvider.id == provider_id))).scalar_one()
    assert config["client_secret_rotated_at"]
    async with control() as db:
        row = (await db.execute(select(_control.SlmNodeAuditLog))).scalars().one()
    assert (row.action, row.resource_id) == ("rotate_kek", str(provider_id))
    assert row.description.endswith("vault entry rewrapped")
