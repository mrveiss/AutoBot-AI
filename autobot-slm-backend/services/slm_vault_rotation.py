# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Root-key rotation for the SLM vault: the write block between the rewrap pass and ``finish_rotation`` (#23198).

Rotation is "rewrap every entry's DEK to the new KEK, then switch the process to the new root key". A write that
lands in between would seal a fresh DEK under the OLD key and be stranded at the cutover, so the first rewrap
writes a marker row (``slm_vault.ROTATION_MARKER``: no secret, only the target KEK's fingerprint) and every vault
write by a process whose loaded root key does not match it is refused (``SlmVaultRotationInProgress``, 503 at the
APIs); ``finish_rotation`` deletes the marker once every worker is on the new key. Writers and the marker are
ordered by one transaction-scoped advisory lock (writers shared, rewrap, abort and finish exclusive), because before
the first rewrap there is no marker row to lock.

This module imports ``services.slm_vault`` and reaches its seams (``_find``, ``_scoped``, ``_audit``...) through
it at call time, so the one place a test replaces them stays ``slm_vault``. ``slm_vault`` imports this module
lazily, on first use (``slm_vault.rotation()``); ``rewrap_secret``, ``abort_rotation`` and ``finish_rotation`` are
defined here only, and callers reach them through that accessor. The new root key is only ever turned into a KEK
and hashed here: never logged, audited or stored.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.secrets_envelope import (
    DecryptionError,
    SealedSecret,
    WrappedDek,
    derive_vault_key,
    open_secret,
    rewrap_dek,
    unwrap_dek,
)
from services import slm_vault

#: The marker payload's keys: the KEK fingerprint the pass moves to, and that an entry was rewrapped to it.
TARGET_KEY, MOVED_KEY = "target_kek_sha256", "moved"
#: Advisory lock id ordering writes (shared) against the rotation marker (rewrap and abort: exclusive).
ROTATION_LOCK_ID = 23198
#: Advisory lock namespace serialising one secret name's stage, save and promote (#22630); the name is the second key.
NAME_LOCK_NAMESPACE = 23201


def _kek_fingerprint(kek: bytes) -> str:
    return hashlib.sha256(kek).hexdigest()


async def _lock_rotation(session: AsyncSession, *, exclusive: bool) -> None:
    """Take the rotation advisory lock until the transaction ends: shared for a writer, exclusive to mark/abort.

    A row lock cannot serve: before the first rewrap there is no marker row, so a writer that read "no marker"
    could commit after the marker did. This lock exists regardless, so a writer is refused or commits first (#23198).
    """
    from sqlalchemy import text  # lazy: the vault double loads this module with sqlalchemy stubbed

    function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    await session.execute(text(f"SELECT {function}(:lock_id)"), {"lock_id": ROTATION_LOCK_ID})  # nosec B608


async def serialise_name(session: AsyncSession, name: str) -> None:
    """Hold an advisory lock on *name* (its pending copy counts as the same name) until the transaction ends.

    A stage, a save's invalidation plus active write, and a promotion for one name then run one at a time. A row
    lock cannot do it: with no pending row yet there is nothing to lock, so a save could check "nothing staged",
    a rotation stage, and the promotion then overwrite the save. Always taken after ``refuse_during_rotation``,
    so the two locks have one order (#22630).
    """
    from sqlalchemy import text  # lazy: the vault double loads this module with sqlalchemy stubbed

    base = name.removesuffix(slm_vault.PENDING_SUFFIX)
    statement = text("SELECT pg_advisory_xact_lock(:namespace, hashtext(:name))")  # nosec B608
    await session.execute(statement, {"namespace": NAME_LOCK_NAMESPACE, "name": base})


async def refuse_during_rotation(session: AsyncSession) -> None:
    """Raise ``SlmVaultRotationInProgress`` while a rotation's target key is not the loaded root key (#23198).

    A DEK sealed under ``_kek()`` is stranded unless this process runs with the marker's KEK, so a writer whose
    loaded key matches passes and one still on the old key (a worker not yet restarted) stays refused. The marker
    is NOT deleted at the cutover: only ``finish_rotation`` (explicit, audited) removes it, once every worker is
    on the new key. Race-freedom of "read the marker, then commit" against ``_mark_rotation`` rests on the shared
    advisory lock plus READ COMMITTED (the SLM database default): the marker read happens after the lock is held.
    """
    await _lock_rotation(session, exclusive=False)
    marker = await slm_vault._find(session, slm_vault.ROTATION_MARKER)
    if marker is not None and marker.sealed_value.get(TARGET_KEY) != _kek_fingerprint(slm_vault._kek()):
        raise slm_vault.SlmVaultRotationInProgress("a root-key rotation is in progress")


async def _mark_rotation(session: AsyncSession, new_kek: bytes, *, moving: bool) -> None:
    """Check the marker against *new_kek* and, when *moving* an entry now, create it and record that one moved.

    The caller holds the exclusive lock. A rotation already marked to a different key is refused
    (``SlmVaultBadRotationKey``). Without *moving* (a retry that finds the entry already
    under the key) no marker is created, so a finished rotation is not re-opened. The marker is created only when
    an entry moves, in the same transaction that writes ``MOVED``, so no marker exists "before any entry moves";
    ``MOVED`` outlives the moved rows, so abort stays refused (#23198, #23283).

    It is taken before any entry row lock, so a writer holding the shared lock cannot deadlock with the rewrap.
    """
    target = _kek_fingerprint(new_kek)
    marker = await slm_vault._find(session, slm_vault.ROTATION_MARKER, lock=True)
    if marker is not None and marker.sealed_value.get(TARGET_KEY) != target:
        raise slm_vault.SlmVaultBadRotationKey("a rotation to another key is already marked")
    if not moving:
        return
    payload = {TARGET_KEY: target, MOVED_KEY: True}
    if marker is None:
        marker = slm_vault.SlmVaultSecret(
            secret_id=str(uuid.uuid4()),
            name=slm_vault.ROTATION_MARKER,
            secret_type=slm_vault.MARKER_TYPE,
            wrapped_dek={},
        )
        slm_vault._add(session, marker)
    marker.sealed_value = payload  # a new value: the JSON column does not track an in-place edit
    await session.flush()


async def _locked_marker(session: AsyncSession, new_kek: bytes) -> slm_vault.SlmVaultSecret | None:
    """The marker under the exclusive lock, ``None`` when no rotation is marked; the key must be the one it names."""
    await _lock_rotation(session, exclusive=True)
    marker = await slm_vault._find(session, slm_vault.ROTATION_MARKER, lock=True)
    if marker is not None and marker.sealed_value.get(TARGET_KEY) != _kek_fingerprint(new_kek):
        raise slm_vault.SlmVaultBadRotationKey("the key given is not the one this rotation moves to")
    return marker


async def _drop_marker(session: AsyncSession, marker: slm_vault.SlmVaultSecret, operation: str, actor: str) -> None:
    """Delete the marker (a row with no secret) and audit *operation*; no stored value is touched."""
    await slm_vault._remove(session, marker)
    await session.flush()
    await slm_vault._audit(session, slm_vault.ROTATION_MARKER, operation, actor)


async def abort_rotation(
    db: AsyncSession | None, new_root_key_b64: str, *, actor: str = slm_vault.SERVICE_ACTOR
) -> bool:
    """Lift the write block of a marked rotation; ``False`` when none is marked.

    The marker is created only when an entry moves, so through the supported workflow a marker implies a move and
    this refuses; the success branch is reachable only from a hand-built marker (tracked in #23283).
    A rewrapped entry opens ONLY under the new KEK, so once any was rewrapped ``SlmVaultRotationNotAbortable``
    (listing those still sealed under it) refuses, even when they were since deleted: a worker on the new key may
    already have acted on the move, so the rotation must be finished (``finish_rotation``) instead.
    *new_root_key_b64* must be the key the marker names. Audited (``rotation-abort``).
    """
    new_kek = _new_kek(new_root_key_b64)
    async with slm_vault._scoped(db) as session:
        marker = await _locked_marker(session, new_kek)
        if marker is None:
            return False
        moved = sorted(row.name for row in await slm_vault._list(session) if _already_under(row, new_kek))
        if moved or marker.sealed_value.get(MOVED_KEY):  # the flag outlives a moved row that was since deleted
            raise slm_vault.SlmVaultRotationNotAbortable(moved)
        await _drop_marker(session, marker, slm_vault.OP_ROTATION_ABORT, actor)
        return True


async def finish_rotation(
    db: AsyncSession | None, new_root_key_b64: str, *, actor: str = slm_vault.SERVICE_ACTOR
) -> bool:
    """End a completed rotation by removing its marker; ``False`` when none is marked. Audited (``rotation-finish``).

    The operator calls it once every worker runs with the new root key: until then a worker still on the old key
    stays refused. Refused (``SlmVaultBadRotationKey``) unless the key matches the marker, (``SlmVaultRotationKeyNot
    Loaded``) unless THIS process runs with it, and (``SlmVaultRotationNotFinishable``, listing them) while any entry
    is not readable under it (its DEK and its sealed value both open).
    """
    new_kek = _new_kek(new_root_key_b64)
    async with slm_vault._scoped(db) as session:
        marker = await _locked_marker(session, new_kek)
        if marker is None:
            return False
        if _kek_fingerprint(slm_vault._kek()) != _kek_fingerprint(new_kek):
            raise slm_vault.SlmVaultRotationKeyNotLoaded("the loaded root key is not the new one")
        stale = sorted(row.name for row in await slm_vault._list(session) if not _opens_under(row, new_kek))
        if stale:
            raise slm_vault.SlmVaultRotationNotFinishable(stale)
        await _drop_marker(session, marker, slm_vault.OP_ROTATION_FINISH, actor)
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


def _opens_under(row: slm_vault.SlmVaultSecret, new_kek: bytes) -> bool:
    """Whether the row's value opens under *new_kek*, the check ``get_secret`` will make after the cutover."""
    try:
        open_secret(
            SealedSecret.from_dict(row.sealed_value),
            WrappedDek.from_dict(row.wrapped_dek),
            new_kek,
            secret_id=row.secret_id,
        )
    except slm_vault._MALFORMED_ENVELOPE:
        return False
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


async def _rewrap_named(session: AsyncSession, name: str, new_kek: bytes, actor: str) -> bool:
    """Re-wrap the one entry *name* (marking the rotation first); ``False`` when the vault holds no such entry."""
    row = await slm_vault._find(session, name, lock=True)  # a concurrent rotation re-keys the row: wait, then read it
    if row is None:
        return False
    moving = not _already_under(row, new_kek)
    await _mark_rotation(session, new_kek, moving=moving)  # from the first move until the cutover, writes refused
    if moving:
        _rewrap_row(row, new_kek)
        await session.flush()
        await slm_vault._audit(session, name, slm_vault.OP_REWRAP, actor)
    return True


async def rewrap_secret(
    db: AsyncSession | None, name: str, new_root_key_b64: str, *, actor: str = slm_vault.SERVICE_ACTOR
) -> bool:
    """Re-wrap *name*'s DEK, and that of its staged value, to the KEK a new root key derives.

    The return value describes the ACTIVE row only: ``False`` when the vault holds no entry *name*. A staged value
    (``<name>:pending``) is re-wrapped regardless, so ``finish_rotation`` never stalls on a row a failed value
    rotation left behind; that move is real even when this returns ``False``: it marks the rotation and commits, so a
    caller that then fails on its own fallback (``rotate_kek``) leaves a committed move behind.

    Idempotent: an entry already under the new key is left as is (nothing audited, no marker created), so a retry
    succeeds, also after ``finish_rotation``. It opens only once the process runs with the new root key: rewrap
    every entry, then switch (#22658 is the bulk pass).
    The first rewrap marks the rotation (``ROTATION_MARKER``): ``set_secret``, ``delete_secret`` and
    ``promote_pending`` are refused (503 at the APIs) for a process on the old key until ``finish_rotation``
    removes the marker; ``abort_rotation`` lifts it only while no entry has been rewrapped (#23198). Audited
    (``rewrap``).
    """
    new_kek = _new_kek(new_root_key_b64)
    async with slm_vault._scoped(db) as session:
        await _lock_rotation(session, exclusive=True)  # before any row lock: writers hold the shared lock first
        found = await _rewrap_named(session, name, new_kek, actor)
        if not name.endswith(slm_vault.PENDING_SUFFIX):
            await _rewrap_named(session, slm_vault.pending_name(name), new_kek, actor)
        return found
