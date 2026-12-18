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

Root-key rotation (the write block between the rewrap pass and the cutover, #23198) lives in
``services.slm_vault_rotation``; this module keeps its marker name, its exceptions and
``rotation()``, the one way to reach ``rewrap_secret`` / ``abort_rotation`` / ``finish_rotation`` (no facade copies).

Rows are reached through ``_find`` / ``_list`` / ``_add`` / ``_remove`` only, which is the one seam a
test replaces to run the real envelope without a database.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import HTTPException, status
from sqlalchemy import select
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
    seal,
    wrap_dek,
)
from autobot_shared.secrets_vault import VaultKind, VaultRef
from autobot_shared.security.constant_time import secure_compare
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
OP_PENDING, OP_PROMOTE, OP_ROTATION_ABORT, OP_ROTATION_FINISH = (
    "pending",
    "promote",
    "rotation-abort",
    "rotation-finish",
)
OP_REMOTE_COPY_POSSIBLE, OP_DELETE_SCHEDULED = "remote-copy-possible", "delete-scheduled"
#: The reserved row marking a root-key rotation in progress (#23198); it holds no secret, only the fingerprint of
#: the KEK the pass is rewrapping to. Durable and in the vault's own table, so every worker sees it. Its name is padded
#: to the column width (255), past the 128 characters the secrets API accepts for a key, so no administrator-named
#: secret, including one stored before the marker existed, can occupy or be mistaken for it (#22630).
MARKER_TYPE = "vault-marker"
ROTATION_MARKER = "slm-vault:rotation-in-progress:".ljust(NAME_MAX_LENGTH, "-")
#: Appended to an entry's name for a value written but not yet promoted to current (#23201).
PENDING_SUFFIX = ":pending"


RESERVED_NAME_DETAIL = "This secret name is reserved by the SLM secrets vault"
BAD_ROTATION_KEY_DETAIL = "The root key given is malformed or is not the one this rotation moves to"
ROTATION_IN_PROGRESS_DETAIL = (
    "The SLM secrets vault is refusing writes while a root-key rotation is in progress; "
    "retry after the cutover to the new root key"
)
ROOT_KEY_UNUSABLE_DETAIL = (
    "The SLM secrets vault root key is not set or not usable; set it in the SLM's environment and retry"
)


class SlmVaultError(VaultClientError):
    """The SLM vault could not do what was asked (a subclass, so existing 503 handlers still catch it).

    ``http_status`` and ``detail`` are what an API answers for the refusal (``refusal_http``); never a value.
    """

    http_status = status.HTTP_503_SERVICE_UNAVAILABLE
    detail = "The SLM secrets vault is unavailable"


class SlmVaultEntryExists(SlmVaultError):
    """A create-only write found the entry already there, so it left the stored value alone."""


class SlmVaultConflict(SlmVaultError):
    """A concurrent write to the same entry won (a unique-name violation); the caller rolls back."""


class SlmVaultStagedSuperseded(SlmVaultError):
    """The pending value is not the one this caller staged: a later request replaced it, so it is not promoted."""


class SlmVaultUnavailable(SlmVaultError):
    """The vault's root key is not usable, so nothing can be sealed or opened."""

    detail = ROOT_KEY_UNUSABLE_DETAIL


class SlmVaultRotationInProgress(SlmVaultError):
    """A root-key rotation is between its rewrap pass and the cutover, so a write would be sealed under the old key."""

    detail = ROTATION_IN_PROGRESS_DETAIL


class SlmVaultReservedName(SlmVaultError):
    """The name belongs to the vault itself (the rotation marker) and is never an entry a caller may address."""

    http_status = status.HTTP_422_UNPROCESSABLE_CONTENT
    detail = RESERVED_NAME_DETAIL


class SlmVaultBadRotationKey(SlmVaultError):
    """The new root key given is malformed, or is not the key the marked rotation moves to."""

    http_status = status.HTTP_422_UNPROCESSABLE_CONTENT
    detail = BAD_ROTATION_KEY_DETAIL


class SlmVaultRotationNotAbortable(SlmVaultError):
    """Entries are already sealed under the new key, so lifting the block would strand them (``names`` lists them)."""

    def __init__(self, names: list[str]):
        listed = f"{len(names)} entries are already sealed under the new root key: {', '.join(names)}"
        super().__init__(listed if names else "an entry was already rewrapped to the new root key (since deleted)")
        self.names = names


