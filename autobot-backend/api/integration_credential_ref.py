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

An integration secret is used only for the host it was saved for (#23177). The CI/CD routes send
credentials to the ``base_url`` of the request, so the stored JSON names that host in ``allowed_host``
(``host`` or ``host:port`` means https; for http the scheme is written out). It is sealed with the
credentials: only who may write the secret sets it, and nothing in the request supplies it. A route
gets the credentials only by naming its target (``HostBoundCredentials.for_target``). Cloud routes
need no ``allowed_host``: their hosts are fixed by code (AWS, whose region
``api/integration_cloud.py`` checks; Azure; GCP).

Resolution is a FastAPI dependency, so its refusal is raised before a route body's own
``except Exception`` could turn it into a 500.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from yarl import URL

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
from llc.deps import get_session
from models.secret import Secret
from services.envelope_secrets_service import SecretAccessError, SecretNotFoundError
from services.secrets_access_log import record_secret_access
from services.secrets_coordinator import SecretsCoordinator
from services.secrets_principal_resolver import resolve_principal_facts

logger = get_logger(__name__)

#: The credential fields a cloud secret may carry: the shape ``IntegrationConfig`` takes, classified by the
#: shared vocabulary rather than listed here (#17337).
CLOUD_FIELDS = tuple(name for name in IntegrationConfig.model_fields if is_credential_field(name))


#: The stored JSON field naming the one host a CI/CD secret may be sent to (#23177).
ALLOWED_HOST_FIELD = "allowed_host"
#: Optional stored JSON field: a cloud secret that names its provider is refused for any other (#23177).
CLOUD_PROVIDER_FIELD = "provider"
HOST_NOT_SET = "Forbidden: set allowed_host in this integration secret to the host it is for"


def _refused():
    return fixed_refusal(status.HTTP_403_FORBIDDEN)


def _host_name(url: URL) -> str:
    """The host as the HTTP client will dial it (lower case, IDNA), without the root dot."""
    return (url.raw_host or "").removesuffix(".")


def host_is_bound(allowed_host: str, target_url: str) -> bool:
    """Whether *target_url* is on exactly the scheme, host and port *allowed_host* names.

    ``host`` or ``host:port`` means https; ``http://`` must be written out. Without a port only the
    scheme's default port is admitted, and a target with user info in it never is. Parsed with
    ``yarl``, the parser the HTTP client uses.
    """
    try:
        bound = URL(allowed_host if "://" in allowed_host else f"https://{allowed_host}")
        target = URL(target_url)
        bare = bound.raw_user is None and bound.raw_path in ("", "/") and not bound.query_string
        if not bare or bound.fragment or bound.scheme not in ("http", "https") or target.scheme != bound.scheme:
            return False
        if target.raw_user is not None or target.raw_password is not None:
            return False
        if not _host_name(bound) or _host_name(bound) != _host_name(target):
            return False
        if bound.explicit_port is None:
            return target.is_default_port()
        return target.port == bound.explicit_port
    except ValueError:  # not a URL, or not a port number
        return False


@dataclass(frozen=True)
class HostBoundCredentials:
    """Stored credentials that are handed out only for the host the secret names (#23177)."""

    _stored: dict[str, Any] = field(repr=False)
    secret_id: uuid.UUID
    reader_id: uuid.UUID

    def for_target(self, target_url: str) -> dict[str, Any]:
        """The credentials to send to *target_url*; the fixed 403 when the secret is not for its host."""
        allowed_host = self._stored.get(ALLOWED_HOST_FIELD)
        if not allowed_host:
            self._log_refusal("the secret names no host")
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=HOST_NOT_SET)
        if not host_is_bound(allowed_host, target_url):
            self._log_refusal("the secret is not for the target host")
            raise _refused()
        return {name: value for name, value in self._stored.items() if name != ALLOWED_HOST_FIELD}

    def _log_refusal(self, reason: str) -> None:
        """Ids only: never a host or a value."""
        logger.warning(
            "Integration credential ref refused: %s (secret %s, caller %s)", reason, self.secret_id, self.reader_id
        )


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
) -> tuple[uuid.UUID, dict[str, Any]]:
    """The id and stored JSON object of the secret *ref* names for *kind*; a 403 for anything else."""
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
    return secret.id, _parse_stored(raw, kind)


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
        data = {k: data[k] for k in (*CLOUD_FIELDS, CLOUD_PROVIDER_FIELD) if k in data}
        valid = all(v is None or isinstance(v, str) for v in data.values())
    else:
        valid = all(isinstance(k, str) and isinstance(v, str) for k, v in data.items())
    if not valid:
        raise _refused()
    return data


def credentials_for(kind: str):
    """A FastAPI dependency resolving ``X-Credential-Ref`` for *kind*; CI/CD gets them host-bound."""

    async def resolve(
        ref: Annotated[str | None, Header(alias=HEADER_CREDENTIAL_REF)] = None,
        who: tuple[uuid.UUID, set[str]] = Depends(principal),
        session: AsyncSession = Depends(get_session),
        coordinator: SecretsCoordinator = Depends(get_coordinator),
    ) -> dict[str, Any] | HostBoundCredentials:
        user_id, permissions = who
        secret_id, stored = await read_credential_ref(
            session, coordinator, user_id=user_id, permissions=permissions, kind=kind, ref=ref
        )
        return HostBoundCredentials(stored, secret_id, user_id) if kind == KIND_CICD else stored

    return resolve


CicdCredentials = Annotated[HostBoundCredentials, Depends(credentials_for(KIND_CICD))]
CloudCredentials = Annotated[dict[str, Any], Depends(credentials_for(KIND_CLOUD))]
