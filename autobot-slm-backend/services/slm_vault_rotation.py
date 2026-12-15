# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Root-key rotation for the SLM vault: the write block between the rewrap pass and the cutover (#23198).

Rotation is "rewrap every entry's DEK to the new KEK, then switch the process to the new root key". A write that
lands in between would seal a fresh DEK under the OLD key and be stranded at the cutover, so the first rewrap
writes a marker row (``slm_vault.ROTATION_MARKER``: no secret, only the target KEK's fingerprint) and every vault
write is refused (``SlmVaultRotationInProgress``, 503 at the APIs) until the loaded root key matches it, which
deletes the marker. Writers and the marker are ordered by one transaction-scoped advisory lock (writers shared,
rewrap and abort exclusive), because before the first rewrap there is no marker row to lock.

This module imports ``services.slm_vault`` and reaches its seams (``_find``, ``_scoped``, ``_audit``...) through
it at call time, so the one place a test replaces them stays ``slm_vault``. ``slm_vault`` imports this module
lazily, on first use, and keeps ``rewrap_secret`` and ``abort_rotation`` as its public entry points. The new root
key is only ever turned into a KEK and hashed here: it is never logged, audited or stored.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.secrets_envelope import DecryptionError, WrappedDek, derive_vault_key, rewrap_dek, unwrap_dek
from services import slm_vault

#: Advisory lock id ordering writes (shared) against the rotation marker (rewrap and abort: exclusive).
ROTATION_LOCK_ID = 23198


def _kek_fingerprint(kek: bytes) -> str:
    return hashlib.sha256(kek).hexdigest()


async def _lock_rotation(session: AsyncSession, *, exclusive: bool) -> None:
    """Take the rotation advisory lock until the transaction ends: shared for a writer, exclusive to mark/abort.

    A row lock cannot serve: before the first rewrap there is no marker row, so a writer that read "no marker"
    could commit after the marker did. This lock exists regardless, so a writer is refused or commits first (#23198).
    """
    function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    await session.execute(text(f"SELECT {function}(:lock_id)"), {"lock_id": ROTATION_LOCK_ID})  # nosec B608


async def refuse_during_rotation(session: AsyncSession) -> None:
    """Raise ``SlmVaultRotationInProgress`` while a rotation's target key is not yet the loaded root key (#23198).

    Until this process runs with the marker's KEK, a DEK sealed under ``_kek()`` would be stranded at the cutover,
    so writes wait. Once the loaded key matches, the cutover happened and the marker (a row with no secret) is
    deleted in the writer's transaction. A later revert to the old root key is then NOT blocked by the vault:
    entries rewrapped to the new key do not open under the old one, which is the operator's to avoid.
    """
    await _lock_rotation(session, exclusive=False)
    marker = await slm_vault._find(session, slm_vault.ROTATION_MARKER)
    if marker is None:
        return
    if marker.sealed_value.get("target_kek_sha256") != _kek_fingerprint(slm_vault._kek()):
        raise slm_vault.SlmVaultRotationInProgress("a root-key rotation is in progress")
    await slm_vault._remove(session, marker)  # the cutover happened; the marker has done its job


async def _mark_rotation(session: AsyncSession, new_kek: bytes) -> None:
    """Record (idempotently) that entries are being rewrapped to *new_kek*; the caller holds the exclusive lock.

    It is taken before any entry row lock, so a writer holding the shared lock cannot deadlock with the rewrap.
    """
    payload = {"target_kek_sha256": _kek_fingerprint(new_kek)}
    marker = await slm_vault._find(session, slm_vault.ROTATION_MARKER, lock=True)
    if marker is None:
        marker = slm_vault.SlmVaultSecret(
            secret_id=str(uuid.uuid4()),
            name=slm_vault.ROTATION_MARKER,
            secret_type=slm_vault.MARKER_TYPE,
            sealed_value=payload,
            wrapped_dek={},
        )
        slm_vault._add(session, marker)
    else:
        marker.sealed_value = payload
    await session.flush()


async def abort_rotation(
    db: AsyncSession | None, new_root_key_b64: str, *, actor: str = slm_vault.SERVICE_ACTOR
) -> bool:
    """Lift the write block of a rotation abandoned before any entry moved; ``False`` when none is marked.

    A rewrapped entry opens ONLY under the new KEK, so while any is sealed under it ``SlmVaultRotationNotAbortable``
    lists them and the rotation must be finished (cut over) instead. *new_root_key_b64* must be the key the marker
    names. Only the marker goes; no stored value is touched. Audited (``rotation-abort``).
    """
    new_kek = _new_kek(new_root_key_b64)
    async with slm_vault._scoped(db) as session:
        await _lock_rotation(session, exclusive=True)
        marker = await slm_vault._find(session, slm_vault.ROTATION_MARKER, lock=True)
        if marker is None:
            return False
        if marker.sealed_value.get("target_kek_sha256") != _kek_fingerprint(new_kek):
            raise slm_vault.SlmVaultBadRotationKey("the key given is not the one this rotation moves to")
        moved = sorted(row.name for row in await slm_vault._list(session) if _already_under(row, new_kek))
        if moved:
            raise slm_vault.SlmVaultRotationNotAbortable(moved)
        await slm_vault._remove(session, marker)
        await session.flush()
        await slm_vault._audit(slm_vault.ROTATION_MARKER, slm_vault.OP_ROTATION_ABORT, actor)
        return True


def _new_kek(new_root_key_b64: str) -> bytes:
    """The vault KEK a new root key (url-safe base64 of 32 bytes) would derive; ``SlmVaultError`` when malformed."""
    try:
        unpadded = new_root_key_b64.rstrip("=")
        root = base64.urlsafe_b64decode(unpadded + "=" * (-len(unpadded) % 4))
    except (binascii.Error, ValueError) as exc:
        raise slm_vault.SlmVaultBadRotationKey("the new root key is not url-safe base64") from exc
    if len(root) != 32:
        raise slm_vault.SlmVaultBadRotationKey("the new root key must decode to 32 bytes")
    return derive_vault_key(root, slm_vault.VAULT.to_str())


def _already_under(row: slm_vault.SlmVaultSecret, new_kek: bytes) -> bool:
    """Whether the row's DEK already opens under *new_kek* (an earlier rewrap landed)."""
    try:
        unwrap_dek(WrappedDek.from_dict(row.wrapped_dek), new_kek, secret_id=row.secret_id)
    except DecryptionError:
        return False
    except slm_vault._MALFORMED_ENVELOPE as exc:  # not a DEK that fails under the new key: the row itself is unreadable
        raise slm_vault.SlmVaultError("a vault entry cannot be read (malformed row)") from exc
    return True


def _rewrap_row(row: slm_vault.SlmVaultSecret, new_kek: bytes) -> None:
    """Move *row*'s DEK from the current KEK to *new_kek*; the sealed value is untouched."""
    try:
        wrapped = rewrap_dek(WrappedDek.from_dict(row.wrapped_dek), slm_vault._kek(), new_kek, secret_id=row.secret_id)
    except slm_vault._MALFORMED_ENVELOPE as exc:
        raise slm_vault.SlmVaultError(
            "a vault entry cannot be re-wrapped (wrong key, malformed or tampered row)"
        ) from exc
    row.wrapped_dek = wrapped.to_dict()


async def rewrap_secret(
    db: AsyncSession | None, name: str, new_root_key_b64: str, *, actor: str = slm_vault.SERVICE_ACTOR
) -> bool:
    """Re-wrap *name*'s DEK to the KEK a new root key derives; ``False`` when the vault holds no such entry.

    Idempotent: an entry already under the new key is left as is (nothing audited), so a retry succeeds. It opens
    only once the process runs with the new root key: rewrap every entry, then switch (#22658 is the bulk pass).
    The first rewrap marks the rotation (``ROTATION_MARKER``): ``set_secret``, ``delete_secret`` and
    ``promote_pending`` are refused (503 at the APIs) until the cutover; ``abort_rotation`` lifts it only while no
    entry has been rewrapped (#23198). Audited (``rewrap``).
    """
    new_kek = _new_kek(new_root_key_b64)
    async with slm_vault._scoped(db) as session:
        await _lock_rotation(session, exclusive=True)  # before any row lock: writers hold the shared lock first
        row = await slm_vault._find(
            session, name, lock=True
        )  # a concurrent rotation re-keys the row: wait, then read it
        if row is None:
            return False
        await _mark_rotation(session, new_kek)  # from here until the cutover, ordinary writes are refused
        if not _already_under(row, new_kek):
            _rewrap_row(row, new_kek)
            await session.flush()
            await slm_vault._audit(name, slm_vault.OP_REWRAP, actor)
        return True
