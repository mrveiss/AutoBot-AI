# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Read path for imported credentials from the envelope store (#10088 / Task 3c-2).

Resolves a credential imported from the legacy SQLite store into the envelope
store via the ``imported_from_sqlite`` marker the 3c-1 import stamped, and decrypts it
through the owner's user vault. Lives in the service layer (not the heavy
``knowledge.connectors`` package) so it imports cleanly in the minimal migration-gate
test environment.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from autobot_shared.secrets_envelope import DecryptionError, UnsupportedFormatError
from autobot_shared.time_utils import now_utc, parse_utc_iso

logger = logging.getLogger(__name__)

#: What the vault read raises for an unreachable or unusable store (#22629): the DB layer (``SQLAlchemyError``),
#: the socket/connect layer (``OSError``), the session factory's "store not enabled" ``RuntimeError`` and the
#: crypto layer's refusals. Anything else is a programming error and must fail loudly, not disable vault-first.
_VAULT_READ_ERRORS = (SQLAlchemyError, OSError, RuntimeError, DecryptionError, UnsupportedFormatError)


async def _imported_row(session, secret_id: str, owner_id: str):
    """The active envelope row marked as the import of legacy *secret_id* for *owner_id*, or ``None``."""
    from models.secret import Secret  # local import: the ORM model stays off the minimal migration-gate import path

    try:
        owner_uuid = uuid.UUID(str(owner_id))
    except ValueError:
        return None  # owner isn't a uuid → cannot match an imported row
    marker = Secret.extra_data["imported_from_sqlite"].astext
    query = select(Secret).where(marker == str(secret_id), Secret.owner_id == owner_uuid, Secret.is_active.is_(True))
    return (await session.execute(query)).scalars().first()


async def _decrypt_imported(session, row, secret_id: str, owner_id: str, root_key: bytes) -> bytes | None:
    """Decrypt *row* through the owner's user vault; ``None`` (logged) when the envelope read is unusable."""
    from autobot_shared.secrets_vault import VaultKind, VaultRef
    from services.envelope_secrets_service import EnvelopeSecretsService, SecretAccessError, SecretNotFoundError

    unusable = (SecretAccessError, SecretNotFoundError, DecryptionError, UnsupportedFormatError, KeyError, ValueError)
    try:
        return await EnvelopeSecretsService(root_key=root_key).read(
            session, secret_id=row.id, accessible_vaults={VaultRef(VaultKind.USER, str(owner_id))}
        )
    except unusable as exc:
        logger.warning(
            "Envelope read unusable for imported secret %s (owner %s): %s — falling back",
            secret_id,
            owner_id,
            type(exc).__name__,
        )
        return None


async def read_imported_credential_with_stamp_in_session(
    session, secret_id: str, owner_id: str, root_key: bytes
) -> tuple[dict, datetime | None] | None:
    """Resolve + decrypt an imported credential, with the vault row's ``updated_at`` (the freshness stamp).

    Matches the legacy SQLite id via the ``imported_from_sqlite`` marker the 3c-1 import stamped (scoped to
    *owner_id* for defence in depth), then decrypts through the owner's user vault. Returns ``(secret, stamp)``
    where *secret* is SecretsService-shaped (``{"created_by", "value"}``), or ``None`` to fall back to SQLite.
    Any envelope-read failure (not imported, not accessible, corrupt/partial row) returns ``None``.
    """
    row = await _imported_row(session, secret_id, owner_id)
    if row is None:
        return None  # not yet imported → SQLite fallback
    plaintext = await _decrypt_imported(session, row, secret_id, owner_id, root_key)
    if plaintext is None:
        return None
    return {"created_by": str(owner_id), "value": plaintext.decode("utf-8")}, row.updated_at


async def read_imported_credential_in_session(session, secret_id: str, owner_id: str, root_key: bytes) -> dict | None:
    """The secret half of :func:`read_imported_credential_with_stamp_in_session`, or ``None`` to fall back."""
    found = await read_imported_credential_with_stamp_in_session(session, secret_id, owner_id, root_key)
    return found[0] if found else None


class VaultStoreUnavailable(RuntimeError):
    """Which copy is served could not be read right now (the vault, or the legacy row's liveness): only "cannot be
    told", never "the legacy copy is served" (#23307)."""


