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
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import column

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_sso_service import SSOService, _make_full_provider, _sso_mod  # noqa: E402


def _user_with_real_email_column() -> SimpleNamespace:
    """The conftest stubs the models, so give the lookup a real SQL column to build its predicate on."""
    return SimpleNamespace(email=column("email"))


def _compared_with(select: MagicMock) -> set[str]:
    """The strings ``lower(email)`` was compared with in the WHERE the service built (#18395, #23040)."""
    params = select.return_value.where.call_args.args[0].compile().params
    flat = [x for v in params.values() for x in (v if isinstance(v, (list, tuple)) else [v])]
    return {x for x in flat if isinstance(x, str)}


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
            patch.object(_sso_mod, "User", _user_with_real_email_column()),
        ):
            assert await service._find_user_by_email(variant) is existing
        assert "bob@corp.com" in _compared_with(select)
        execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_legacy_eszett_row_is_linked_not_cloned(self):
        """#23040: SQL ``lower()`` keeps the eszett of a legacy ``Straße@corp.com`` row, so the casefolded form alone
        (``strasse@corp.com``) never matched it and SSO created a second account. Its lower() form is compared too."""
        service, _ = _service(MagicMock(email="Straße@corp.com"))
        select = MagicMock()
        with (
            patch.object(_sso_mod, "select", select),
            patch.object(_sso_mod, "User", _user_with_real_email_column()),
        ):
            await service._find_user_by_email("Straße@corp.com")
        assert {"strasse@corp.com", "straße@corp.com"} <= _compared_with(select)

    @pytest.mark.asyncio
    async def test_a_new_account_stores_the_normalised_email(self):
        service, _ = _service(None)
        provider = _make_full_provider({}, uuid.uuid4())
        with patch.object(_sso_mod, "User") as user_cls:
            await service._create_sso_user(provider, {"email": "Ｂｏｂ@Corp.com", "username": "bob"})
        assert user_cls.call_args.kwargs["email"] == "bob@corp.com"
