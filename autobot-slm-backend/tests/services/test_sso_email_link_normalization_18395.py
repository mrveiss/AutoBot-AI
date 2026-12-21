# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An SSO email links to the existing account across case and compatibility forms (#18395).

Drives the real service loaded by ``test_sso_service``'s bootstrap, whose ``select`` is a conftest stub, and the
shared ``email_matches``, whose ``sqlalchemy`` is that stub too (the SLM conftest replaces the package).
No database runs: the comparison is ``lower(column) IN <match forms>``, so a recording ``lower()`` stands in for
``func.lower(column)`` and the forms it is compared with are the proof.
"""

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_sso_service import SSOService, _make_full_provider, _sso_mod  # noqa: E402


class _LoweredColumn:
    """Stands in for ``func.lower(column)``: ``in_(forms)`` records the forms it was compared with."""

    def in_(self, forms):
        return ("lower(email) in", set(forms))


def _stubbed_sql():
    """The stubbed ``sqlalchemy`` has no real ``func``: give the shared predicate a recording ``lower``.

    Patched in the globals ``sso_service``'s own ``email_matches`` resolves ``func`` from, not on an imported
    module object: another test's ``sys.modules`` purge can leave this file holding a second copy of
    ``email_normalization`` that the service never calls.
    """
    return patch.dict(_sso_mod.email_matches.__globals__, {"func": SimpleNamespace(lower=lambda _c: _LoweredColumn())})


def _compared_with(select: MagicMock) -> set[str]:
    """The strings ``lower(email)`` was compared with in the WHERE the service built (#18395, #23040)."""
    label, forms = select.return_value.where.call_args.args[0]
    assert label == "lower(email) in"
    return forms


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
            patch.object(_sso_mod, "User", MagicMock()),
            _stubbed_sql(),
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
            patch.object(_sso_mod, "User", MagicMock()),
            _stubbed_sql(),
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
