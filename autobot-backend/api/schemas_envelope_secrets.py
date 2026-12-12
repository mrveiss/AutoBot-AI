# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response and request models for the envelope secrets access and dependency routes.

Split out of ``api/envelope_secrets.py`` (#22627) so that file stays under the size ceiling; the
router re-imports every name, so ``api.envelope_secrets.<Model>`` keeps resolving.
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel


class VaultAccessOut(BaseModel):
    vault: str
    kind: str
    id: str | None
    members: list[str]


class SecretAccessOut(BaseModel):
    secret_id: str
    owner_vault: str
    grants: list[VaultAccessOut]
    effective_users: list[str]

    @classmethod
    def of(cls, report) -> "SecretAccessOut":
        return cls(
            secret_id=report.secret_id,
            owner_vault=report.owner_vault,
            grants=[VaultAccessOut(vault=g.vault, kind=g.kind, id=g.id, members=g.members) for g in report.grants],
            effective_users=report.effective_users,
        )


class RegisterDependencyBody(BaseModel):
    """(#10088 Task 8.2) A consumer that depends on the secret."""

    dependent_kind: str
    dependent_id: str
    company_id: uuid.UUID | None = None


class DependentOut(BaseModel):
    dependent_kind: str
    dependent_id: str
    company_id: str | None

    @classmethod
    def of_one(cls, dep) -> "DependentOut":
        return cls(
            dependent_kind=dep.dependent_kind,
            dependent_id=dep.dependent_id,
            company_id=str(dep.company_id) if dep.company_id else None,
        )


class SecretDependenciesOut(BaseModel):
    secret_id: str
    dependents: list[DependentOut]

    @classmethod
    def of(cls, secret_id: uuid.UUID, deps) -> "SecretDependenciesOut":
        return cls(secret_id=str(secret_id), dependents=[DependentOut.of_one(d) for d in deps])
