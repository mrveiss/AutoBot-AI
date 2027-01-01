# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may see and decide an approval of a given source (#13421).

The general rule of ``ApprovalGateService.visibility`` is "the row's ``owner_user``, or an admin".
Some surfaces are stricter, and moving them into the one record must not widen them: a source listed
here is for administrators only, whatever ``owner_user`` says. Such a row may also have no owner,
for a run nobody started by hand.

A constant, not a runtime registration: a process that never imported the emitter applies the same
rule as one that did.
"""

from __future__ import annotations

from sqlalchemy import or_

from models.approval import Approval, ApprovalSource

ADMIN_ONLY_SOURCES: frozenset[str] = frozenset(
    {ApprovalSource.AUTORESEARCH.value, ApprovalSource.SKILL_GOVERNANCE.value}
)

#: Sources whose rows the system files, for a run or a governance check. Nobody is there to revise one:
#: sent back for revision it would wait for a resubmit that never comes, so it is approved or rejected.
NO_REVISION_SOURCES: frozenset[str] = frozenset(
    {ApprovalSource.AUTORESEARCH.value, ApprovalSource.SKILL_GOVERNANCE.value}
)


def refuse_revision_without_reviser(source: str | None) -> None:
    """Raise ``ValueError`` when nobody could revise and resubmit an approval of *source*."""
    if source in NO_REVISION_SOURCES:
        raise ValueError(f"an approval of source {source!r} cannot be sent back for revision: nobody revises it")


def is_admin_only_source(source: str | None) -> bool:
    """Whether only an administrator may see and decide an approval of *source*."""
    return source in ADMIN_ONLY_SOURCES


def open_to_non_admins_clause():
    """WHERE clause dropping the admin-only sources from what a non-admin reads."""
    return or_(Approval.source.is_(None), Approval.source.not_in(sorted(ADMIN_ONLY_SOURCES)))
