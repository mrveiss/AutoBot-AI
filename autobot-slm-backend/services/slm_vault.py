# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's own secrets vault (#22630, owner decision 2026-11-29).

The SLM is standalone and installed first, so the credentials it manages live in a vault it owns:
the ``slm_vault_secrets`` table, sealed with the same ``autobot_shared.secrets_envelope`` the main
backend's vault uses (value under its own DEK, DEK under a KEK derived from the root key). The KEK
belongs to its own vault id (``service:slm-backend``), so it differs from the backend's System
vault. The main backend never stores an SLM secret and is never asked to.

Every consumer resolves a credential through :func:`get_secret` on each use. Nothing is cached, so a
rotation takes effect on the next read with no restart.

Every set, rotate and delete writes ONE audit entry, through the SLM's one ``audit_logs`` writer,
carrying the key name, the actor and the operation, never a value. The entry is written after the row
is flushed and before the caller commits; if it cannot be stored nothing is committed (fail closed).

The audit writer (``rollback_audit.record_audit_step``) commits in its own session, so it cannot join the
caller's transaction. The entry is therefore recorded as an INTENT (``details.phase = "intent"``): it says
the change was authorised and is about to be committed, not that it was. A caller commit that then fails
leaves an intent row and no change, which is the true state; it never leaves a row claiming a completed write.
Audit action: ``AuditAction.CONFIG_UPDATE`` (``config.update``), resource type ``slm_secret``.

Rows are reached through ``_find`` / ``_list`` / ``_add`` / ``_remove`` only, which is the one seam a
test replaces to run the real envelope without a database.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.secrets_envelope import (
    DecryptionError,
    SealedSecret,
    UnsupportedFormatError,
    WrappedDek,
    derive_vault_key,
    load_root_key,
    open_secret,
    rewrap_dek,
    seal,
    unwrap_dek,
    wrap_dek,
)
from autobot_shared.secrets_vault import VaultKind, VaultRef
from models.slm_vault_secret import SlmVaultSecret
from services.rollback_audit import SUCCESS, AuditRowUnavailable, record_audit_step
from user_management.services.vault_client import VaultClientError

logger = get_logger(__name__)

#: The SLM vault's identity. It is part of the KEK derivation, so it is a constant, never configuration.
VAULT = VaultRef(VaultKind.SERVICE, "slm-backend")
#: The actor recorded for a write no signed-in person made (a service consumer).
SERVICE_ACTOR = "slm-backend"
AUDIT_ACTION = "config.update"  # AuditAction.CONFIG_UPDATE; the SLM cannot import the backend's taxonomy
AUDIT_RESOURCE_TYPE = "slm_secret"
#: The audit phase of every entry: written before the caller commits, so it records intent, not completion.
#: ``rollback_audit.OUTCOMES`` has no neutral outcome, so an intent row says ``success`` although the caller's
#: commit may still fail; ``phase`` is what tells a reader it is intent (the finished row is a tracked follow-up).
PHASE_INTENT = "intent"
#: The width of ``slm_vault_secrets.name`` (``models/slm_vault_secret.py``); a longer name cannot be stored.
NAME_MAX_LENGTH = 255
OP_SET, OP_ROTATE, OP_DELETE, OP_MIGRATE, OP_REWRAP = "set", "rotate", "delete", "migrate", "rewrap"
OP_PENDING, OP_PROMOTE, OP_ROTATION_ABORT = "pending", "promote", "rotation-abort"
OP_REMOTE_COPY_POSSIBLE = "remote-copy-possible"
#: Transaction-scoped advisory lock id that orders vault writes against the rotation marker (#23198). Writers take
#: it shared, ``rewrap_secret`` and ``abort_rotation`` exclusive; the id is arbitrary but unique in the SLM.
ROTATION_LOCK_ID = 23198
#: Name of the one reserved row that marks a root-key rotation in progress (#23198); it holds no secret, only the
#: fingerprint of the KEK the pass is rewrapping to. Durable and in the vault's own table, so every worker sees it.
ROTATION_MARKER = "slm-vault:rotation-in-progress"
ROTATION_MARKER_TYPE = "vault-marker"
#: Appended to an entry's name for a value written but not yet promoted to current (#23201).
PENDING_SUFFIX = ":pending"


