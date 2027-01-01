# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Legacy rows that share one name in one target vault: what the three legacy-secret importers do (#21899).

``secrets`` holds one row per ``(owner_vault, name)`` (#17850), and the #17850 ruling says that age, id and lookup
order never choose between different copies. So an importer hands every readable row here at once, and per name:

* one content (the same value, type and expiry) and a free name: one row is created, and the other legacy ids
  are reported as held by it;
* one content and one existing row that already holds that value: nothing is written, the ids are reported as held;
* anything else: nothing is written for that name, and every id is reported for a person to decide.

The legacy rows are never changed or removed. Reports carry ids only, never a name or a value.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.secrets_vault import VaultRef
from models.secret import Secret
from models.secret_grant import SecretGrant
from services.envelope_secrets_service import EnvelopeSecretsService, SecretConflictError


@dataclass(frozen=True)
class PendingSecret:
    """One readable legacy row, sealed and not yet persisted."""

    source_id: str
    secret: Secret
    grant: SecretGrant
    plaintext: bytes = field(repr=False)


@dataclass(frozen=True)
class NameClash:
    """Legacy rows left out for a person to decide, and the unified rows already holding their name."""

    source_ids: tuple[str, ...]
    secret_ids: tuple[str, ...] = ()


@dataclass
class SecretImportReport:
    """Reconciliation counts for one import run.

    ``total`` is ``imported + skipped_existing + len(failed) + len(held_already) + clashed``.
    """

    total: int = 0
    imported: int = 0
    skipped_existing: int = 0
    failed: list[str] = field(default_factory=list)
    #: legacy row id -> id of the unified row that already holds its name and value
    held_already: dict[str, str] = field(default_factory=dict)
    clashes: list[NameClash] = field(default_factory=list)

    @property
    def clashed(self) -> int:
        """How many legacy rows are waiting for a person."""
        return sum(len(clash.source_ids) for clash in self.clashes)


async def _holder_ids(session: AsyncSession, owner_vault: str, name: str) -> list:
    rows = await session.execute(select(Secret.id).where(Secret.owner_vault == owner_vault, Secret.name == name))
    return list(rows.scalars().all())


def _one_content(group: list[PendingSecret]) -> bool:
    """Whether the rows are interchangeable, so that keeping any one of them decides nothing."""
    return len({(p.plaintext, p.secret.type, p.secret.expires_at) for p in group}) == 1


def _clash(group: list[PendingSecret], holders: list, report: SecretImportReport) -> None:
    ids = tuple(sorted(str(h) for h in holders))
    report.clashes.append(NameClash(tuple(p.source_id for p in group), ids))


async def _settle_against(
    session: AsyncSession, service: EnvelopeSecretsService, group: list, holders: list, report: SecretImportReport
) -> None:
    """The name is taken: held only if the single holder is usable and has this value, otherwise a clash."""
    first = group[0]
    if len(holders) == 1 and _one_content(group):
        holder = await session.get(Secret, holders[0])
        try:
            await service.settle_existing(session, holder, VaultRef.parse(first.secret.owner_vault), first.plaintext)
        except SecretConflictError:
            pass
        else:
            report.held_already.update({p.source_id: str(holder.id) for p in group})
            return
    _clash(group, holders, report)


async def _create(session: AsyncSession, group: list, report: SecretImportReport) -> None:
    """Persist one row of an interchangeable *group* in its own savepoint."""
    first = group[0]
    try:
        async with session.begin_nested():
            session.add(first.secret)
            session.add(first.grant)
            await session.flush()
    except SQLAlchemyError as exc:
        # A lost race for the name is a clash like any other. Only the error's class is reported: its text
        # carries the statement's parameters, and those include the name.
        taken = isinstance(exc, IntegrityError) and await _holder_ids(
            session, first.secret.owner_vault, first.secret.name
        )
        if taken:
            _clash(group, taken, report)
        else:
            report.failed.extend(f"{p.source_id}: persist failed ({type(exc).__name__})" for p in group)
        return
    report.imported += 1
    report.held_already.update({p.source_id: str(first.secret.id) for p in group[1:]})


async def persist_by_name(
    session: AsyncSession, pending: list[PendingSecret], *, root_key: bytes, report: SecretImportReport
) -> None:
    """Persist *pending* one ``(owner_vault, name)`` at a time, recording the outcome on *report*."""
    groups: dict[tuple[str, str], list[PendingSecret]] = {}
    for item in pending:
        groups.setdefault((item.secret.owner_vault, item.secret.name), []).append(item)
    service = EnvelopeSecretsService(root_key=root_key)
    for (owner_vault, name), group in groups.items():
        holders = await _holder_ids(session, owner_vault, name)
        if holders:
            await _settle_against(session, service, group, holders, report)
        elif _one_content(group):
            await _create(session, group, report)
        else:
            _clash(group, [], report)
