# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""End-to-end tests for SecretsCoordinator (#10088 / Task 2.4).

Postgres-backed (migration-gate CI job): builds the full schema via
``alembic upgrade head`` (so ``secrets``/``secret_grants``/``llc_company_memberships``
all exist), seeds a company-admin user, and exercises the resolve→authorize→
service path for create/read/share/revoke/rotate/delete plus denial cases.
"""

import base64
import uuid

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from autobot_shared.secrets_vault import VaultKind, VaultRef
from services.envelope_secrets_service import EnvelopeSecretsService, SecretAccessError, SecretNotFoundError
from services.secrets_coordinator import SecretsCoordinator
from tests.migrations.conftest import requires_postgres, run_alembic

pytestmark = [pytest.mark.migration_gate, requires_postgres]

_ROOT = base64.urlsafe_b64decode(base64.urlsafe_b64encode(bytes(range(32))))
_ADMIN = uuid.uuid4()  # company admin
_OUTSIDER = uuid.uuid4()  # no memberships
_GRANTEE_USER = uuid.uuid4()
_COMPANY = uuid.uuid4()
_COMPANY_VAULT = VaultRef(VaultKind.COMPANY, str(_COMPANY))
_NO_PERMS: set[str] = set()


@pytest.fixture()
async def session(fresh_db_url):
    assert run_alembic(["upgrade", "head"], fresh_db_url).returncode == 0
    engine = create_async_engine(fresh_db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        from llc.models.membership import LLCCompanyMembership
        from user_management.models.user import User

        for uid, uname in ((_ADMIN, "admin"), (_OUTSIDER, "outsider"), (_GRANTEE_USER, "grantee")):
            s.add(User(id=uid, email=f"{uname}@example.com", username=uname))
        s.add(LLCCompanyMembership(company_id=_COMPANY, user_id=_ADMIN, role="admin"))
        await s.commit()
        yield s
    await engine.dispose()


@pytest.fixture()
def coord():
    return SecretsCoordinator(EnvelopeSecretsService(root_key=_ROOT))


async def _make(coord, session) -> uuid.UUID:
    secret = await coord.create(
        session,
        user_id=_ADMIN,
        permissions=_NO_PERMS,
        owner_vault=_COMPANY_VAULT,
        name="db",
        secret_type="password",
        plaintext=b"hunter2",
    )
    await session.commit()
    return secret.id


async def test_company_admin_create_and_read(coord, session):
    sid = await _make(coord, session)
    assert await coord.read(session, user_id=_ADMIN, permissions=_NO_PERMS, secret_id=sid) == b"hunter2"


async def test_outsider_cannot_create(coord, session):
    with pytest.raises(SecretAccessError):
        await coord.create(
            session,
            user_id=_OUTSIDER,
            permissions=_NO_PERMS,
            owner_vault=_COMPANY_VAULT,
            name="x",
            secret_type="password",
            plaintext=b"x",
        )


async def test_outsider_cannot_read(coord, session):
    sid = await _make(coord, session)
    with pytest.raises(SecretAccessError):
        await coord.read(session, user_id=_OUTSIDER, permissions=_NO_PERMS, secret_id=sid)


async def test_share_to_user_then_grantee_reads(coord, session):
    sid = await _make(coord, session)
    await coord.share(
        session,
        user_id=_ADMIN,
        permissions=_NO_PERMS,
        secret_id=sid,
        grantee=VaultRef(VaultKind.USER, str(_GRANTEE_USER)),
    )
    await session.commit()
    # the grantee opens it via their own user vault, with no company membership
    assert await coord.read(session, user_id=_GRANTEE_USER, permissions=_NO_PERMS, secret_id=sid) == b"hunter2"


async def test_outsider_cannot_share(coord, session):
    sid = await _make(coord, session)
    with pytest.raises(SecretAccessError):
        await coord.share(
            session,
            user_id=_OUTSIDER,
            permissions=_NO_PERMS,
            secret_id=sid,
            grantee=VaultRef(VaultKind.USER, str(_OUTSIDER)),
        )


async def test_revoke_then_grantee_denied(coord, session):
    sid = await _make(coord, session)
    grantee = VaultRef(VaultKind.USER, str(_GRANTEE_USER))
    await coord.share(session, user_id=_ADMIN, permissions=_NO_PERMS, secret_id=sid, grantee=grantee)
    await session.commit()
    await coord.revoke(session, user_id=_ADMIN, permissions=_NO_PERMS, secret_id=sid, grantee=grantee)
    await session.commit()
    with pytest.raises(SecretAccessError):
        await coord.read(session, user_id=_GRANTEE_USER, permissions=_NO_PERMS, secret_id=sid)


async def test_rotate_and_list(coord, session):
    sid = await _make(coord, session)
    await coord.rotate(session, user_id=_ADMIN, permissions=_NO_PERMS, secret_id=sid, new_plaintext=b"rotated")
    await session.commit()
    assert await coord.read(session, user_id=_ADMIN, permissions=_NO_PERMS, secret_id=sid) == b"rotated"
    listed = await coord.list(session, user_id=_ADMIN, permissions=_NO_PERMS)
    assert [s.id for s in listed] == [sid]
    assert await coord.list(session, user_id=_OUTSIDER, permissions=_NO_PERMS) == []


async def test_delete_then_not_found(coord, session):
    sid = await _make(coord, session)
    await coord.delete(session, user_id=_ADMIN, permissions=_NO_PERMS, secret_id=sid)
    await session.commit()
    with pytest.raises(SecretNotFoundError):
        await coord.read(session, user_id=_ADMIN, permissions=_NO_PERMS, secret_id=sid)


async def test_a_scope_refusal_is_forbidden_not_not_found(coord, session):
    """The contrast pair for `test_delete_then_not_found` (#17822).

    #17772's pre-check collapsed both into `SecretAccessError`, so a secret that had
    been deleted reported 403 where 404 is correct. Pinning only the not-found side
    would be satisfied by collapsing them the other way, which is why this exists:
    same call, a secret that **does** exist, a principal the scope refuses.
    """
    sid = await _make(coord, session)
    await session.commit()
    with pytest.raises(SecretAccessError):
        await coord.read(session, user_id=_OUTSIDER, permissions=_NO_PERMS, secret_id=sid)


async def test_the_owner_still_reads_their_own_after_the_precheck(coord, session):
    """Non-vacuity: a pre-check that refused everyone would pass both cases above."""
    sid = await _make(coord, session)
    await session.commit()
    assert await coord.read(session, user_id=_ADMIN, permissions=_NO_PERMS, secret_id=sid) == b"hunter2"


async def test_mutation_on_missing_secret_raises_not_found(coord, session):
    with pytest.raises(SecretNotFoundError):
        await coord.share(
            session,
            user_id=_ADMIN,
            permissions=_NO_PERMS,
            secret_id=uuid.uuid4(),
            grantee=VaultRef(VaultKind.USER, str(_GRANTEE_USER)),
        )


async def test_system_visibility_secret_from_the_ui_path_is_readable_by_the_coordinator(coord, session):
    """#17099: a "System"-visibility secret entered through the UI's create-secret
    form must land where EnvelopeSecretsService/SecretsCoordinator read from --
    not the legacy per-user file store, which never declared this field. Uses a
    name that is deliberately NOT a known LLM provider key (#10088 Task 7's
    mirror only ever covered that one name), and calls the actual UI-path
    function (`api.secrets._create_system_vault_secret`), not the coordinator
    directly, so this proves the wiring, not just the coordinator's own API.
    """
    from unittest.mock import AsyncMock, patch

    from api.schemas_system import ChatSecretScope, SecretCreateRequest
    from api.secrets import _create_system_vault_secret
    from autobot_shared.status_enums import SecretType
    from services.secrets_principal_resolver import ADMIN_PERMISSION

    request = SecretCreateRequest(
        name="a-non-llm-system-secret",
        type=SecretType.API_KEY,
        scope=ChatSecretScope.GENERAL,
        value="s3cret-value",  # pragma: allowlist secret
        visibility="system",
    )

    async def _one_session():
        yield session

    with (
        # _create_system_vault_secret imports get_coordinator INSIDE the function
        # (api/secrets.py:681), so api.secrets never holds that attribute and
        # patching it there raises AttributeError. Patch the module it is imported
        # from, which the deferred import resolves at call time.
        patch("api.envelope_secrets.get_coordinator", return_value=coord),
        patch("user_management.request_session.get_session", _one_session),
        patch(
            "autobot_shared.user_management.middleware.rbac_middleware.rbac_middleware.get_user_permissions",
            AsyncMock(return_value={ADMIN_PERMISSION}),
        ),
    ):
        created = await _create_system_vault_secret(request, str(_ADMIN))

    assert created["name"] == "a-non-llm-system-secret"
    assert created["owner_vault"] == VaultRef(VaultKind.SYSTEM).to_str()

    read_back = await coord.read(
        session, user_id=_ADMIN, permissions={ADMIN_PERMISSION}, secret_id=uuid.UUID(created["id"])
    )
    assert read_back == b"s3cret-value"
