# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Re-seal ``sso_providers.config`` under the new secrets root key, only behind a human's approval (#20744, #17038).

After ``AUTOBOT_SECRETS_ROOT_KEY`` is rotated the ``enc:`` values in a provider's config stop opening. Two
steps through the backend's one approval queue (``slm_approval_client``): ``propose_sso_reseal`` asks for the
approval, and after a human gave it ``apply_sso_reseal`` claims it (spent once) and re-seals each value,
reading it with ``AUTOBOT_SECRETS_ROOT_KEY_PREVIOUS``. A row is written only if it still holds what was read,
and each row commits on its own. Answers, logs and audit entries name provider ids and field names, never a value.

Each field about to be written gets a ``started`` audit entry first, so a run that dies after a commit still
left a record; ``resealed`` or ``failed`` follows. The approval is bound to the current root key's public id, so
one left unused cannot be run after a later rotation. Sign-in reads the SLM vault and legacy rows, not these fields.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.audit_chain import key_id
from autobot_shared.field_encryption import reseal_sso_config
from autobot_shared.logging_manager import get_logger
from autobot_shared.secrets_envelope import PREVIOUS_ROOT_KEY_ENV, load_previous_root_key, load_root_key
from autobot_shared.slm_credential_actions import PROPOSAL_PATH, SLM_SSO_CONFIG_RESEAL, sso_reseal_subject
from services.slm_approval_client import ApprovalRefused, claim_at_queue, post_to_queue, report
from user_management.models.sso import SSOProvider

logger = get_logger(__name__)

#: Writes one audit entry: provider id, field name (empty for a whole row) and started / resealed / failed.
AuditRecorder = Callable[[uuid.UUID, str, str], Awaitable[None]]


@dataclass
class ResealOutcome:
    """What one run did; ``failed`` holds provider ids and field names, never values."""

    resealed: int = 0
    unchanged: int = 0
    unrecorded: int = 0
    failed: list[str] = field(default_factory=list)

    def detail(self) -> str:
        """Counts only, so the queue's length cap loses nothing; the names are in the SLM audit."""
        text = f"re-sealed {self.resealed}, unchanged {self.unchanged}, failed {len(self.failed)}"
        if self.unrecorded:
            text = f"{text}, audit results not recorded {self.unrecorded}"
        return f"{text}; see the SLM audit"


def _root_keys() -> tuple[bytes, bytes]:
    """(current, previous); refuses when either is unusable or they match, before any approval is spent."""
    try:
        current = load_root_key()
    except RuntimeError as exc:
        raise ApprovalRefused(503, "the secrets root key is not configured on the SLM; nothing was changed") from exc
    try:
        previous = load_previous_root_key()
    except RuntimeError as exc:
        reason = f"{PREVIOUS_ROOT_KEY_ENV} is not set on the SLM, or is not a valid key; nothing was changed"
        raise ApprovalRefused(409, reason) from exc
    if previous == current:
        reason = f"{PREVIOUS_ROOT_KEY_ENV} holds the current root key, not the one before it; nothing was changed"
        raise ApprovalRefused(409, reason)
    return current, previous


async def propose_sso_reseal() -> dict[str, Any]:
    """Ask the approval queue to propose the re-seal; returns ``approval_id``, ``status`` and ``created``."""
    current, _ = _root_keys()
    body = {"action": SLM_SSO_CONFIG_RESEAL.name, "node_id": sso_reseal_subject(key_id(current))}
    response = await post_to_queue(PROPOSAL_PATH, body)
    if response.status_code not in (200, 201):
        raise ApprovalRefused(503, f"the approval queue answered HTTP {response.status_code}")
    return response.json()


async def _record_result(
    record: AuditRecorder, provider_id: uuid.UUID, name: str, state: str, out: ResealOutcome
) -> None:
    """A result entry that cannot be written is counted and logged: the change it describes already happened."""
    try:
        await record(provider_id, name, state)
    except Exception as exc:  # noqa: BLE001 -- any audit database error; CancelledError still propagates
        logger.error("Audit of SSO re-seal %s for provider %s not written: %s", state, provider_id, type(exc).__name__)
        out.unrecorded += 1


async def _write_if_unchanged(db: AsyncSession, provider_id: uuid.UUID, read: dict, resealed: dict) -> bool:
    """Compare on write: a provider saved since it was read is not overwritten with the older values."""
    write = update(SSOProvider).where(SSOProvider.id == provider_id, SSOProvider.config == read)
    moved = cast(CursorResult, await db.execute(write.values(config=resealed)))
    await db.commit()
    return bool(moved.rowcount)


async def _reseal_row(
    db: AsyncSession,
    provider_id: uuid.UUID,
    config: dict,
    previous: bytes,
    out: ResealOutcome,
    record: AuditRecorder,
    started: list[str],
) -> None:
    """Re-seal one row; ``started`` collects the fields audited as started, for the caller if the row fails."""
    result = reseal_sso_config(config, provider_id=str(provider_id), previous_root_key=previous)
    out.unchanged += result.unchanged
    for name in result.failed:
        out.failed.append(f"{provider_id}:{name}")
        await _record_result(record, provider_id, name, "failed", out)
    if not result.resealed:
        return
    for name in result.resealed:
        await record(provider_id, name, "started")  # raises: a row is never written without its paper trail
        started.append(name)
    written = await _write_if_unchanged(db, provider_id, config, result.config)
    if written:
        out.resealed += len(result.resealed)
    else:
        out.failed += [f"{provider_id}:{name} (changed while re-sealing)" for name in result.resealed]
    for name in result.resealed:
        await _record_result(record, provider_id, name, "resealed" if written else "failed", out)


async def _reseal_all(db: AsyncSession, previous: bytes, record: AuditRecorder) -> ResealOutcome:
    """Every provider row in turn; one row's error is that row's failure, never the others'."""
    out = ResealOutcome()
    rows = (await db.execute(select(SSOProvider.id, SSOProvider.config).order_by(SSOProvider.id))).all()
    for provider_id, config in rows:
        started: list[str] = []
        try:
            await _reseal_row(db, provider_id, config, previous, out, record, started)
        except Exception as exc:  # noqa: BLE001 -- any row or database error; CancelledError still propagates
            await db.rollback()
            logger.error("Re-seal of SSO provider %s failed: %s", provider_id, type(exc).__name__)
            out.failed.append(f"{provider_id} (row not re-sealed)")
            for name in started or [""]:  # the empty name stands for the row: no field was started
                await _record_result(record, provider_id, name, "failed", out)
    return out


async def apply_sso_reseal(db: AsyncSession, approval_id: uuid.UUID, record: AuditRecorder) -> ResealOutcome:
    """Claim *approval_id*, then re-seal every provider's config; raises ``ApprovalRefused``.

    "applied" is reported only when nothing failed. A spent approval is never reused: run a new proposal.
    """
    current, previous = _root_keys()
    subject = {"node_id": sso_reseal_subject(key_id(current))}
    await claim_at_queue(SLM_SSO_CONFIG_RESEAL.name, approval_id, subject)
    try:
        outcome = await _reseal_all(db, previous, record)
    except Exception as exc:
        await report(SLM_SSO_CONFIG_RESEAL.name, approval_id, subject, False, type(exc).__name__)
        raise ApprovalRefused(500, "the re-seal failed after the approval was spent; propose it again") from exc
    if outcome.failed:
        logger.error("SSO provider re-seal left values unchanged: %s", ", ".join(outcome.failed))
    await report(SLM_SSO_CONFIG_RESEAL.name, approval_id, subject, not outcome.failed, outcome.detail())
    return outcome
