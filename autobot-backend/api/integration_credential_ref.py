# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Credential-by-reference for the CI/CD and cloud integration routes (#22637, #13643 AC1).

Owner decision 2026-12-14, option (A): one header, ``X-Credential-Ref``, names a vault secret. The
stored value is JSON in the shape the integration already accepts. A caller may name only a secret
that one of ITS OWN companies' vaults holds, tagged ``integration:<kind>``. The value is read through
the secrets coordinator (vault grant AND the secret's own scope) and every read leaves an access
record (``secrets_access_log``: the secret id and the accessor, never a name or a value). A missing,
revoked, expired, wrong-company, untagged or unreadable secret is one fixed 403. The record's
actor is the secret's owner and its ``reader_id`` is the calling user, so a company-vault secret read
by another member says who read it.

A refusal before any secret is found (no match, ambiguous, or another company) is logged only: there
is no secret id to record. A value that fails ``_parse_stored`` after a granted read is recorded as
granted (the read happened) and then refused with 403.

Resolution is a FastAPI dependency, so its refusal is raised before a route body's own
``except Exception`` could turn it into a 500.
"""

from __future__ import annotations

import json
import uuid
from typing import Annotated, Any

from fastapi import Depends, Header, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.envelope_secrets import get_coordinator, principal
from api.integration_credential_headers import (
    HEADER_CREDENTIAL_REF,
    INTEGRATION_SCOPE_PREFIX,
    KIND_CICD,
    KIND_CLOUD,
)
from autobot_shared.http_refusal import fixed_refusal
from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import is_credential_field
from autobot_shared.secrets_vault import VaultKind
from integrations.base import IntegrationConfig
from models.secret import Secret
from services.envelope_secrets_service import SecretAccessError, SecretNotFoundError
from services.secrets_access_log import record_secret_access
from services.secrets_coordinator import SecretsCoordinator
from services.secrets_principal_resolver import resolve_principal_facts
from user_management.request_session import get_session

logger = get_logger(__name__)

#: The credential fields a cloud secret may carry: the shape ``IntegrationConfig`` takes, classified by the
#: shared vocabulary rather than listed here (#17337).
CLOUD_FIELDS = tuple(name for name in IntegrationConfig.model_fields if is_credential_field(name))


def _refused():
    return fixed_refusal(status.HTTP_403_FORBIDDEN)


async def _find_company_secret(
    session: AsyncSession, coordinator: SecretsCoordinator, user_id: uuid.UUID, permissions: set[str], ref: str
) -> Secret | None:
    """The one secret named *ref* in the caller's company vaults; ``None`` if absent or ambiguous.

    Looked up through the coordinator, so only a secret this principal may read is a candidate (#17773).
    """
    facts = await resolve_principal_facts(session, user_id, permissions)
    company_vaults = {v.to_str() for v in facts.accessible_vaults() if v.kind is VaultKind.COMPANY}
    readable = await coordinator.list(session, user_id=user_id, permissions=permissions)
    found = [s for s in readable if s.name == ref and s.owner_vault in company_vaults]
    return found[0] if len(found) == 1 else None


def _usable_for(secret: Secret, kind: str) -> bool:
    """Whether *secret* is a live, unexpired envelope secret tagged ``integration:<kind>``."""
    if secret.sealed_value is None or not secret.is_live or secret.is_expired:
        return False
    return f"{INTEGRATION_SCOPE_PREFIX}{kind}" in (secret.tags or [])


def _record(secret: Secret, accessor: str, reader: uuid.UUID, *, granted: bool) -> None:
    """One access record: the secret's owner as the acting principal, the calling user as the reader."""
    record_secret_access(
        secret.id, accessor=accessor, actor_id=str(secret.owner_id), granted=granted, reader_id=str(reader)
    )


async def read_credential_ref(
    session: AsyncSession,
    coordinator: SecretsCoordinator,
    *,
    user_id: uuid.UUID,
    permissions: set[str],
    kind: str,
    ref: str | None,
) -> dict[str, Any]:
    """The stored JSON object of the secret *ref* names for *kind*; a 403 for anything else."""
    if not ref:
        raise _refused()
    secret = await _find_company_secret(session, coordinator, user_id, permissions, ref)
    if secret is None:
        logger.warning("Integration credential ref refused: no such secret for %s", kind)
        raise _refused()
    accessor = f"{INTEGRATION_SCOPE_PREFIX}{kind}"
    if not _usable_for(secret, kind):
        _record(secret, accessor, user_id, granted=False)
        raise _refused()
    try:
        raw = await coordinator.read(session, user_id=user_id, permissions=permissions, secret_id=secret.id)
    except (SecretAccessError, SecretNotFoundError):
        _record(secret, accessor, user_id, granted=False)
        raise _refused()
    _record(secret, accessor, user_id, granted=True)
    return _parse_stored(raw, kind)


def _parse_stored(raw: bytes, kind: str) -> dict[str, Any]:
    """The stored JSON in the integration's shape; a value that is not that shape is a refusal."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        logger.warning("Integration credential ref refused: stored value is not JSON for %s", kind)
        raise _refused()
    if not isinstance(data, dict):
        raise _refused()
    if kind == KIND_CLOUD:
        data = {k: data[k] for k in CLOUD_FIELDS if k in data}
        valid = all(v is None or isinstance(v, str) for v in data.values())
    else:
        valid = all(isinstance(k, str) and isinstance(v, str) for k, v in data.items())
    if not valid:
        raise _refused()
    return data


def credentials_for(kind: str):
    """A FastAPI dependency resolving ``X-Credential-Ref`` to the stored credentials for *kind*."""

    async def resolve(
        ref: Annotated[str | None, Header(alias=HEADER_CREDENTIAL_REF)] = None,
        who: tuple[uuid.UUID, set[str]] = Depends(principal),
        session: AsyncSession = Depends(get_session),
        coordinator: SecretsCoordinator = Depends(get_coordinator),
    ) -> dict[str, Any]:
        user_id, permissions = who
        return await read_credential_ref(
            session, coordinator, user_id=user_id, permissions=permissions, kind=kind, ref=ref
        )

    return resolve


CicdCredentials = Annotated[dict[str, Any], Depends(credentials_for(KIND_CICD))]
CloudCredentials = Annotated[dict[str, Any], Depends(credentials_for(KIND_CLOUD))]
