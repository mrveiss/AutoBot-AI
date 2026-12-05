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

from fastapi import Request

from api.secrets_audit import audit_secret_op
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
