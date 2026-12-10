# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An SSO email links to the existing account across case and compatibility forms (#18395).

Drives the real service loaded by ``test_sso_service``'s bootstrap, whose ``select``/``func`` are conftest stubs.
No database runs: the comparison is ``lower(column) == <normalised input>``, so a recording column stands in for
``lower(column)`` and the value it is compared with is the proof.
"""

import sys
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_sso_service import SSOService, _make_full_provider, _sso_mod  # noqa: E402


class _LoweredColumn:
    """Stands in for ``func.lower(column)``: ``== value`` records the value it was compared with."""

    def __eq__(self, other):
        return ("lower(email) ==", other)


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
        select = MagicMock()
        with (
            patch.object(_sso_mod, "select", select),
            patch.object(_sso_mod, "func", MagicMock(lower=lambda _c: _LoweredColumn())),
        ):
            assert await service._find_user_by_email(variant) is existing
        assert select.return_value.where.call_args.args[0] == ("lower(email) ==", "bob@corp.com")
        execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_new_account_stores_the_normalised_email(self):
        service, _ = _service(None)
        provider = _make_full_provider({}, uuid.uuid4())
        with patch.object(_sso_mod, "User") as user_cls:
            await service._create_sso_user(provider, {"email": "Ｂｏｂ@Corp.com", "username": "bob"})
        assert user_cls.call_args.kwargs["email"] == "bob@corp.com"
