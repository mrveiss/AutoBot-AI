# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A JIT-provisioned SSO user obeys the reserved-name rule (#22420).

Drives the real service loaded by ``test_sso_service``'s bootstrap; the fixtures are imported from it.
"""

import sys
import uuid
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
        provider = _make_full_provider({}, uuid.uuid4())
        with pytest.raises(SSOAuthenticationError, match="reserved"):
            await service._link_or_create_user(provider, "ext", {"email": "a@b.com", "username": name})
        session.add.assert_not_called()
        service._create_sso_link.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_idp_style_username_is_provisioned(self):
        service, session = self._service()
        provider = _make_full_provider({}, uuid.uuid4())
        with patch.object(_sso_mod, "User") as user_cls:
            user = await service._link_or_create_user(
                provider, "ext", {"email": "user@corp.com", "username": "user@corp.com"}
            )
        assert user is user_cls.return_value
        session.add.assert_called_once()
        service._create_sso_link.assert_awaited_once()
