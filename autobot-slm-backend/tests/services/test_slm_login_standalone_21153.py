# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SLM login needs nothing from the main app at request time (#21153, #10200, ADR-012).

The SLM authenticates against its own ``users`` table (the copy the main app keeps current
through ``/internal/person-copy``). Here a real in-memory database holds an admin, the one
outbound client the SLM has for the main app is made to raise a connection error, and the
login lookup still succeeds. A source guard pins that the login modules never import that
client, so a later request-time call would fail this file rather than a user.
"""

import ast
import secrets
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import NonCallableMock

import pytest

from autobot_shared.user_management.base_service import TenantContext

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from _real_auth_import import load_real_auth  # noqa: E402
from _real_orm_import import (  # noqa: E402
    REAL_MODULES,
    USER_SERVICE_BASE_LAYER,
    import_modules_with_real_orm,
    real_modules_swapped,
)

_SLM = Path(__file__).resolve().parents[2]

# This directory's conftest stands in for sqlalchemy and the SLM's ``user_management`` package; the real ones are the
# system under test. The shared helper imports them once, for real, and the references are held for the whole module
# (SQLAlchemy's class registry is weak, so a dropped ``Organization`` would stop ``Role`` resolving it).
# The base layer is named here, not left to chance: a cached ``user_service_base`` / ``email_normalization`` first
# imported while sqlalchemy was the stub binds ``func`` to a mock, and ``authenticate`` reads it at call time
# (#23310). Rebuilt once, at import -- a helper-wide rebuild would split class identities (#21018).
_IMPORT_NAMES = (
    "user_management",
    "user_management.models",
    "user_management.models.api_key",
    # ``Organization`` names ``SSOProvider``; a sibling module's ``setdefault`` MagicMock for this one must not win.
    "user_management.models.sso",
    "user_management.models.user",
    *USER_SERVICE_BASE_LAYER,
    "autobot_shared.user_management.user_service",
    "services.main_backend_client",
)
_LOADED = import_modules_with_real_orm(import_names=_IMPORT_NAMES)
_BY_NAME = dict(zip(_IMPORT_NAMES, _LOADED))
User = _BY_NAME["user_management.models.user"].User
UserService = _BY_NAME["autobot_shared.user_management.user_service"].UserService
main_backend_client = _BY_NAME["services.main_backend_client"]
_AUTH = load_real_auth(secrets.token_urlsafe(32))

with real_modules_swapped():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.ext.compiler import compiles


# the JSONB class the models were declared with (a second import of the dialect would be a different class)
@compiles(type(User.metadata.tables["organizations"].c.settings.type), "sqlite")
def _jsonb_as_json(element, compiler, **kw):  # noqa: ANN001
    return "JSON"


class _SlmUserService(UserService):
    user_model = User


@pytest.fixture()
async def session():
    # the conftest stubs sqlalchemy; the dialect plugin and lazy ORM imports need the real one for the whole test
    with real_modules_swapped():
        engine = create_async_engine("sqlite+aiosqlite://")  # canonical: ignore py-adhoc-db-engine
        async with engine.begin() as conn:
            await conn.run_sync(User.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)  # canonical: ignore py-adhoc-db-engine
        async with maker() as db:
            yield db
        await engine.dispose()


_PASSWORD = secrets.token_urlsafe(16)


async def _seed_admin(db):
    svc = _SlmUserService(db, TenantContext(is_platform_admin=True))
    db.add(
        User(
            id=uuid.uuid4(),
            username="admin",
            email="admin@example.test",
            password_hash=svc.hash_password(_PASSWORD),
            is_active=True,
            is_platform_admin=True,
        )
    )
    await db.commit()
    return svc


@pytest.fixture()
def main_app_down(monkeypatch):
    """The SLM's one client for the main app, made to fail; ``awaited`` records every call that reaches it."""
    awaited = []

    async def _down(*args, **kwargs):
        awaited.append((args, kwargs))
        raise ConnectionError("main app unreachable")

    monkeypatch.setattr(main_backend_client, "call_main_backend", _down)
    return awaited


@pytest.mark.asyncio
async def test_login_works_from_the_local_copy_with_the_main_app_unreachable(session, main_app_down):
    svc = await _seed_admin(session)
    user = await svc.authenticate("admin", _PASSWORD)
    by_email = await svc.authenticate("admin@example.test", _PASSWORD)
    assert user is not None and user.username == "admin" and user.is_platform_admin
    assert by_email is not None and by_email.id == user.id
    assert main_app_down == []


async def _session_account(db, monkeypatch, name):
    """What the real ``services.auth`` lookup of a session's account answers, over the real user service."""
    service = SimpleNamespace(UserService=_SlmUserService)
    monkeypatch.setitem(sys.modules, "user_management.services.user_service", service)
    return await _AUTH.auth_service.get_user_by_username(db, name)