async def _served_vault_copy(
    secret_id: str, owner_id: str, *, raise_unavailable: bool = False
) -> tuple[dict, datetime | None] | None:
    """The ``(secret, vault_stamp)`` the credential store serves from the vault, or ``None`` for the legacy store.

    The one decision both :func:`load_imported_credential` and :func:`served_vault_stamp` make, so they cannot drift.
    An unreachable store falls back (``None``) for ``load``; with *raise_unavailable* it raises
    :class:`VaultStoreUnavailable` instead, so a caller that must not mistake a blip for "not served" can tell.
    """
    from autobot_shared.secrets_envelope import load_root_key
    from user_management.database import get_async_session_factory

    try:
        root_key = load_root_key()
    except RuntimeError:
        return None  # envelope store not configured on this deployment

    try:
        factory = get_async_session_factory()
        async with factory() as session:
            found = await read_imported_credential_with_stamp_in_session(session, secret_id, owner_id, root_key)
    except _VAULT_READ_ERRORS as exc:  # an unreachable or unusable store falls back, logged; a code bug propagates
        logger.warning("Vault read unavailable (%s) -- falling back to the legacy store", type(exc).__name__)
        if raise_unavailable:
            raise VaultStoreUnavailable(type(exc).__name__) from exc
        return None
    if found is None:
        return None
    return found if await _legacy_allows_vault_copy(secret_id, found[1], raise_unavailable=raise_unavailable) else None


async def load_imported_credential(secret_id: str, owner_id: str) -> dict | None:
    """Acquire a session and read an imported credential from the envelope store.

    Returns ``None`` to fall back to the legacy store when the envelope store is not configured
    (root key unset) or cannot be reached (#22629: the vault read is on by default), and when the
    legacy row is revoked, expired, absent, or newer than the vault copy (#10337).
    See :func:`read_imported_credential_with_stamp_in_session`.
    """
    found = await _served_vault_copy(secret_id, owner_id)
    return None if found is None else found[0]


async def served_vault_stamp(secret_id: str, owner_id: str) -> str:
    """The freshness stamp of the vault copy :func:`load_imported_credential` serves, or ``""`` (#23307).

    It runs the same decision as ``load`` (so a copy that does not decrypt is ``""``, as ``load`` then serves the
    legacy row) and returns only the vault row's ``updated_at``. The decrypted value is dropped at once: never
    logged, cached or returned. The caller checks the vault-read flag (the credential store imports this module).

    Raises :class:`VaultStoreUnavailable` when the store, or the legacy row's liveness, cannot be read: a transient
    outage is not "not served", and must never be turned into a changed version (which would revoke a binding that
    is still good). An unset root key is a configuration fact, so it stays ``""``.
    """
    found = await _served_vault_copy(secret_id, owner_id, raise_unavailable=True)
    # A served copy with no stamp cannot occur (updated_at is NOT NULL); "" there only ever invalidates a binding.
    if found is None or found[1] is None:
        return ""
    return _aware_utc(found[1]).isoformat()


def _active_secret_ids_newest_first(db_path: str, name: str) -> list[str]:
    """Ids of every active, unexpired ``user``-scope secret named *name*, newest first (ids only, no values)."""
    conn = sqlite3.connect(db_path)  # sqlite-defaults: secrets store: WAL, FK and NORMAL are unsafe
    try:
        rows = conn.execute(
            "SELECT id FROM secrets WHERE is_active = 1 AND name = ? AND scope = 'user' "
            "AND (expires_at IS NULL OR expires_at > ?) ORDER BY created_at DESC, rowid DESC",
            (name, now_utc().isoformat()),
        ).fetchall()
    finally:
        conn.close()
    return [row[0] for row in rows]