class SlmVaultError(VaultClientError):
    """The SLM vault could not do what was asked (a subclass, so existing 503 handlers still catch it)."""


class SlmVaultEntryExists(SlmVaultError):
    """A create-only write found the entry already there, so it left the stored value alone."""


class SlmVaultConflict(SlmVaultError):
    """A concurrent write to the same entry won (a unique-name violation); the caller rolls back."""


class SlmVaultUnavailable(SlmVaultError):
    """The vault's root key is not usable, so nothing can be sealed or opened."""


class SlmVaultRotationInProgress(SlmVaultError):
    """A root-key rotation is between its rewrap pass and the cutover, so a write would be sealed under the old key."""


class SlmVaultReservedName(SlmVaultError):
    """The name belongs to the vault itself (the rotation marker) and is never an entry a caller may address."""


RESERVED_NAME_DETAIL = "This secret name is reserved by the SLM secrets vault"
ROTATION_IN_PROGRESS_DETAIL = (
    "The SLM secrets vault is refusing writes while a root-key rotation is in progress; "
    "retry after the cutover to the new root key"
)
ROOT_KEY_UNUSABLE_DETAIL = (
    "The SLM secrets vault root key is not set or not usable; set it in the SLM's environment and retry"
)


def refusal_detail(exc: SlmVaultError) -> str:
    """What an API tells an admin about a vault refusal: an unusable root key is named, never its value."""
    if isinstance(exc, SlmVaultReservedName):
        return RESERVED_NAME_DETAIL
    if isinstance(exc, SlmVaultRotationInProgress):
        return ROTATION_IN_PROGRESS_DETAIL
    return ROOT_KEY_UNUSABLE_DETAIL if isinstance(exc, SlmVaultUnavailable) else "The SLM secrets vault is unavailable"


def refusal_http(exc: SlmVaultError) -> HTTPException:
    """Log a vault refusal (type only) and return the 503 an API raises for it; an unusable root key is named."""
    logger.error("the SLM vault refused the operation (%s)", type(exc).__name__)
    code = (
        status.HTTP_422_UNPROCESSABLE_CONTENT
        if isinstance(exc, SlmVaultReservedName)
        else status.HTTP_503_SERVICE_UNAVAILABLE
    )
    return HTTPException(code, detail=refusal_detail(exc))


EARLIER_COPY_DETAIL = "an earlier copy of the secret could not be removed; retry"
EARLIER_COPY_UNREACHABLE_DETAIL = (
    "the provider has a copy in the main vault that this node cannot reach without backend credentials; "
    "configure them and retry"
)


class EarlierCopyUnreachable(VaultClientError):
    """A recorded main-backend copy exists but this node holds no backend credentials to remove it."""


def earlier_copy_refusal(exc: VaultClientError) -> HTTPException:
    """Log (type only) and return the 503 a delete raises when the main backend's earlier copy stays readable."""
    logger.error("Secret delete refused: an earlier copy could not be removed (%s)", type(exc).__name__)
    detail = EARLIER_COPY_UNREACHABLE_DETAIL if isinstance(exc, EarlierCopyUnreachable) else EARLIER_COPY_DETAIL
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)


def root_key_usable() -> bool:
    """Whether the vault's root key is usable in this process."""
    try:
        load_root_key()
    except RuntimeError:
        return False
    return True


def vault_readable() -> bool:
    """Whether a reader may consult this vault; logs once per process when it cannot.

    Readers of unmigrated names serve legacy copies; migrated entries refuse (503). A reader of an
    unmigrated name that skips an unusable vault serves whatever an earlier version stored, which
    may be older than the vault's value. That is stale-read territory, so the fallback is said out loud once.
    """
    if root_key_usable():
        return True
    log_once(
        logger,
        logging.WARNING,
        "root-key-unusable",
        "SLM vault root key is unset or unusable: readers of unmigrated names serve legacy copies; "
        "migrated entries refuse (503); set the root key to read the vault",
    )
    return False


