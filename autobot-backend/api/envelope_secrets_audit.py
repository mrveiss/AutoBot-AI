# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One audit event per completed envelope-store write: create, rotate, rewrap (#22627).

``DELETE`` already records through ``envelope_secrets_delete.audited_delete``. This is the matching
record for the other writes of ``/api/v2/secrets``, through the same canonical emitter
(``secrets_audit.audit_secret_op``): the secret's name (an identifier), the actor, the operation, and
never the value, the key material or the request body.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from fastapi import Request

from api.secrets_audit import audit_secret_op
from api.secrets_delete_outcome import outcome_for
from models.secret import Secret


async def audit_secret_write(
    request: Request, operation: str, secret: Secret, *, actor: str | None = None, **who: str
) -> None:
    """Record one finished write (``CREATE`` or ``UPDATE``); an idempotent re-create that wrote nothing records nothing.

    ``actor`` is the caller's resolved user id; ``who`` are identifiers only (e.g. ``service``).
    Best effort like every non-delete record: an unreachable audit store never fails the write.
    """
    if getattr(secret, "already_existed", False):
        return
    await audit_secret_op(operation, str(secret.id), request, actor=actor, phase="completed", name=secret.name, **who)


async def audited_rotate(
    request: Request,
    secret_id: uuid.UUID,
    rotate: Callable[[], Awaitable[Secret]],
    *,
    actor: str | None = None,
    **who: str,
) -> Secret:
    """Record the intent, run ``rotate`` (which commits), record the outcome (#22627).

    The ``attempted`` record is written first and required: when it cannot be written nothing is
    rotated (503), so a credential is never replaced without its durable paper trail (#17038, #20557).
    A refusal or failure is recorded as ``denied`` / ``failed`` and re-raised for the route to map.
    """
    ref = str(secret_id)
    await audit_secret_op("UPDATE", ref, request, "attempted", required=True, actor=actor, phase="before_write", **who)
    try:
        secret = await rotate()
    except Exception as exc:
        result, reason = outcome_for(exc)
        await audit_secret_op("UPDATE", ref, request, result, reason=reason, actor=actor, **who)
        raise
    await audit_secret_write(request, "UPDATE", secret, actor=actor, **who)
    return secret