class SlmVaultRotationNotFinishable(SlmVaultError):
    """Entries are still sealed under another key, so ending the rotation would strand them (``names`` lists them)."""

    def __init__(self, names: list[str]):
        super().__init__(f"{len(names)} entries are not sealed under the new root key: {', '.join(names)}")
        self.names = names


class SlmVaultRotationKeyNotLoaded(SlmVaultError):
    """This process does not run with the new root key, so it cannot vouch that the cutover happened."""

    http_status = status.HTTP_409_CONFLICT
    detail = "This process is not running with the new root key; restart it with that key before finishing"


def refusal_http(exc: SlmVaultError) -> HTTPException:
    """Log a vault refusal (type only) and return the HTTP error an API raises for it (503 unless it says otherwise)."""
    logger.error("the SLM vault refused the operation (%s)", type(exc).__name__)
    return HTTPException(exc.http_status, detail=exc.detail)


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
    refuse_reserved_vault_name(name)
    async with _scoped(db) as session:
        row = await _find(session, name)
        return None if row is None else _open(row)


async def has_secret(db: AsyncSession | None, name: str) -> bool:
    """Whether the vault holds *name* (a metadata read; the value is not opened)."""
    refuse_reserved_vault_name(name)
    async with _scoped(db) as session:
        return await _find(session, name) is not None


async def list_secrets(db: AsyncSession | None) -> list[SlmVaultSecret]:
    """Every entry's metadata row (name, type, category, timestamps); sealed columns stay sealed.

    A staged value (:func:`pending_name`) is not an entry a caller addresses, so it is not listed.
    """
    async with _scoped(db) as session:
        return [row for row in await _list(session) if not row.name.endswith(PENDING_SUFFIX)]


def refuse_reserved_vault_name(name: str) -> None:
    """Refuse the vault's own names: the marker and a staged value are state, not entries a caller may address.

    A staged value lives under ``<name>:pending``; a caller-chosen name with that suffix could collide with it and be
    overwritten by a stage or deleted by a promotion, so the suffix is reserved for the stage/promote path (#23201).
    """
    if name == ROTATION_MARKER or name.endswith(PENDING_SUFFIX):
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
    refuse_reserved_vault_name(name)
    return await _write_secret(db, name, value, secret_type, actor, category, description, operation, create_only)


async def _drop_stale_pending(session: AsyncSession, name: str, actor: str) -> None:
    """Remove the value staged for *name* (same transaction, same name lock): the active write is the newest word.

    A staged name itself is exempt. ``promote_pending`` writes via ``_row_for_write`` and removes its own source.
    """
    if name.endswith(PENDING_SUFFIX):
        return
    stale = await _find(session, pending_name(name), lock=True)
    if stale is not None:
        await _remove(session, stale)
        await _audit(pending_name(name), OP_DELETE, actor)


async def _write_secret(
    db: AsyncSession | None,
    name: str,
    value: str,
    secret_type: str,
    actor: str,
    category: str | None = None,
    description: str | None = None,
    operation: str | None = None,
    create_only: bool = False,
) -> str:
    """The write behind :func:`set_secret` and :func:`set_pending`, past the reserved-name check."""
    async with _scoped(db) as session:
        await rotation().refuse_during_rotation(session)
        await rotation().serialise_name(session, name)
        row, verb = await _row_for_write(session, name, secret_type, create_only)
        row.category = category or row.category or "system"
        row.description = description if description is not None else row.description
        _seal_into(row, value)
        await _drop_stale_pending(session, name, actor)
        await session.flush()
        await _audit(name, operation or verb, actor)
        return operation or verb


async def delete_secret(db: AsyncSession | None, name: str, *, actor: str = SERVICE_ACTOR) -> bool:
    """Remove *name*; ``False`` when it was not there (nothing is audited then)."""
    refuse_reserved_vault_name(name)
    return await _delete_row(db, name, actor)