async def readable_or_refuse(db: AsyncSession | None, name: str) -> bool:
    """Whether a reader may consult the vault for *name*; refuses when it cannot but holds an entry.

    ``True``: the vault is readable. ``False``: it is not and holds no entry of that name, so the secret was never
    migrated and the reader falls back to what an earlier version stored. An entry that exists but cannot be
    opened is the CURRENT value, so serving an earlier copy would serve a superseded one: that raises
    :class:`SlmVaultUnavailable` (``refusal_http`` maps it to 503). Nothing is read or opened to decide this.

    A DB error while checking raises :class:`SlmVaultError`, so this fails closed even for unmigrated names.
    """
    if vault_readable():
        return True
    if await has_secret(db, name):
        raise SlmVaultUnavailable("the vault holds this secret but its root key is not usable")
    return False


def _kek() -> bytes:
    try:
        return derive_vault_key(load_root_key(), VAULT.to_str())
    except RuntimeError as exc:
        raise SlmVaultUnavailable("the SLM vault root key is not configured") from exc


@asynccontextmanager
async def _scoped(db: AsyncSession | None) -> AsyncIterator[AsyncSession]:
    """The caller's session (it commits), or a short one of our own that commits on exit.

    A database failure inside the scope, including the owned session's commit on exit, leaves as
    ``SlmVaultError``, so every API's 503 handler and every best-effort caller sees one failure type.
    """
    try:
        if db is not None:
            yield db
            return
        # Local on purpose: services.database builds its engine from config.settings at import, and the unit tests
        # load this module by path with that module neither stubbed nor importable (needed only without a session).
        from services.database import db_service

        async with db_service.session() as session:
            yield session
    except IntegrityError as exc:
        raise SlmVaultConflict("a concurrent write to this vault entry won") from exc
    except SQLAlchemyError as exc:
        logger.error("the SLM vault database operation failed (%s)", type(exc).__name__)
        raise SlmVaultError("the SLM vault database operation failed") from exc


@asynccontextmanager
async def transaction() -> AsyncIterator[AsyncSession]:
    """One session on the SLM database for several vault writes: pass it as ``db`` and they commit together.

    Commits when the block ends; a failure inside it (a later write, an audit that cannot be stored) rolls back
    every write made in it, so a multi-field change is applied whole or not at all.
    """
    async with _scoped(None) as session:
        yield session


async def _find(db: AsyncSession, name: str, *, lock: bool = False) -> SlmVaultSecret | None:
    """The entry named *name*; *lock* holds the row against a concurrent write until the caller's commit."""
    query = select(SlmVaultSecret).where(SlmVaultSecret.name == name)
    return (await db.execute(query.with_for_update() if lock else query)).scalar_one_or_none()


async def _list(db: AsyncSession) -> list[SlmVaultSecret]:
    query = select(SlmVaultSecret).where(SlmVaultSecret.name != ROTATION_MARKER).order_by(SlmVaultSecret.name)
    return list((await db.execute(query)).scalars().all())


def _add(db: AsyncSession, row: SlmVaultSecret) -> None:
    db.add(row)


async def _remove(db: AsyncSession, row: SlmVaultSecret) -> None:
    await db.delete(row)


def _seal_into(row: SlmVaultSecret, value: str) -> None:
    """Seal *value* into *row* under a fresh DEK, so every rotation re-keys the payload."""
    sealed, dek = seal(value.encode("utf-8"), secret_id=row.secret_id)
    row.sealed_value = sealed.to_dict()
    row.wrapped_dek = wrap_dek(dek, _kek(), VAULT.to_str(), secret_id=row.secret_id).to_dict()


#: What reading a stored envelope can raise: an authentication failure, an unsupported format version, bad fields.
_MALFORMED_ENVELOPE = (DecryptionError, UnsupportedFormatError, KeyError, TypeError, ValueError)


def _open(row: SlmVaultSecret) -> str:
    try:
        sealed = SealedSecret.from_dict(row.sealed_value)
        wrapped = WrappedDek.from_dict(row.wrapped_dek)
        return open_secret(sealed, wrapped, _kek(), secret_id=row.secret_id).decode("utf-8")
    except _MALFORMED_ENVELOPE as exc:
        raise SlmVaultError("a vault entry cannot be opened (wrong key, malformed or tampered row)") from exc


