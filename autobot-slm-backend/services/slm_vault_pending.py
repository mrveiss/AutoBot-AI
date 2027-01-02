# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Staged ("pending") values of the SLM vault: a two-phase write's next value, kept beside the active one (#23201).

``<name>:pending`` holds *name*'s next value until :func:`promote_pending` makes it current. This module is the
whole life of that row: stage it, drop it, promote it, and invalidate it when the active name is written or deleted
(:func:`drop_stale_pending`). It reaches the vault's rows only through ``services.slm_vault`` (looked up at call
time), and ``slm_vault`` exposes the public names (``set_pending``, ``delete_pending``, ``promote_pending``,
``pending_name``, ``staged_token``) as its own, so no caller imports this module.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.security.constant_time import secure_compare
from services import slm_vault


def pending_name(name: str) -> str:
    """The entry that holds *name*'s next value until it is promoted."""
    return f"{name}{slm_vault.PENDING_SUFFIX}"


async def set_pending(
    db: AsyncSession | None, name: str, value: str, *, secret_type: str, actor: str = slm_vault.SERVICE_ACTOR
) -> str:
    """Store *value* as *name*'s PENDING next value (#23201); the active value is untouched and still served.

    A retry replaces the earlier pending value. :func:`promote_pending` makes it current. Audited (``pending``).
    """
    slm_vault.refuse_reserved_vault_name(name)
    return await slm_vault._write_secret(
        db, pending_name(name), value, secret_type, actor, operation=slm_vault.OP_PENDING
    )


async def delete_pending(db: AsyncSession | None, name: str, *, actor: str = slm_vault.SERVICE_ACTOR) -> bool:
    """Drop *name*'s staged value (a two-phase write's transient copy), audited, when *name* itself is being deleted."""
    slm_vault.refuse_reserved_vault_name(name)
    return await slm_vault._delete_row(db, pending_name(name), actor)


async def drop_stale_pending(session: AsyncSession, name: str, actor: str) -> bool:
    """Remove the value staged for *name* (same transaction, same name lock); ``True`` when one was there.

    The active write or delete is the newest word, so an earlier staged value must not be promoted over it, nor
    recreate a deleted entry. A staged name itself is exempt (it is how staging and its removal work).
    ``promote_pending`` writes via ``_row_for_write`` and removes its own source after reading it.
    """
    if name.endswith(slm_vault.PENDING_SUFFIX):
        return False
    stale = await slm_vault._find(session, pending_name(name), lock=True)
    if stale is None:
        return False
    await slm_vault._remove(session, stale)
    await slm_vault._audit(session, pending_name(name), slm_vault.OP_DELETE, actor)
    return True


#: Keys :func:`staged_token`; random per process, so a token cannot be checked offline and means nothing elsewhere.
_STAGED_TOKEN_KEY = secrets.token_bytes(32)


def staged_token(value: str) -> str:
    """A keyed digest identifying the value a request staged; :func:`promote_pending` promotes only a match.

    An HMAC under a per-process random key: valid only inside the process (the stage and the promotion of one
    request). NEVER serialise, store or log it, and never send it to a client.
    """
    return hmac.new(_STAGED_TOKEN_KEY, value.encode("utf-8"), hashlib.sha256).hexdigest()


def _refuse_superseded(row: slm_vault.SlmVaultSecret | None, staged: str | None) -> None:
    """Refuse a *row* (the pending value, or the active one when none is pending) other than the one staged."""
    if staged is not None and row is not None and not secure_compare(staged_token(slm_vault._open(row)), staged):
        raise slm_vault.SlmVaultStagedSuperseded("the value was replaced by a later request")


async def promote_pending(
    db: AsyncSession | None, name: str, *, actor: str = slm_vault.SERVICE_ACTOR, staged: str | None = None
) -> str | None:
    """Make *name*'s pending value current and drop the pending entry, in one commit; returns the active ``secret_id``.

    ``None`` when nothing is pending (an earlier promotion already landed), so a retry is idempotent, but with
    *staged* only if the active value is that one. The previous value is replaced only here, never when the pending
    one is written. Audited (``promote``). With *staged* (the :func:`staged_token` of the caller's own value) a
    pending value that differs raises ``SlmVaultStagedSuperseded``: another request's value is never activated here.
    """
    async with slm_vault._scoped(db) as session:
        await slm_vault.rotation().refuse_during_rotation(session)
        await slm_vault.rotation().serialise_name(session, name)
        staged_row = await slm_vault._find(session, pending_name(name), lock=True)
        if staged_row is None:  # an earlier promotion landed: it must be this request's own, not a rival's
            _refuse_superseded(await slm_vault._find(session, name), staged)
            return None
        _refuse_superseded(staged_row, staged)
        row, _ = await slm_vault._row_for_write(session, name, staged_row.secret_type, False)
        row.category = row.category or staged_row.category or "system"
        slm_vault._seal_into(row, slm_vault._open(staged_row))
        await slm_vault._remove(session, staged_row)
        await session.flush()
        await slm_vault._audit(session, name, slm_vault.OP_PROMOTE, actor)
        return row.secret_id
