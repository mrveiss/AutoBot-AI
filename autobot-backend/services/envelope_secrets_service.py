# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Envelope SecretsService — CRUD + sharing orchestration (#10088 / Task 2.2).

Orchestrates the envelope crypto (``autobot_shared.secrets_envelope``) over the
``secrets`` + ``secret_grants`` schema (Task 2.1) using the canonical vault
namespace (``autobot_shared.secrets_vault``):

- **create**  seal the value once under a fresh DEK; wrap the DEK for the owner
  vault → one ``secrets`` row + one owner ``secret_grants`` row.
- **read**    find a grant whose grantee is one of the caller's accessible
  vaults; unwrap that DEK and open the value.
- **share**   recover the DEK via a vault the actor already holds, wrap it for
  the new grantee → an extra grant (no re-encrypt, no plaintext copy).
- **revoke**  drop one grant. **rotate** re-seal with a new DEK and re-wrap
  every grant. **delete** removes the secret (grants cascade).

This service is **policy-free**: callers pass the already-resolved set of vaults
they may use (``accessible_vaults`` / ``actor_vaults``). The RBAC layer that
computes those sets from user/agent identity + membership is Task 2.3 / 9.2.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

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
from autobot_shared.secrets_vault import VaultRef
from autobot_shared.security.constant_time import equal_bytes
from knowledge.serving import is_servable
from models.secret import Secret
from models.secret_grant import SecretGrant


class SecretNotFoundError(Exception):
    """The secret does not exist (or is not envelope-backed)."""


class AmbiguousSecretError(Exception):
    """Several rows share one ``(owner_vault, name)``; none is chosen by order (#17850).

    Carries ids only -- never the name or any value. The duplicates are resolved by verification and a
    human's approval (``services/secret_duplicate_proposals.py``), not by picking one here.
    """

    def __init__(self, owner_vault: str, secret_ids: list[uuid.UUID]) -> None:
        self.secret_ids = sorted(secret_ids, key=str)
        super().__init__(f"{len(self.secret_ids)} secrets share one name in vault {owner_vault}")


class SecretConflictError(Exception):
    """The ``(owner_vault, name)`` is taken by a secret this create may not reuse (#17850).

    ``reason`` is ``inactive`` (a deactivated row still holds the unique slot: delete it, then create again) or
    ``value_differs`` (the name exists with another value: rotate it). Carries the id only -- never a name or value.
    """

    def __init__(self, reason: str, secret_id: uuid.UUID) -> None:
        self.reason, self.secret_id = reason, secret_id
        super().__init__(f"secret {secret_id} already holds this name ({reason})")


class SecretAccessError(PermissionError):
    """The caller holds no grant for any of their accessible vaults."""


def _vault_strs(vaults: Iterable[VaultRef]) -> set[str]:
    return {v.to_str() for v in vaults}


def open_grant(secret: Secret, grant: SecretGrant, kek: bytes) -> bytes:
    """The value of *secret* as *grant* opens it under its grantee's *kek*."""
    sealed = SealedSecret.from_dict(secret.sealed_value)
    return open_secret(sealed, WrappedDek.from_dict(grant.wrapped_dek), kek, secret_id=str(secret.id))


async def require_reusable(existing: Secret, read: Callable[[], Awaitable[bytes]], plaintext: bytes) -> None:
    """Raise :class:`SecretConflictError` unless *existing* is active and *read* gives *plaintext* (#17850)."""
    if not is_servable(existing) or existing.is_expired:  # #18820 serving predicate, plus expires_at
        raise SecretConflictError("inactive", existing.id)
    try:
        held = await read()
    except (SecretAccessError, SecretNotFoundError, DecryptionError, UnsupportedFormatError, KeyError, ValueError):
        raise SecretConflictError("value_differs", existing.id) from None  # unreadable is not "the same"
    if not equal_bytes(held, plaintext):
        raise SecretConflictError("value_differs", existing.id)