async def _audit(name: str, operation: str, actor: str, **details: str) -> None:
    """One INTENT entry: the key name, the actor and the operation. Never a value. Raises when it cannot be stored."""
    try:
        await record_audit_step(
            action=AUDIT_ACTION,
            resource_type=AUDIT_RESOURCE_TYPE,
            resource=name,
            actor=actor,
            outcome=SUCCESS,
            phase=PHASE_INTENT,
            operation=operation,
            **details,
        )
    except AuditRowUnavailable as exc:
        raise SlmVaultError("the audit entry could not be stored, so the vault was not changed") from exc


async def get_secret(db: AsyncSession | None, name: str) -> str | None:
    """The plaintext of *name*, or ``None`` when the vault holds none. Read on every use, never cached."""
    async with _scoped(db) as session:
        row = await _find(session, name)
        return None if row is None else _open(row)


async def has_secret(db: AsyncSession | None, name: str) -> bool:
    """Whether the vault holds *name* (a metadata read; the value is not opened)."""
    async with _scoped(db) as session:
        return await _find(session, name) is not None


async def list_secrets(db: AsyncSession | None) -> list[SlmVaultSecret]:
    """Every entry's metadata row (name, type, category, timestamps); sealed columns stay sealed."""
    async with _scoped(db) as session:
        return await _list(session)


def _kek_fingerprint(kek: bytes) -> str:
    return hashlib.sha256(kek).hexdigest()


async def _lock_rotation(session: AsyncSession, *, exclusive: bool) -> None:
    """Take the rotation advisory lock until the transaction ends: shared for a writer, exclusive to mark/abort.

    A row lock cannot serve: before the first rewrap there is no marker row to lock, and a writer that read "no
    marker" could commit after the marker did. The advisory lock exists whether or not the row does, so a writer
    either sees the marker (and is refused) or commits before the marker can (#23198).
    """
    function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    await session.execute(text(f"SELECT {function}(:lock_id)"), {"lock_id": ROTATION_LOCK_ID})  # nosec B608


async def refuse_during_rotation(session: AsyncSession) -> None:
    """Raise ``SlmVaultRotationInProgress`` while a rotation's target key is not yet the loaded root key (#23198).

    The marker names the KEK the rewrap pass moves entries to. Until this process runs with that key a fresh
    DEK sealed under ``_kek()`` would be stranded at the cutover, so writes wait. Once the loaded key matches
    the marker the cutover has happened: the marker is deleted in the writer's own transaction. It is a row with
    no secret, so no credential data goes with it. A later revert to the old root key is then NOT blocked by the
    vault: entries rewrapped to the new key do not open under the old one, which is the operator's to avoid.
    """
    await _lock_rotation(session, exclusive=False)
    marker = await _find(session, ROTATION_MARKER)
    if marker is None:
        return
    if marker.sealed_value.get("target_kek_sha256") != _kek_fingerprint(_kek()):
        raise SlmVaultRotationInProgress("a root-key rotation is in progress")
    await _remove(session, marker)  # the cutover happened; the marker has done its job


async def _mark_rotation(session: AsyncSession, new_kek: bytes) -> None:
    """Record (idempotently) that entries are being rewrapped to *new_kek*, so writes are refused until cutover.

    The caller already holds the exclusive rotation lock (taken before any entry row lock, so a writer holding the
    shared lock and waiting on an entry row cannot deadlock with it).
    """
    payload = {"target_kek_sha256": _kek_fingerprint(new_kek)}
    marker = await _find(session, ROTATION_MARKER, lock=True)
    if marker is None:
        marker = SlmVaultSecret(
            secret_id=str(uuid.uuid4()),
            name=ROTATION_MARKER,
            secret_type=ROTATION_MARKER_TYPE,
            sealed_value=payload,
            wrapped_dek={},
        )
        _add(session, marker)
    else:
        marker.sealed_value = payload
    await session.flush()


async def abort_rotation(db: AsyncSession | None, *, actor: str = SERVICE_ACTOR) -> bool:
    """Lift the write block of a rotation that is abandoned before cutover; ``False`` when none is marked.

    Only the marker goes: every entry stays readable under the key it was last sealed with, so the operator
    reverts to the old root key and no stored value is touched. Audited (``rotation-abort``).
    """
    async with _scoped(db) as session:
        marker = await _find(session, ROTATION_MARKER, lock=True)
        if marker is None:
            return False
        await _remove(session, marker)
        await session.flush()
        await _audit(ROTATION_MARKER, OP_ROTATION_ABORT, actor)
        return True