@pytest.mark.asyncio
async def test_a_session_account_is_the_one_with_exactly_that_username(session, monkeypatch):
    """#22504: a token names one account; another spelling of its name is nobody, with or without a twin."""
    for name in ("Bob", "bob", "carol"):
        session.add(User(id=uuid.uuid4(), username=name, email=f"{name}-{uuid.uuid4()}@example.test", is_active=True))
    await session.commit()

    assert (await _session_account(session, monkeypatch, "Bob")).username == "Bob"
    assert (await _session_account(session, monkeypatch, "bob")).username == "bob"
    assert await _session_account(session, monkeypatch, "BOB") is None
    assert (await _session_account(session, monkeypatch, "carol")).username == "carol"
    assert await _session_account(session, monkeypatch, "Carol") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "variants"),
    [
        ("\u039f\u0394\u039f\u03a3", ("\u03bf\u03b4\u03bf\u03c2", "\u03bf\u03b4\u03bf\u03c3")),
        ("\u0130lker", ("ilker", "\u0130LKER")),
    ],
    ids=("final-sigma", "dotted-capital-i"),
)
async def test_a_name_whose_lower_case_differs_between_languages_is_found_by_its_token(
    session, monkeypatch, main_app_down, name, variants
):
    """The token carries the stored username; the database compares it as written."""
    svc = await _seed_admin(session)
    session.add(
        User(
            id=uuid.uuid4(),
            username=name,
            email="other@example.test",
            password_hash=svc.hash_password(_PASSWORD),
            is_active=True,
        )
    )
    await session.commit()

    signed_in = await svc.authenticate("other@example.test", _PASSWORD)

    assert signed_in is not None and signed_in.username == name
    assert (await _session_account(session, monkeypatch, signed_in.username)).id == signed_in.id
    for variant in variants:
        assert await _session_account(session, monkeypatch, variant) is None


@pytest.mark.parametrize(
    "rel",
    ("api/auth.py", "api/mfa.py", "api/api_keys.py", "services/auth.py", "user_management/services/sso_service.py"),
)
def test_no_session_route_matches_a_username_by_its_own_query(rel):
    """#22504: the one query is the user service's; a second query would be a second policy."""
    tree = ast.parse((_SLM / rel).read_text(encoding="utf-8"))
    own = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Compare) and ast.unparse(node.left).endswith("User.username")
    ]
    assert own == []


_SHARED = "autobot_shared.user_management."
_SQLALCHEMY_NAMES_READ_AT_CALL_TIME = [
    (_SHARED + "user_service_base", ("func", "or_", "select")),
    (_SHARED + "user_service_access", ("select",)),
    (_SHARED + "user_service_lifecycle", ("select",)),
    (_SHARED + "user_limit", ("func", "select")),
    (_SHARED + "email_normalization", ()),  # no sqlalchemy names on main; add "func" once #23062 lands
    (_SHARED + "user_service_conflict", ()),  # none either: only pinned as rebuilt
]


@pytest.mark.parametrize(("name", "required_attrs"), _SQLALCHEMY_NAMES_READ_AT_CALL_TIME)
def test_rebuilt_base_layer_reads_the_real_sqlalchemy_at_call_time(name, required_attrs):
    """The globals ``authenticate`` reads at call time are real sqlalchemy objects, never stub mocks (#23310)."""
    rebuilt, real = _BY_NAME[name], REAL_MODULES["sqlalchemy"]
    assert rebuilt in _LOADED and rebuilt.__name__ == name  # the module this import built, under its own name
    for attr in required_attrs:
        assert getattr(rebuilt, attr) is getattr(real, attr)
        assert not isinstance(
            getattr(rebuilt, attr), NonCallableMock
        )  # redundant with the line above; names the failure


@pytest.mark.asyncio
async def test_a_wrong_password_is_refused_not_an_error_with_the_main_app_unreachable(session, main_app_down):
    svc = await _seed_admin(session)
    assert await svc.authenticate("admin", _PASSWORD + "x") is None
    assert main_app_down == []


_LOGIN_PATH = (
    "api/auth.py",
    "api/login_rate_limit.py",
    "services/auth.py",
    "services/token_denylist.py",
    "user_management/services/__init__.py",
    # the shared user service ``authenticate`` runs: the class, its two mixins, the base and what they import
    *(
        f"../autobot_shared/user_management/{m}.py"
        for m in (
            "user_service",
            "user_service_access",
            "user_service_base",
            "user_service_lifecycle",
            "user_service_conflict",
            "user_service_errors",
            "user_limit",
            "login_eligibility",
            "audit_rows",
            "grant_scope",
            "role_permission_query",
        )
    ),
    "../autobot_shared/auth/jwt_core.py",
)
_FORBIDDEN = ("main_backend_client", "httpx", "aiohttp", "requests", "urllib3")


@pytest.mark.parametrize("rel", _LOGIN_PATH)
def test_the_login_path_imports_no_client_for_the_main_app(rel):
    tree = ast.parse((_SLM / rel).read_text(encoding="utf-8"))
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
            imported += [a.name for a in node.names]
    bad = [m for m in imported if any(m == f or m.startswith(f + ".") or m.endswith("." + f) for f in _FORBIDDEN)]
    assert not bad, f"{rel} reaches the main app at request time: {bad}"