class EnvelopeSecretsService:
    """Envelope CRUD + sharing over ``secrets`` / ``secret_grants``."""

    def __init__(self, root_key: bytes | None = None) -> None:
        self._root = root_key if root_key is not None else load_root_key()

    def _kek(self, vault_str: str) -> bytes:
        return derive_vault_key(self._root, vault_str)

    async def create(
        self,
        session: AsyncSession,
        *,
        owner_vault: VaultRef,
        name: str,
        secret_type: str,
        plaintext: bytes,
        created_by: uuid.UUID,
        extra_data: dict | None = None,
        expires_at: datetime | None = None,
    ) -> Secret:
        """Seal *plaintext* for *owner_vault*; persist secret + owner grant. Idempotent per (owner_vault, name).

        An existing secret holding the SAME value is returned (``already_existed`` set) and nothing is written. One
        holding a different value, or a deactivated one, raises :class:`SecretConflictError`: a create never
        replaces a value (use :meth:`rotate_value`). A lost create race re-reads the winner; pre-constraint
        duplicates raise :class:`AmbiguousSecretError`, never a pick.
        """
        vault = owner_vault.to_str()
        if (existing := await self.find_by_name(session, owner_vault=vault, name=name)) is not None:
            return await self._settle_existing(session, existing, owner_vault, plaintext)
        secret, grant = self._seal_new(owner_vault, name, secret_type, plaintext, created_by, extra_data, expires_at)
        try:
            return await self._insert(session, secret, grant)
        except IntegrityError:  # lost the race at the unique constraint: the winner's row is the answer
            winner = await self.find_by_name(session, owner_vault=vault, name=name)
            if winner is None:
                raise
            return await self._settle_existing(session, winner, owner_vault, plaintext)

    def _seal_new(
        self, owner_vault: VaultRef, name, secret_type, plaintext, created_by, extra_data, expires_at
    ) -> tuple[Secret, SecretGrant]:
        """The new ``Secret`` row (value sealed once under a fresh DEK) and its owner grant, not yet persisted."""
        secret_id, vault = uuid.uuid4(), owner_vault.to_str()
        sealed, dek = seal(plaintext, secret_id=str(secret_id))
        wrapped = wrap_dek(dek, self._kek(vault), vault, secret_id=str(secret_id))
        secret = Secret(
            id=secret_id, owner_id=created_by, name=name, type=secret_type, scope=owner_vault.kind.value,
            owner_vault=vault, sealed_value=sealed.to_dict(), version=1,
            extra_data=dict(extra_data or {}), expires_at=expires_at
        )  # fmt: skip
        grant = SecretGrant(secret_id=secret_id, grantee=vault, wrapped_dek=wrapped.to_dict(), created_by=created_by)
        return secret, grant

    @staticmethod
    async def _insert(session: AsyncSession, secret: Secret, grant: SecretGrant) -> Secret:
        """Insert in a savepoint, so a constraint loss leaves the caller's transaction usable."""
        async with session.begin_nested():
            session.add(secret)
            session.add(grant)
            await session.flush()
        return secret

    async def _settle_existing(
        self, session: AsyncSession, existing: Secret, owner_vault: VaultRef, plaintext: bytes
    ) -> Secret:
        """Reuse *existing* only when it is active and already holds *plaintext*; the value is never logged."""

        async def _held() -> bytes:
            return await self.read(session, secret_id=existing.id, accessible_vaults=[owner_vault])

        await require_reusable(existing, _held, plaintext)
        existing.already_existed = True
        return existing

    @staticmethod
    async def find_by_name(session: AsyncSession, *, owner_vault: str, name: str) -> Secret | None:
        """The one secret named *name* in *owner_vault*, ``None`` if absent; several: :class:`AmbiguousSecretError`.

        Every row counts, active or not: ambiguity is judged over the whole group, and a deactivated row still
        holds the unique slot. A reader that must not use a deactivated row checks ``is_active`` on the result.
        """
        rows = await session.execute(select(Secret).where(Secret.owner_vault == owner_vault, Secret.name == name))
        found = list(rows.scalars())
        if len(found) > 1:
            raise AmbiguousSecretError(owner_vault, [s.id for s in found])
        return found[0] if found else None

    async def _load(self, session: AsyncSession, secret_id: uuid.UUID) -> Secret:
        secret = await session.get(Secret, secret_id)
        if secret is None or secret.sealed_value is None:
            raise SecretNotFoundError(f"envelope secret {secret_id} not found")
        return secret

    async def _grants(self, session: AsyncSession, secret_id: uuid.UUID) -> list[SecretGrant]:
        rows = await session.execute(select(SecretGrant).where(SecretGrant.secret_id == secret_id))
        return list(rows.scalars())

    async def grantees(self, session: AsyncSession, secret_id: uuid.UUID) -> set[str]:
        """The vault strings holding a grant on *secret_id*."""
        return {g.grantee for g in await self._grants(session, secret_id)}

    def _recover_dek(self, secret: Secret, grant: SecretGrant) -> bytes:
        return unwrap_dek(WrappedDek.from_dict(grant.wrapped_dek), self._kek(grant.grantee), secret_id=str(secret.id))

    async def read(
        self, session: AsyncSession, *, secret_id: uuid.UUID, accessible_vaults: Iterable[VaultRef]
    ) -> bytes:
        """Decrypt the value via any grant whose grantee is in *accessible_vaults*."""
        secret = await self._load(session, secret_id)
        allowed = _vault_strs(accessible_vaults)
        for grant in await self._grants(session, secret_id):
            if grant.grantee in allowed:
                return open_grant(secret, grant, self._kek(grant.grantee))
        raise SecretAccessError(f"no accessible grant for secret {secret_id}")

    async def _dek_via(self, session: AsyncSession, secret: Secret, actor_vaults: Iterable[VaultRef]) -> bytes:
        allowed = _vault_strs(actor_vaults)
        for grant in await self._grants(session, secret.id):
            if grant.grantee in allowed:
                return self._recover_dek(secret, grant)
        raise SecretAccessError(f"actor cannot open secret {secret.id} to act on it")

    async def share(
        self,
        session: AsyncSession,
        *,
        secret_id: uuid.UUID,
        actor_vaults: Iterable[VaultRef],
        grantee: VaultRef,
        created_by: uuid.UUID,
    ) -> SecretGrant:
        """Grant *grantee* access by wrapping the same DEK for its vault (idempotent rewrap)."""
        secret = await self._load(session, secret_id)
        dek = await self._dek_via(session, secret, actor_vaults)
        wrapped = wrap_dek(dek, self._kek(grantee.to_str()), grantee.to_str(), secret_id=str(secret_id))
        existing = next((g for g in await self._grants(session, secret_id) if g.grantee == grantee.to_str()), None)
        if existing is not None:
            existing.wrapped_dek = wrapped.to_dict()
            grant = existing
        else:
            grant = SecretGrant(
                secret_id=secret_id, grantee=grantee.to_str(), wrapped_dek=wrapped.to_dict(), created_by=created_by
            )
            session.add(grant)
        await session.flush()
        return grant

    async def revoke(self, session: AsyncSession, *, secret_id: uuid.UUID, grantee: VaultRef) -> None:
        """Drop a grant. The owner grant cannot be revoked (delete the secret instead)."""
        secret = await self._load(session, secret_id)
        if secret.owner_vault == grantee.to_str():
            raise ValueError("cannot revoke the owner grant; delete the secret instead")
        await session.execute(
            delete(SecretGrant).where(SecretGrant.secret_id == secret_id, SecretGrant.grantee == grantee.to_str())
        )

    async def rotate_value(
        self,
        session: AsyncSession,
        *,
        secret_id: uuid.UUID,
        new_plaintext: bytes,
        actor_vaults: Iterable[VaultRef],
    ) -> Secret:
        """Re-seal with a fresh DEK and re-wrap for every existing grantee; bump version."""
        secret = await self._load(session, secret_id)
        await self._dek_via(session, secret, actor_vaults)  # authorize: actor must currently hold access
        new_sealed, new_dek = seal(new_plaintext, secret_id=str(secret_id))
        secret.sealed_value = new_sealed.to_dict()
        secret.version = (secret.version or 1) + 1
        for grant in await self._grants(session, secret_id):
            grant.wrapped_dek = wrap_dek(
                new_dek, self._kek(grant.grantee), grant.grantee, secret_id=str(secret_id)
            ).to_dict()
        await session.flush()
        return secret

    async def rotate_kek(
        self,
        session: AsyncSession,
        *,
        secret_id: uuid.UUID,
        new_root_key: bytes,
        actor_vaults: Iterable[VaultRef],
    ) -> Secret:
        """Rewrap every grant from the current KEK to a KEK derived from *new_root_key*.

        The sealed value (payload) is untouched; only the wrapped DEKs change.  Use this
        when the root key is rotated: pass the new root key and every grant is migrated so
        the secret is readable with the new key. ``actor_vaults`` must contain at least one
        current grantee vault — the actor proves access before rewrapping is allowed.
        """
        secret = await self._load(session, secret_id)
        await self._dek_via(session, secret, actor_vaults)  # authorize: actor holds access
        for grant in await self._grants(session, secret_id):
            old_kek = self._kek(grant.grantee)
            new_kek = derive_vault_key(new_root_key, grant.grantee)
            old_wrapped = WrappedDek.from_dict(grant.wrapped_dek)
            grant.wrapped_dek = rewrap_dek(old_wrapped, old_kek, new_kek, secret_id=str(secret_id)).to_dict()
        await session.flush()
        return secret

    async def delete(self, session: AsyncSession, *, secret_id: uuid.UUID) -> None:
        """Delete the secret; its grants cascade."""
        await session.execute(delete(Secret).where(Secret.id == secret_id))

    async def list_for_vaults(self, session: AsyncSession, *, accessible_vaults: Iterable[VaultRef]) -> list[Secret]:
        """Every envelope secret reachable by one of *accessible_vaults* (metadata; no decryption)."""
        allowed = list(_vault_strs(accessible_vaults))
        if not allowed:
            return []
        rows = await session.execute(
            select(Secret)
            .join(SecretGrant, SecretGrant.secret_id == Secret.id)
            .where(SecretGrant.grantee.in_(allowed), Secret.sealed_value.isnot(None))
            .distinct()
        )
        return list(rows.scalars())