def _refuse_reserved(name: str) -> None:
    """Refuse the vault's own marker name: it is state, not an entry, so no API reads, edits or writes it."""
    if name == ROTATION_MARKER:
        raise SlmVaultReservedName("this name is reserved by the vault")


async def _row_for_write(
    session: AsyncSession, name: str, secret_type: str, create_only: bool
) -> tuple[SlmVaultSecret, str]:
    """The entry to seal into and the verb to audit: the stored row (a rotation) or a new one (a set)."""
    row = await _find(session, name)
    if row is not None:
        if create_only:
            raise SlmVaultEntryExists("the vault already holds this entry")
        return row, OP_ROTATE
    row = SlmVaultSecret(secret_id=str(uuid.uuid4()), name=name, secret_type=secret_type)
    _add(session, row)
    return row, OP_SET


async def set_secret(
    db: AsyncSession | None,
    name: str,
    value: str,
    *,
    secret_type: str,
    actor: str = SERVICE_ACTOR,
    category: str | None = None,
    description: str | None = None,
    operation: str | None = None,
    create_only: bool = False,
) -> str:
    """Store *value* under *name*: a create, or a rotation when the name exists. Returns the operation audited.

    *operation* overrides the audited verb (an approved migration audits ``migrate``). *secret_type* labels a
    new entry; a rotation keeps the type the entry already has. *create_only* never replaces a stored value:
    an entry found there raises ``SlmVaultEntryExists`` (a write that landed after the caller's own check).
    """
    _refuse_reserved(name)
    async with _scoped(db) as session:
        await refuse_during_rotation(session)
        row, verb = await _row_for_write(session, name, secret_type, create_only)
        row.category = category or row.category or "system"
        row.description = description if description is not None else row.description
        _seal_into(row, value)
        await session.flush()
        await _audit(name, operation or verb, actor)
        return operation or verb


async def delete_secret(db: AsyncSession | None, name: str, *, actor: str = SERVICE_ACTOR) -> bool:
    """Remove *name*; ``False`` when it was not there (nothing is audited then)."""
    _refuse_reserved(name)
    async with _scoped(db) as session:
        await refuse_during_rotation(session)
        row = await _find(session, name)
        if row is None:
            return False
        await _remove(session, row)
        await session.flush()
        await _audit(name, OP_DELETE, actor)
        return True


def pending_name(name: str) -> str:
    """The entry that holds *name*'s next value until it is promoted."""
    return f"{name}{PENDING_SUFFIX}"


async def set_pending(
    db: AsyncSession | None, name: str, value: str, *, secret_type: str, actor: str = SERVICE_ACTOR
) -> str:
    """Store *value* as *name*'s PENDING next value (#23201); the active value is untouched and still served.

    A retry replaces the earlier pending value. :func:`promote_pending` makes it current. Audited (``pending``).
    """
    return await set_secret(db, pending_name(name), value, secret_type=secret_type, actor=actor, operation=OP_PENDING)


async def promote_pending(db: AsyncSession | None, name: str, *, actor: str = SERVICE_ACTOR) -> str | None:
    """Make *name*'s pending value current and drop the pending entry, in one commit; returns the active ``secret_id``.

    ``None`` when nothing is pending (an earlier promotion already landed), so a retry is idempotent. The
    previous value is replaced only here, never when the pending one is written. Audited (``promote``).
    """
    async with _scoped(db) as session:
        await refuse_during_rotation(session)
        pending = await _find(session, pending_name(name), lock=True)
        if pending is None:
            return None
        row, _ = await _row_for_write(session, name, pending.secret_type, False)
        row.category = row.category or pending.category or "system"
        _seal_into(row, _open(pending))
        await _remove(session, pending)
        await session.flush()
        await _audit(name, OP_PROMOTE, actor)
        return row.secret_id


def _new_kek(new_root_key_b64: str) -> bytes:
    """The vault KEK a new root key (url-safe base64 of 32 bytes) would derive; ``SlmVaultError`` when malformed."""
    try:
        text = new_root_key_b64.rstrip("=")
        root = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise SlmVaultError("the new root key is not url-safe base64") from exc
    if len(root) != 32:
        raise SlmVaultError("the new root key must decode to 32 bytes")
    return derive_vault_key(root, VAULT.to_str())