async def _delete_row(db: AsyncSession | None, name: str, actor: str) -> bool:
    """The delete behind :func:`delete_secret` and :func:`delete_pending`, past the reserved-name check."""
    async with _scoped(db) as session:
        await rotation().refuse_during_rotation(session)
        await rotation().serialise_name(session, name)
        row = await _find(session, name)
        if row is None:
            return False
        await _remove(session, row)
        await _drop_stale_pending(session, name, actor)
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
    refuse_reserved_vault_name(name)
    return await _write_secret(db, pending_name(name), value, secret_type, actor, operation=OP_PENDING)


async def delete_pending(db: AsyncSession | None, name: str, *, actor: str = SERVICE_ACTOR) -> bool:
    """Drop *name*'s staged value (a two-phase write's transient copy), audited, when *name* itself is being deleted."""
    refuse_reserved_vault_name(name)
    return await _delete_row(db, pending_name(name), actor)


async def ensure_writable(session: AsyncSession) -> None:
    """Raise ``SlmVaultRotationInProgress`` if writes are refused, for a caller that must know BEFORE a side effect."""
    await rotation().refuse_during_rotation(session)


#: Keys :func:`staged_token`; random per process, so a token cannot be checked offline and means nothing elsewhere.
_STAGED_TOKEN_KEY = secrets.token_bytes(32)


def staged_token(value: str) -> str:
    """A keyed digest identifying the value a request staged; :func:`promote_pending` promotes only a match.

    An HMAC under a per-process random key: valid only inside the process (the stage and the promotion of one
    request). NEVER serialise, store or log it, and never send it to a client.
    """
    return hmac.new(_STAGED_TOKEN_KEY, value.encode("utf-8"), hashlib.sha256).hexdigest()


def _refuse_superseded(row: SlmVaultSecret | None, staged: str | None) -> None:
    """Refuse a *row* (the pending value, or the active one when none is pending) other than the one staged."""
    if staged is not None and row is not None and not secure_compare(staged_token(_open(row)), staged):
        raise SlmVaultStagedSuperseded("the value was replaced by a later request")


async def promote_pending(
    db: AsyncSession | None, name: str, *, actor: str = SERVICE_ACTOR, staged: str | None = None
) -> str | None:
    """Make *name*'s pending value current and drop the pending entry, in one commit; returns the active ``secret_id``.

    ``None`` when nothing is pending (an earlier promotion already landed), so a retry is idempotent, but with
    *staged* only if the active value is that one. The previous value is replaced only here, never when the pending
    one is written. Audited (``promote``). With *staged* (the :func:`staged_token` of the caller's own value) a
    pending value that differs raises ``SlmVaultStagedSuperseded``: another request's value is never activated here.
    """
    async with _scoped(db) as session:
        await rotation().refuse_during_rotation(session)
        await rotation().serialise_name(session, name)
        pending = await _find(session, pending_name(name), lock=True)
        if pending is None:  # an earlier promotion landed: it must be this request's own, not a rival's
            _refuse_superseded(await _find(session, name), staged)
            return None
        _refuse_superseded(pending, staged)
        row, _ = await _row_for_write(session, name, pending.secret_type, False)
        row.category = row.category or pending.category or "system"
        _seal_into(row, _open(pending))
        await _remove(session, pending)
        await session.flush()
        await _audit(name, OP_PROMOTE, actor)
        return row.secret_id


def rotation():
    """The root-key rotation module (``rewrap_secret``, ``abort_rotation``, ``finish_rotation``), imported on first use.

    It imports this module, so this one cannot import it at the top: callers reach those three through here."""
    from services import slm_vault_rotation

    return slm_vault_rotation


async def record_legacy_delete(name: str, actor: str, *, operation: str = OP_DELETE, store: str = "legacy") -> None:
    """Audit an admin's delete of a secret held outside the vault, the same entry a vault delete writes.

    The entry carries ``store`` (``legacy``, or ``main-backend`` for a copy there) so the trail says which store
    held it; *operation* is ``OP_DELETE_SCHEDULED`` when the external delete is only recorded and runs after the
    save commits (#23200). Raises ``SlmVaultError`` when it cannot be stored; the caller then does not commit.
    """
    await _audit(name, operation, actor, store=store)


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
    refuse_reserved_vault_name(name)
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
    refuse_reserved_vault_name(name)
    async with _scoped(db) as session:
        return await _find(session, name)
