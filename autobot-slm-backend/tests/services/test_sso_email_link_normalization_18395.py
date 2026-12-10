# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An SSO email links to the existing account across case and compatibility forms (#18395).

Drives the real service loaded by ``test_sso_service``'s bootstrap. No database runs: the executed statement is
captured and its bound email is the proof, since the comparison is ``lower(column) == <normalised input>``.
"""

import sys
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_sso_service import SSOService, _make_full_provider, _sso_mod  # noqa: E402


def _service(existing) -> tuple[SSOService, AsyncMock]:
    result = MagicMock()
    result.scalars.return_value.all.return_value = [existing]
    execute = AsyncMock(return_value=result)
    return SSOService(session=MagicMock(execute=execute, add=MagicMock(), flush=AsyncMock())), execute


class TestEmailLinkLookupNormalises:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("variant", ["Bob@Corp.COM", "Ｂｏｂ@corp.com", " bob@corp.com "])
    async def test_a_variant_finds_the_existing_account(self, variant):
        existing = MagicMock(email="bob@corp.com")
        service, execute = _service(existing)
        assert await service._find_user_by_email(variant) is existing
        assert "bob@corp.com" in execute.await_args.args[0].compile().params.values()

    @pytest.mark.asyncio
    async def test_a_new_account_stores_the_normalised_email(self):
        service, _ = _service(None)
        provider = _make_full_provider({}, uuid.uuid4())
        with patch.object(_sso_mod, "User") as user_cls:
            await service._create_sso_user(provider, {"email": "Ｂｏｂ@Corp.com", "username": "bob"})
        assert user_cls.call_args.kwargs["email"] == "bob@corp.com"
