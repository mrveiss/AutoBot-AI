# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The drain shared by the removal outboxes (#23722).

Owns the claim (oldest attempt first, ``FOR UPDATE SKIP LOCKED``, stuck entries excluded), the attempt
count, stuck-marking, delete-on-success and the commit. Used by :mod:`llc.services.attachment_outbox`
and :mod:`llc.services.code_source_removal`.

A feature supplies a :class:`RemovalPolicy` and a remover. The remover owns its error handling: it decides
which exceptions are a failed attempt (any other propagates) and what text of them is stored and logged.
Who may drain, and what happens to a stuck entry afterwards, stay with the feature.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Awaitable, Callable, NamedTuple, Optional

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.time_utils import now_utc


@dataclass(frozen=True)
class RemovalPolicy:
    """What differs between two outboxes' drains. Build it per call, so constants are read at call time."""

    #: The outbox model: ``id``, ``created_at``, ``attempts``, ``last_error``, ``last_attempt_at``, ``stuck_at``.
    entry: Any
    max_attempts: int
    retry_seconds: int
    batch_limit: int
    #: Issue tag and noun used in the log lines, and what the stuck line says happens next.
    issue: str
    label: str
    stuck_outcome: str
    #: The feature's own logger, so records keep its name.
    log: logging.Logger
    #: Whether an explicit id list still waits out the retry gap.
    gap_applies_to_listed_ids: bool
    #: Extra claim conditions (who may drain which entries).
    conditions: tuple = ()


class RemovalFailure(NamedTuple):
    """A failed removal: the text kept on the entry, and what the log line shows."""

    stored: str
    log_text: object


class Drained(NamedTuple):
    removed: int
    failed: int


Remover = Callable[[Any], Awaitable[Optional[RemovalFailure]]]


def claim_statement(policy: RemovalPolicy, only_ids: Optional[list[uuid.UUID]] = None) -> sa.Select:
    """Entries due now (of *only_ids* when given), oldest attempt first, locked against a concurrent drain."""
    entry = policy.entry
    query = sa.select(entry).where(*policy.conditions, entry.stuck_at.is_(None))
    if only_ids is not None:
        query = query.where(entry.id.in_(only_ids))
    if only_ids is None or policy.gap_applies_to_listed_ids:
        retry_before = now_utc() - timedelta(seconds=policy.retry_seconds)
        query = query.where(sa.or_(entry.last_attempt_at.is_(None), entry.last_attempt_at <= retry_before))
    return (
        query.order_by(entry.last_attempt_at.asc().nulls_first(), entry.created_at)
        .limit(policy.batch_limit)
        .with_for_update(skip_locked=True)
    )


def _record_failure(policy: RemovalPolicy, entry: Any, failure: RemovalFailure) -> None:
    entry.last_error = failure.stored
    policy.log.error(
        "%s: %s %s failed (attempt %s): %s", policy.issue, policy.label, entry.id, entry.attempts, failure.log_text
    )
    if entry.attempts >= policy.max_attempts:
        entry.stuck_at = now_utc()
        policy.log.error(
            "%s: %s %s is stuck after %s attempts; %s",
            policy.issue,
            policy.label,
            entry.id,
            entry.attempts,
            policy.stuck_outcome,
        )


async def _attempt(session: AsyncSession, policy: RemovalPolicy, entry: Any, remove: Remover) -> bool:
    entry.attempts = (entry.attempts or 0) + 1
    entry.last_attempt_at = now_utc()
    failure = await remove(entry)
    if failure is not None:
        _record_failure(policy, entry, failure)
        return False
    await session.delete(entry)
    return True


async def drain_outbox(
    session: AsyncSession, policy: RemovalPolicy, remove: Remover, only_ids: Optional[list[uuid.UUID]] = None
) -> Drained:
    """Claim and attempt the due entries, then commit.

    A removed entry is deleted; a failed one keeps its error and, after enough failures, is marked stuck.
    Entries another worker holds are not seen (SKIP LOCKED), so a lost race drains nothing.
    """
    entries = list((await session.execute(claim_statement(policy, only_ids))).scalars().all())
    removed = 0
    for entry in entries:
        removed += await _attempt(session, policy, entry, remove)
    await session.commit()
    return Drained(removed, len(entries) - removed)
