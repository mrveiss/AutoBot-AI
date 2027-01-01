# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Attach and resolve credential references on a role (#14221 step 4).

Stores ``secret_id`` only — never a value. Plaintext stays behind
``SecretService``, which owns decryption, revocation and the audit trail.

Two properties carry the design:

* **Revocation is honoured at read time.** ``list_active_for_role`` joins
  ``llc_secrets`` and excludes ``revoked_at IS NOT NULL``. Filtering only when
  attaching would leave a revoked credential reachable through the role for as
  long as the attachment row survived, which is exactly what revocation exists
  to prevent.
* **The company boundary is crossed in one place, explicitly.**
  ``llc_roles``/``organizations`` key companies as ``UUID``; ``llc_secrets``
  keys them as ``String(255)`` (#14312). Rather than scatter coercions, this
  module converts once in :func:`_secret_company_key` and says why.
"""

from __future__ import annotations

import uuid
from typing import List

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.role_credential import LLCRoleCredential
from ..models.secret import LLCSecret
from .company_os.errors import CompanyOsError, CompanyOsNotFound
from .role_attachment import RoleAttachmentService


def _secret_company_key(company_id: uuid.UUID) -> str:
    """Render a company id the way ``llc_secrets`` stores it.

    ``LLCSecret.company_id`` is ``String(255)`` while every table in this step
    uses ``UUID`` — the split tracked in #14312. Comparing a ``uuid.UUID``
    against the string column would not match, and a scoping predicate that
    matches nothing is indistinguishable from one that works. The conversion is
    therefore explicit, named, and confined to this one function so the
    eventual type migration has a single site to delete.
    """
    return str(company_id)


class RoleCredentialService(RoleAttachmentService):
    """Company-scoped attachment of secret references to roles."""

    model = LLCRoleCredential
    key = "secret_id"
    kind = "role_credential"
    noun = "secret"

    async def _require_secret(self, session: AsyncSession, company_id: uuid.UUID, secret_id: uuid.UUID) -> None:
        """The secret must exist in this company and not be revoked.

        A revoked secret is refused with its own message rather than folded into
        "not found": the caller needs to distinguish "no such credential" from
        "that credential was withdrawn", because only the second is a signal
        that something upstream changed.
        """
        result = await session.execute(
            select(LLCSecret.revoked_at).where(
                LLCSecret.id == secret_id,
                LLCSecret.company_id == _secret_company_key(company_id),
            )
        )
        row = result.first()
        if row is None:
            raise CompanyOsNotFound(f"secret {secret_id} does not exist in company {company_id}")
        if row[0] is not None:
            raise CompanyOsError(f"secret {secret_id} is revoked and cannot be attached to a role")

    async def attach(
        self,
        session: AsyncSession,
        *,
        company_id: uuid.UUID,
        role_id: uuid.UUID,
        secret_id: uuid.UUID,
        actor_user_id: uuid.UUID,
    ) -> LLCRoleCredential:
        if company_id is None or role_id is None or secret_id is None:
            raise CompanyOsError("company_id, role_id and secret_id are all required")

        await self._admit(session, company_id, role_id, actor_user_id)
        await self._require_secret(session, company_id, secret_id)
        return await self._add(session, company_id, role_id, secret_id, actor_user_id)

    async def list_for_role(
        self, session: AsyncSession, company_id: uuid.UUID, role_id: uuid.UUID
    ) -> List[LLCRoleCredential]:
        """Every attachment, including ones whose secret was later revoked.

        The administrative view — use :meth:`list_active_for_role` to decide
        what a holder may actually reach.
        """
        result = await session.execute(
            select(LLCRoleCredential)
            .where(
                LLCRoleCredential.company_id == company_id,
                LLCRoleCredential.role_id == role_id,
            )
            .order_by(LLCRoleCredential.created_at)
        )
        return list(result.scalars().all())

    async def list_active_for_role(
        self, session: AsyncSession, company_id: uuid.UUID, role_id: uuid.UUID
    ) -> List[uuid.UUID]:
        """Secret ids a holder of this role may actually reach, right now.

        Revocation is applied here rather than at attach time, so revoking a
        secret withdraws it from every role immediately with no sweep.
        """
        result = await session.execute(
            select(LLCRoleCredential.secret_id)
            .join(LLCSecret, LLCSecret.id == LLCRoleCredential.secret_id)
            .where(
                LLCRoleCredential.company_id == company_id,
                LLCRoleCredential.role_id == role_id,
                LLCSecret.company_id == _secret_company_key(company_id),
                LLCSecret.revoked_at.is_(None),
            )
            .order_by(LLCRoleCredential.secret_id)
        )
        return list(result.scalars().all())

    async def active_secrets_for_role(
        self, session: AsyncSession, company_id: uuid.UUID, role_id: uuid.UUID
    ) -> List[tuple]:
        """``(secret_id, name)`` of what :meth:`list_active_for_role` reaches, ordered by id."""
        result = await session.execute(
            select(LLCSecret.id, LLCSecret.name)
            .join(LLCRoleCredential, LLCSecret.id == LLCRoleCredential.secret_id)
            .where(
                LLCRoleCredential.company_id == company_id,
                LLCRoleCredential.role_id == role_id,
                LLCSecret.company_id == _secret_company_key(company_id),
                LLCSecret.revoked_at.is_(None),
            )
            .order_by(LLCSecret.id)
        )
        return [(row[0], row[1]) for row in result.all()]
