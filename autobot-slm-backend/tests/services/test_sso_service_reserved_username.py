# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A JIT-provisioned SSO user obeys the reserved-name rule (#22420).

Drives the real service loaded by ``test_sso_service``'s bootstrap; the fixtures are imported from it.
"""

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_sso_service import SSOAuthenticationError, SSOService, _make_full_provider, _sso_mod  # noqa: E402


class TestJitProvisioningRefusesReservedUsernames:
    """A JIT-provisioned SSO user obeys the same reserved-name rule as every other writer (#22420)."""

    def _service(self) -> tuple[SSOService, MagicMock]:
        session = MagicMock()
        session.add = MagicMock()
        session.flush = AsyncMock()
        service = SSOService(session=session)
        service._find_user_by_email = AsyncMock(return_value=None)  # type: ignore[assignment]
        service._create_sso_link = AsyncMock()  # type: ignore[assignment]
        return service, session

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["default", "DEFAULT"])
    async def test_a_reserved_idp_username_is_refused_with_no_rows_written(self, name):
        service, session = self._service()
        provider = _make_full_provider({}, None)
        with pytest.raises(SSOAuthenticationError, match="reserved"):
            await service._link_or_create_user(provider, "ext", {"email": "a@b.com", "username": name})
        session.add.assert_not_called()
        service._create_sso_link.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_account_beyond_the_user_limit_is_refused_with_no_rows_written(self):
        """#24104: the rule itself is tested on a database, in the backend's ``user_limit_24104_test.py``."""
        service, session = self._service()
        provider, identity = _make_full_provider({}, "the-org"), {"email": "a@b.com", "username": "ada"}
        refusal = AsyncMock(return_value="This organization has reached its user limit (5 active users).")
        with (
            patch.object(_sso_mod.account_policy, "new_account_refusal", refusal),
            pytest.raises(SSOAuthenticationError, match="user limit"),
        ):
            await service._link_or_create_user(provider, "ext", identity)
        refusal.assert_awaited_once_with(session, _sso_mod.User, "the-org", identity)
        session.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_idp_style_username_is_provisioned(self):
        service, session = self._service()
        provider = _make_full_provider({}, None)
        with patch.object(_sso_mod, "User") as user_cls:
            user = await service._link_or_create_user(
                provider, "ext", {"email": "user@corp.com", "username": "user@corp.com"}
            )
        assert user is user_cls.return_value
        session.add.assert_called_once()
        service._create_sso_link.assert_awaited_once()


class TestJitVerifiedFlagFollowsTheIdpClaim:
    """The JIT account's ``is_verified`` is the IdP's ``email_verified`` assertion, absent meaning false."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("claims", "expected"),
        [({"email_verified": True}, True), ({"email_verified": False}, False), ({}, False)],
        ids=["true", "false", "absent"],
    )
    async def test_is_verified_follows_email_verified(self, claims, expected):
        session = MagicMock(add=MagicMock(), flush=AsyncMock())
        service = SSOService(session=session)
        provider = _make_full_provider({}, None)
        with patch.object(_sso_mod, "User") as user_cls:
            await service._create_sso_user(provider, {"email": "u@corp.com", "username": "u@corp.com", **claims})
        assert user_cls.call_args.kwargs["is_verified"] is expected


class TestAmbiguousEmailIsRefused:
    """Case-variant duplicate emails must never pick an arbitrary account to sign in to."""

    @staticmethod
    def _service(rows: list) -> tuple[SSOService, MagicMock]:
        session = MagicMock()
        session.execute = AsyncMock(
            return_value=MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=rows))))
        )
        return SSOService(session=session), session

    @pytest.mark.asyncio
    async def test_two_matches_are_refused(self):
        service, _ = self._service([MagicMock(), MagicMock()])
        with pytest.raises(SSOAuthenticationError, match="ambiguous email"):
            await service._find_user_by_email("A@b.com")

    @pytest.mark.asyncio
    async def test_one_match_is_returned_and_none_is_none(self):
        only = MagicMock()
        assert await self._service([only])[0]._find_user_by_email("a@b.com") is only
        assert await self._service([])[0]._find_user_by_email("a@b.com") is None