def _legacy_row_is_live_sync(db_path: str, secret_id: str, vault_stamp: datetime | None = None) -> bool:
    """True when legacy row *secret_id* is active, unexpired and not newer than the vault copy (no value read).

    A legacy ``updated_at`` after *vault_stamp* means a rotation reached SQLite but not the vault (mirror and
    copy-delete both failed): the vault copy is stale and must not be served (#10337). Clock skew only ever
    errs towards the legacy fallback, which is authoritative.
    """
    conn = sqlite3.connect(db_path)  # sqlite-defaults: secrets store: WAL, FK and NORMAL are unsafe
    try:
        row = conn.execute(
            "SELECT is_active, expires_at, updated_at FROM secrets WHERE id = ?", (secret_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None or not row[0]:
        return False
    if row[1] is not None and parse_utc_iso(row[1]) <= now_utc():
        return False
    return not (vault_stamp is not None and row[2] and parse_utc_iso(row[2]) > _aware_utc(vault_stamp))


def _aware_utc(stamp: datetime) -> datetime:
    """*stamp* as tz-aware UTC; a naive ORM stamp is read as UTC, the same rule ``parse_utc_iso`` applies."""
    return parse_utc_iso(stamp.isoformat())


async def _legacy_allows_vault_copy(
    secret_id: str, vault_stamp: datetime | None, *, raise_unavailable: bool = False
) -> bool:
    """Off-loop :func:`_legacy_row_is_live_sync`; a SQLite/parse error is "not live" (WARNING).

    With *raise_unavailable* that error raises :class:`VaultStoreUnavailable` instead: a failed liveness read is
    "cannot be told", and a caller binding to the served copy must not read it as a confirmed change (#23307).
    A ``ValueError`` (a corrupt legacy timestamp) is persistent, not transient: such a binding stays UNKNOWN, refused
    but never revoked or widened, until the row is repaired.
    """
    from services import secrets_service  # local import: the minimal migration-gate promise (module docstring)

    try:
        db_path = secrets_service.get_secrets_service().db_path
        return await asyncio.to_thread(_legacy_row_is_live_sync, db_path, secret_id, vault_stamp)
    except (sqlite3.Error, ValueError) as exc:
        if raise_unavailable:
            logger.warning("Legacy liveness check failed (%s) -- the served copy cannot be told", type(exc).__name__)
            raise VaultStoreUnavailable(type(exc).__name__) from exc
        logger.warning("Legacy liveness check failed (%s) -- the vault copy is not served", type(exc).__name__)
        return False


async def find_connector_secret_ids(connector_id: str) -> list[str]:
    """Every active credential id filed under *connector_id*, NEWEST first (#13710).

    ``UNIQUE(name, scope, chat_id)`` does not stop duplicates (``chat_id`` is NULL, and SQLite treats NULLs as
    distinct), and ``get_secret(name=...)`` takes an arbitrary first row, so a stale duplicate could win.
    """
    from services import secrets_service  # local import: the minimal migration-gate promise (module docstring)
    from services.credential_write import connector_secret_name

    return await asyncio.to_thread(
        _active_secret_ids_newest_first,
        secrets_service.get_secrets_service().db_path,
        connector_secret_name(connector_id),
    )


async def find_connector_secret_id(connector_id: str) -> str | None:
    """The id of the NEWEST credential filed under *connector_id*, or ``None`` when none is stored (#13710)."""
    ids = await find_connector_secret_ids(connector_id)
    return ids[0] if ids else None


async def assert_attachable_secret(secret_id: str, owner_id: str) -> None:
    """Refuse to attach *secret_id* to a connector *owner_id* may not own (#13710).

    Raises ``LookupError`` when the secret does not exist, ``PermissionError`` when its recorded owner is not
    *owner_id*, or when it (or *owner_id*) belongs to a service-owned OAuth provider -- the company mailbox,
    whose sync, update or delete would otherwise use, rotate or revoke that shared credential.
    """
    from knowledge.connectors.oauth_flow import OAUTH_PROVIDERS
    from services import secrets_service  # local import: the minimal migration-gate promise (module docstring)
    from services.credential_write import connector_secret_name

    secret = await asyncio.to_thread(
        secrets_service.get_secrets_service().get_secret, secret_id=secret_id, include_value=False
    )
    if secret is None:
        raise LookupError("secret not found")
    service = [p for p in OAUTH_PROVIDERS.values() if p.service_owner_id]
    owners = {p.service_owner_id for p in service}
    names = {connector_secret_name(p.service_connector_id) for p in service}
    created_by = secret.get("created_by") or ""
    if created_by != owner_id or owner_id in owners or created_by in owners or secret.get("name") in names:
        raise PermissionError("secret cannot be attached by this owner")
