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
* anything else, including a legacy row under that name which could not be read: nothing is written for that
  name, and every id is reported for a person to decide.

The legacy rows are never changed or removed. Reports carry ids only, never a name or a value.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.secrets_envelope import derive_vault_key
from models.secret import Secret
from models.secret_grant import SecretGrant
from services.envelope_secrets_service import SecretAccessError, SecretConflictError, open_grant, require_reusable


@dataclass(frozen=True)
class PendingSecret:
    """One readable legacy row, sealed and not yet persisted."""

    source_id: str
    secret: Secret
    grant: SecretGrant
    plaintext: bytes = field(repr=False)


@dataclass(frozen=True)
class UnreadableRow:
    """A legacy row whose value or terms could not be read, by the vault and name it would have taken."""

    source_id: str
    owner_vault: str
    name: object = field(repr=False)


@dataclass(frozen=True)
class NameClash:
    """Legacy rows left out for a person to decide, and the unified rows already holding their name."""

    source_ids: tuple[str, ...]
    secret_ids: tuple[str, ...] = ()
    #: rows under the same name that could not be read; each is also in the report's ``failed``
    unreadable_ids: tuple[str, ...] = ()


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


async def _holders(session: AsyncSession, owner_vault: str, name: str) -> list[tuple[Secret, SecretGrant | None]]:
    """The unified rows under *name* in *owner_vault*, each with that vault's grant on it."""
    own_grant = and_(SecretGrant.secret_id == Secret.id, SecretGrant.grantee == owner_vault)
    query = select(Secret, SecretGrant).outerjoin(SecretGrant, own_grant)
    async with session.begin_nested():  # a refused lookup must not poison the caller's transaction
        rows = await session.execute(query.where(Secret.owner_vault == owner_vault, Secret.name == name))
        return [(row[0], row[1]) for row in rows.all()]


async def _insert(session: AsyncSession, item: PendingSecret) -> None:
    async with session.begin_nested():
        session.add(item.secret)
        session.add(item.grant)
        await session.flush()


def _utc(value: datetime | None) -> datetime | None:
    """*value* as aware UTC; a naive value was stored as UTC."""
    return value if value is None or value.tzinfo else value.replace(tzinfo=timezone.utc)


def _terms(secret: Secret) -> tuple:
    return secret.type, _utc(secret.expires_at)


def _one_content(group: list[PendingSecret]) -> bool:
    """Whether the rows are interchangeable, so that keeping any one of them decides nothing."""
    return len({(p.plaintext, *_terms(p.secret)) for p in group}) == 1


def _clash(group: list[PendingSecret], holders: list, report: SecretImportReport, unreadable: tuple = ()) -> None:
    ids = tuple(sorted(str(secret.id) for secret, _grant in holders))
    report.clashes.append(NameClash(tuple(p.source_id for p in group), ids, unreadable))


async def _holds(holder: Secret, grant: SecretGrant | None, item: PendingSecret, root_key: bytes) -> bool:
    """Whether *holder* is usable and has the value, type and expiry of *item*."""
    vault = item.secret.owner_vault

    async def _read() -> bytes:
        if grant is None or holder.sealed_value is None:
            raise SecretAccessError("the holder cannot be opened")
        return open_grant(holder, grant, derive_vault_key(root_key, vault))

    try:
        await require_reusable(holder, _read, item.plaintext)
    except SecretConflictError:
        return False
    return _terms(holder) == _terms(item.secret)


async def _settle_against(group: list, holders: list, root_key: bytes, report: SecretImportReport) -> None:
    """The name is taken: held only if the single holder matches the whole group, otherwise a clash."""
    if len(holders) == 1 and _one_content(group):
        holder, grant = holders[0]
        if await _holds(holder, grant, group[0], root_key):
            report.held_already.update({p.source_id: str(holder.id) for p in group})
            return
    _clash(group, holders, report)


async def _create(session: AsyncSession, group: list, root_key: bytes, report: SecretImportReport) -> None:
    """Persist one row of an interchangeable *group*; a lost race for the name is settled against the winner."""
    first = group[0]
    try:
        await _insert(session, first)
    except IntegrityError:
        holders = await _holders(session, first.secret.owner_vault, first.secret.name)
        if not holders:
            raise
        await _settle_against(group, holders, root_key, report)
        return
    report.imported += 1
    report.held_already.update({p.source_id: str(first.secret.id) for p in group[1:]})


async def _persist_name(
    session: AsyncSession, group: list, unreadable: tuple, root_key: bytes, report: SecretImportReport
) -> None:
    holders = await _holders(session, group[0].secret.owner_vault, group[0].secret.name)
    if unreadable or (not holders and not _one_content(group)):
        _clash(group, holders, report, unreadable)
    elif holders:
        await _settle_against(group, holders, root_key, report)
    else:
        await _create(session, group, root_key, report)


def _by_name(pending: list[PendingSecret], report: SecretImportReport) -> dict[tuple[str, str], list]:
    groups: dict[tuple[str, str], list[PendingSecret]] = {}
    for item in pending:
        if not isinstance(item.secret.name, str):
            report.failed.append(f"{item.source_id}: name is not text")
            continue
        groups.setdefault((item.secret.owner_vault, item.secret.name), []).append(item)
    return groups


async def persist_by_name(
    session: AsyncSession,
    pending: list[PendingSecret],
    *,
    root_key: bytes,
    report: SecretImportReport,
    unreadable: Sequence[UnreadableRow] = (),
) -> None:
    """Persist *pending* one ``(owner_vault, name)`` at a time, recording the outcome on *report*."""
    for (owner_vault, name), group in _by_name(pending, report).items():
        blocked = tuple(u.source_id for u in unreadable if (u.owner_vault, u.name) == (owner_vault, name))
        try:
            await _persist_name(session, group, blocked, root_key, report)
        except (SQLAlchemyError, ValueError) as exc:
            # Only the error's class: its text carries the statement's parameters, and those include the name.
            report.failed.extend(f"{p.source_id}: persist failed ({type(exc).__name__})" for p in group)
