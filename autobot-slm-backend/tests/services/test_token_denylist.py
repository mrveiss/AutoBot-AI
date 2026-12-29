# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
TDD tests for services/token_denylist.py + jti integration in auth.

Covers:
- jti present in minted tokens
- (the store itself -- PostgreSQL since #18663 -- is tested in test_auth_revocation_store_18663.py)
- decode_token_async rejects revoked HS256 jti
- decode_token_async accepts non-revoked HS256 token
- decode_token_async denies (401) when the jti-denylist check cannot run
- decode_token_async denies (401) when the password-epoch check cannot run
- decode_token_async accepts a valid token when both checks succeed (control)
"""

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import fastapi
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from _real_auth_import import load_real_auth  # noqa: E402

from autobot_shared.auth.jwt_core import decode_jwt_or_none  # noqa: E402
from testkit.fake_async_session import FakeAsyncSession, FakeResult  # noqa: E402

_SECRET_KEY = "test-secret-key-for-jti-tests-32chars"

# services/auth.py for real, with the real fastapi: the fail-closed tests below need a raise-able
# ``HTTPException`` from ``decode_token_async`` (#16387).
_auth_mod = load_real_auth(_SECRET_KEY)
AuthService = _auth_mod.AuthService


# ---------------------------------------------------------------------------
# jti in minted tokens
# ---------------------------------------------------------------------------


class TestJtiInMintedToken:
    def test_create_access_token_includes_jti(self):
        """Every SLM HS256 token must carry a 'jti' claim."""
        service = AuthService()
        token = service.create_access_token(data={"sub": "alice", "admin": False, "role": "user"})
        claims = decode_jwt_or_none(token, secret=_SECRET_KEY)
        assert claims is not None
        assert "jti" in claims
        assert isinstance(claims["jti"], str)
        assert len(claims["jti"]) > 0

    def test_each_token_gets_unique_jti(self):
        service = AuthService()
        payload = {"sub": "alice", "admin": False, "role": "user"}
        t1 = service.create_access_token(data=payload)
        t2 = service.create_access_token(data=payload)
        c1 = decode_jwt_or_none(t1, secret=_SECRET_KEY)
        c2 = decode_jwt_or_none(t2, secret=_SECRET_KEY)
        assert c1 is not None and c2 is not None
        assert c1["jti"] != c2["jti"]


# ---------------------------------------------------------------------------
# decode_token_async jti revocation enforcement
# ---------------------------------------------------------------------------


class TestDecodeTokenAsyncRevocation:
    @pytest.mark.asyncio
    async def test_revoked_jti_returns_none(self):
        """decode_token_async must return None when jti is denylisted."""
        service = AuthService()
        token = service.create_access_token(data={"sub": "bob", "admin": False, "role": "user"})

        # Patch is_jti_revoked directly on the loaded auth module namespace
        with patch.object(_auth_mod, "is_jti_revoked", new=AsyncMock(return_value=True)):
            result = await service.decode_token_async(token)

        assert result is None

    @pytest.mark.asyncio
    async def test_non_revoked_jti_decodes_correctly(self):
        """decode_token_async must succeed for a valid, non-revoked token."""
        service = AuthService()
        token = service.create_access_token(data={"sub": "carol", "admin": True, "role": "admin"})

        # The epoch check fails closed without Redis (#16411), so it is stubbed too.
        with (
            patch.object(_auth_mod, "is_jti_revoked", new=AsyncMock(return_value=False)),
            patch.object(_auth_mod, "is_token_revoked_by_password_change", new=AsyncMock(return_value=False)),
        ):
            result = await service.decode_token_async(token)

        assert result is not None
        assert result["sub"] == "carol"

    @pytest.mark.asyncio
    async def test_both_checks_healthy_accepts_valid_token(self):
        """Control case (#16387): with both revocation checks healthy and
        returning "not revoked", a valid token is still accepted."""
        service = AuthService()
        token = service.create_access_token(data={"sub": "dave", "admin": False, "role": "user"})

        with (
            patch.object(_auth_mod, "is_jti_revoked", new=AsyncMock(return_value=False)),
            patch.object(_auth_mod, "is_token_revoked_by_password_change", new=AsyncMock(return_value=False)),
        ):
            result = await service.decode_token_async(token)

        assert result is not None
        assert result["sub"] == "dave"

    @pytest.mark.asyncio
    async def test_jti_denylist_exception_denies_token(self):
        """#16387: when is_jti_revoked raises, decode_token_async fails
        CLOSED -- refused with 503 (store unavailable, #18892), never a fail-open pass-through."""
        service = AuthService()
        token = service.create_access_token(data={"sub": "eve", "admin": False, "role": "user"})

        with patch.object(_auth_mod, "is_jti_revoked", new=AsyncMock(side_effect=ConnectionError("redis down"))):
            with pytest.raises(fastapi.HTTPException) as exc_info:
                await service.decode_token_async(token)

        assert exc_info.value.status_code == fastapi.status.HTTP_503_SERVICE_UNAVAILABLE

    @pytest.mark.asyncio
    async def test_password_epoch_exception_denies_token(self):
        """#16387: when is_token_revoked_by_password_change raises,
        decode_token_async fails CLOSED -- 503 (#18892), never a fail-open pass-through."""
        service = AuthService()
        token = service.create_access_token(data={"sub": "frank", "admin": False, "role": "user"})

        with (
            patch.object(_auth_mod, "is_jti_revoked", new=AsyncMock(return_value=False)),
            patch.object(
                _auth_mod,
                "is_token_revoked_by_password_change",
                new=AsyncMock(side_effect=TimeoutError("redis timed out")),
            ),
        ):
            with pytest.raises(fastapi.HTTPException) as exc_info:
                await service.decode_token_async(token)

        assert exc_info.value.status_code == fastapi.status.HTTP_503_SERVICE_UNAVAILABLE

    @pytest.mark.asyncio
    async def test_a_real_epoch_store_error_denies_token(self):
        """#16659: the epoch store's own Redis read raising reaches the REAL
        get_password_epoch, which raises RevocationCheckUnavailable, and
        decode_token_async denies (503, #18892). Unlike the test above, nothing between
        decode_token_async and the Redis client is mocked."""
        service = AuthService()
        token = service.create_access_token(data={"sub": "grace", "admin": False, "role": "user"})

        with (
            patch.object(_auth_mod, "is_jti_revoked", new=AsyncMock(return_value=False)),
            _epoch_store_answering(error=ConnectionError("redis refused")),
        ):
            with pytest.raises(fastapi.HTTPException) as exc_info:
                await service.decode_token_async(token)

        assert exc_info.value.status_code == fastapi.status.HTTP_503_SERVICE_UNAVAILABLE

    @pytest.mark.asyncio
    async def test_a_healthy_epoch_store_with_no_marker_accepts_token(self):
        """Control for the test above: the same wiring with a store that answers
        "no marker" admits the token, so the 401 there comes from the Redis
        error, not from the fake failing to reach the real helper."""
        service = AuthService()
        token = service.create_access_token(data={"sub": "grace", "admin": False, "role": "user"})

        with (
            patch.object(_auth_mod, "is_jti_revoked", new=AsyncMock(return_value=False)),
            _epoch_store_answering(),
        ):
            result = await service.decode_token_async(token)

        assert result is not None
        assert result["sub"] == "grace"


def _epoch_store_answering(error: Exception | None = None):
    """Patch the REAL password-epoch module's Redis client with one whose get()
    returns no marker, or raises *error* (#16659)."""
    import autobot_shared.user_management.password_epoch as password_epoch_mod

    client = MagicMock()
    client.get = AsyncMock(return_value=None, side_effect=error)
    return patch.object(password_epoch_mod, "get_async_redis_client", AsyncMock(return_value=client))


# ---------------------------------------------------------------------------
# token_denylist: bounded Redis access + negative cache (#11443)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# create_user duplicate check is case-insensitive (#18715)
# ---------------------------------------------------------------------------


class _Lowered:
    """Stand-in for ``func.lower(User.username)``: ``== name`` records a case-folded predicate."""

    def __eq__(self, other):
        return ("lower_eq", other)


class _FakeSelect:
    def where(self, predicate):
        self.predicate = predicate
        return self

    def limit(self, count):
        self.row_limit = count
        return self


def _answer_from(usernames):
    """Answer ``execute`` as the DB would: only a case-folded predicate matches ``Mixed`` for ``mixed``."""

    def answer(stmt):
        kind, wanted = stmt.predicate if isinstance(stmt.predicate, tuple) else ("exact", None)
        hits = [object() for u in usernames if kind == "lower_eq" and u.lower() == wanted]
        return FakeResult(hits[: getattr(stmt, "row_limit", None)])

    return answer


class TestCreateUserDuplicateIgnoresCase:
    @staticmethod
    async def _create(existing, username):
        from types import SimpleNamespace

        data = SimpleNamespace(username=username, password="longenough1", is_admin=False)
        db = FakeAsyncSession(assign_ids=True, default_result=_answer_from(existing))
        fake_func = MagicMock()
        fake_func.lower.side_effect = lambda _col: _Lowered()
        with (
            patch.object(_auth_mod, "select", new=lambda _model: _FakeSelect()),
            patch.object(_auth_mod, "func", new=fake_func),
        ):
            await AuthService().create_user(db, data)
        return db

    @pytest.mark.asyncio
    async def test_existing_mixed_case_row_blocks_lowercase_name(self):
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc:
            await self._create(["Mixed"], "mixed")
        assert exc.value.status_code == 400
        assert exc.value.detail == "Username already exists"

    @pytest.mark.asyncio
    async def test_two_stored_case_variants_still_return_400(self):
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc:
            await self._create(["mixed", "Mixed"], "mixed")
        assert exc.value.status_code == 400

    @pytest.mark.asyncio
    async def test_distinct_name_is_created(self):
        db = await self._create(["Mixed"], "other")
        assert len(db.added) == 1
