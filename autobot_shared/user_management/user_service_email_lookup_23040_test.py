# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The email lookup matches a legacy row by the form SQL ``lower()`` gave it, not only the casefolded form (#23040).

``normalize_email`` casefolds (``ß`` becomes ``ss``) but SQL ``lower(column)`` cannot, so a row stored as
``Straße@corp.com`` compares as ``straße@corp.com`` and the folded input ``strasse@corp.com`` never equalled it.
"""

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import DateTime, Uuid, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from autobot_shared.user_management.base_service import TenantContext
from autobot_shared.user_management.email_normalization import email_match_forms, normalize_email
from autobot_shared.user_management.user_service import UserService


class _Base(DeclarativeBase):
    pass


class _User(_Base):
    """``UserCore`` is abstract (never mapped), so ``select`` needs a concrete model carrying the looked-up columns."""

    __tablename__ = "users_23040"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    email: Mapped[str] = mapped_column()
    username: Mapped[str] = mapped_column()
    deleted_at: Mapped[object] = mapped_column(DateTime, nullable=True)


class _Bound(UserService):
    user_model = _User

    def _user_with_roles(self, include_deleted: bool = False):
        """The eager role load needs the full ``User`` relationships; the predicate under test does not."""
        query = select(_User)
        return query if include_deleted else query.where(_User.deleted_at.is_(None))


def _service(rows=()) -> tuple[_Bound, AsyncMock]:
    execute = AsyncMock(return_value=MagicMock(scalars=lambda: MagicMock(all=lambda: list(rows), first=lambda: None)))
    return _Bound(MagicMock(execute=execute), TenantContext()), execute


def _compared_values(execute: AsyncMock) -> set[str]:
    """The strings the one statement the service issued compares ``lower(column)`` against."""
    params = execute.await_args.args[0].compile().params
    flat = [item for value in params.values() for item in (value if isinstance(value, (list, tuple)) else [value])]
    return {item for item in flat if isinstance(item, str)}


def _sql_lower(stored: str) -> str:
    """What ``lower(column)`` holds for a stored value (Python's ``str.lower`` is the same simple lowercasing)."""
    return stored.lower()


@pytest.mark.parametrize(
    "stored",
    [
        "Straße@corp.com",  # a legacy row, written before normalisation: lower() keeps the eszett
        "straße@corp.com",
        "STRASSE@corp.com",  # a row written with the folded spelling
        "strasse@corp.com",  # a row written through normalize_email
    ],
)
def test_a_lookup_by_the_eszett_spelling_matches_every_stored_spelling(stored):
    assert _sql_lower(stored) in email_match_forms("Straße@corp.com")


def test_the_normalised_form_is_always_one_of_the_compared_forms():
    for raw in ("Bob@Corp.COM", "Ｂｏｂ@corp.com", "  bob@corp.com\n", "Straße@corp.com"):
        assert normalize_email(raw) in email_match_forms(raw)


def test_forms_are_derived_from_the_one_normaliser_and_have_no_duplicates():
    assert email_match_forms("bob@corp.com") == ("bob@corp.com",)
    assert email_match_forms("Straße@corp.com") == ("strasse@corp.com", "straße@corp.com")


@pytest.mark.asyncio
async def test_the_lookup_statement_compares_lower_column_with_both_forms():
    service, execute = _service()

    await service.get_user_by_email("Straße@corp.com")

    assert _compared_values(execute) >= {"strasse@corp.com", "straße@corp.com"}


@pytest.mark.asyncio
async def test_the_duplicate_check_before_account_creation_sees_a_legacy_eszett_row():
    service, execute = _service()

    await service._find_by_email_or_username("Straße@corp.com", "straus")

    assert {"strasse@corp.com", "straße@corp.com", "straus"} <= _compared_values(execute)


@pytest.mark.asyncio
async def test_a_username_lookup_is_unchanged_a_plain_lower():
    service, execute = _service()

    await service.get_user_by_username("Bob")

    assert _compared_values(execute) == {"bob"}


def test_the_shared_predicate_is_what_every_lookup_site_uses():
    """One home: the three lookups (user service, SLM SSO, person link) all build ``email_matches``."""
    from sqlalchemy import column

    from autobot_shared.user_management.email_normalization import email_matches

    params = email_matches(column("email"), "Straße@corp.com").compile().params
    values = {item for value in params.values() for item in (value if isinstance(value, list) else [value])}
    assert values == {"strasse@corp.com", "straße@corp.com"}