def _already_under(row: SlmVaultSecret, new_kek: bytes) -> bool:
    """Whether the row's DEK already opens under *new_kek* (an earlier rewrap landed)."""
    try:
        unwrap_dek(WrappedDek.from_dict(row.wrapped_dek), new_kek, secret_id=row.secret_id)
    except DecryptionError:
        return False
    except _MALFORMED_ENVELOPE as exc:  # not a DEK that fails under the new key: the row itself is unreadable
        raise SlmVaultError("a vault entry cannot be read (malformed row)") from exc
    return True


async def rewrap_secret(
    db: AsyncSession | None, name: str, new_root_key_b64: str, *, actor: str = SERVICE_ACTOR
) -> bool:
    """Re-wrap *name*'s DEK from the current KEK to the one a new root key derives; the sealed value is untouched.

    ``False`` when the vault holds no such entry. Idempotent: an entry whose DEK already opens under the new
    key is left as is (nothing audited) and ``True`` is returned, so a retry after a partial failure succeeds.
    The entry opens again only once the process runs with the new root key, so the operator rewraps every
    entry, then switches the key; rewrapping all entries in one pass is tracked in #22658 (this is its
    per-entry primitive). Audited (``rewrap``).

    The first rewrap marks the rotation (``ROTATION_MARKER``): ``set_secret``, ``delete_secret`` and
    ``promote_pending`` are refused (``SlmVaultRotationInProgress``, HTTP 503 at the APIs) until this process
    runs with the new root key, which ends the block; ``abort_rotation`` lifts it for a rotation abandoned
    before cutover (#23198).
    """
    new_kek = _new_kek(new_root_key_b64)
    async with _scoped(db) as session:
        await _lock_rotation(session, exclusive=True)  # before any row lock: writers hold the shared lock first
        row = await _find(session, name, lock=True)  # a concurrent rotation re-keys the row: wait, then read it
        if row is None:
            return False
        await _mark_rotation(session, new_kek)  # from here until the cutover, ordinary writes are refused (#23198)
        if _already_under(row, new_kek):
            return True
        try:
            row.wrapped_dek = rewrap_dek(
                WrappedDek.from_dict(row.wrapped_dek), _kek(), new_kek, secret_id=row.secret_id
            ).to_dict()
        except _MALFORMED_ENVELOPE as exc:
            raise SlmVaultError("a vault entry cannot be re-wrapped (wrong key, malformed or tampered row)") from exc
        await session.flush()
        await _audit(name, OP_REWRAP, actor)
        return True


async def record_legacy_delete(name: str, actor: str) -> None:
    """Audit an admin's delete of a legacy-only secret (no vault entry), the same entry a vault delete writes.

    The entry carries ``store="legacy"`` so the trail says which store held it. Raises ``SlmVaultError`` when
    it cannot be stored; the caller then does not commit the delete.
    """
    await _audit(name, OP_DELETE, actor, store="legacy")


async def record_remote_copy_possible(name: str, actor: str, *, proposal: str) -> None:
    """Audit that deleting *name* without backend credentials may have left a main-backend copy (#23199).

    *proposal* says what became of the approval-queue proposal to remove it (``filed`` or ``unavailable``). The
    trail is what a human cleans up from; raises ``SlmVaultError`` when it cannot be stored, so the delete is not
    committed with the possible copy unrecorded.
    """
    await _audit(name, OP_REMOTE_COPY_POSSIBLE, actor, store="main-backend", proposal=proposal)


async def update_metadata(
    db: AsyncSession | None, name: str, *, category: str | None, description: str | None
) -> SlmVaultSecret | None:
    """Edit an entry's category and description; the sealed value is untouched, so nothing is audited."""
    _refuse_reserved(name)
    async with _scoped(db) as session:
        row = await _find(session, name)
        if row is None:
            return None
        row.category = category or row.category
        row.description = description if description is not None else row.description
        await session.flush()
        return row


async def get_entry(db: AsyncSession | None, name: str) -> SlmVaultSecret | None:
    """The entry's metadata row for *name*, or ``None``."""
    _refuse_reserved(name)
    async with _scoped(db) as session:
        return await _find(session, name)
