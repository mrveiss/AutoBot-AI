# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Durable reads and writes for knowledge facts (#15663, #12733).

Every function here talks to the ``knowledge_facts`` table, which is the fact.
The ``fact:<id>`` Redis hash and the ChromaDB vector are projections of these
rows; ``autobot_shared/store_authority.py`` declares that relationship and
``FactsMixin.rebuild_fact_projections`` is the rebuild it promises.

Writes here are deliberately **not** best-effort. A Redis or ChromaDB failure
degrades a projection and the reconciler repairs it; a failure to write the row
means the fact was never recorded, and reporting success for that is precisely
the shape of #12733. The caller's existing error handling turns a raised
exception into an error response, so the user is told the fact was not stored
rather than discovering it missing days later.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Sequence

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, or_, select, tuple_, update

from autobot_shared.content_digest import fact_dedup_key
from autobot_shared.logging_manager import get_logger
from autobot_shared.store_authority import Store, system_of_record
from knowledge.change_events import ADDED, REMOVED, UPDATED, note_fact_change
from knowledge.judged_write import FactChanged, is_judged, judged_row
from models.knowledge_fact import KnowledgeFact
from user_management.database import get_async_session_factory

logger = get_logger(__name__)

#: Declared beside the code that writes the copies, so the authority is one jump
#: from any write site rather than a document somebody has to know exists.
SYSTEM_OF_RECORD = system_of_record("knowledge_facts")
assert SYSTEM_OF_RECORD.system_of_record is Store.POSTGRES  # nosec B101


def _metadata_for_event(row: KnowledgeFact | None) -> Dict[str, Any] | None:
    """Who could read *row*, for the change event; ``None`` for no row. Damaged metadata reads as ``{}``."""
    if row is None:
        return None
    return dict(row.metadata_json) if isinstance(row.metadata_json, dict) else {}


def content_hash(content: str) -> str:
    """The deduplication fingerprint, identical to the Redis index's."""
    return fact_dedup_key(content)


def _row_values(content: str, metadata: Dict[str, Any], *, hash_content: str | None = None) -> Dict[str, Any]:
    """The columns a fact's content and metadata determine.

    Args:
        hash_content: raw, pre-redaction content the ``content_hash`` column
            keys off instead (#13708 round 4) -- see ``knowledge/facts.py``'s
            ``_check_for_duplicates`` for why: two different secrets both
            redact to the identical placeholder and must not hash the same.
            Defaults to `content` (post-redaction) when not given.
    """
    return {
        "content": content,
        "metadata_json": metadata,
        "content_hash": content_hash(hash_content if hash_content is not None else content),
        "unique_key": metadata.get("unique_key"),
        "owner_id": metadata.get("owner_id") or metadata.get("user_id"),
        "source_session_id": metadata.get("source_session_id"),
    }


async def _row_to_write(session: Any, fact_id: str) -> KnowledgeFact | None:
    """The row a write goes over. One that was judged first is locked, and refused once it holds something else."""
    if not is_judged(fact_id):
        return await session.get(KnowledgeFact, fact_id)
    row = await session.get(KnowledgeFact, fact_id, with_for_update=True)
    if not _is_as_checked(row, judged_row(fact_id)):
        raise FactChanged("the fact changed after it was judged; nothing was written")
    return row


async def persist_fact(
    fact_id: str,
    content: str,
    metadata: Dict[str, Any],
    *,
    hash_content: str | None = None,
    only_if_new: bool = False,
) -> bool:
    """Write the durable row. Raises when the fact could not be recorded.

    ``True`` when a row was inserted, which is what a fact is counted by (#24338); ``False`` when there was one.
    With *only_if_new* an existing row is left as it is. A row that another writer adds
    between the look and the commit makes the insert fail, and that raises: neither case replaces what is there.
    """
    factory = get_async_session_factory()
    async with factory() as session:
        row = await _row_to_write(session, fact_id)
        row_values = _row_values(content, metadata, hash_content=hash_content)
        inserted = row is None
        before = _metadata_for_event(row)
        if inserted:
            session.add(KnowledgeFact(id=fact_id, **row_values))
        elif only_if_new:
            return False
        else:
            for column, value in row_values.items():
                setattr(row, column, value)
        await session.commit()
    await _note_for_embedding_switch(fact_id)
    note_fact_change(fact_id, ADDED if inserted else UPDATED, before, metadata)
    return inserted


#: The metadata key carrying a filesystem locator, as `knowledge/source_liveness`
#: defines it. Named here because this is where a change to it is detected.
_LOCATOR_KEY = "file_path"

#: Observations of the source the locator USED to name. Reset together when the
#: locator moves -- see `update_fact`.
_SOURCE_OBSERVATIONS = {
    "source_checked_at": None,
    "source_seen_at": None,
    "source_last_probe": None,
    "source_check_failures": 0,
}


async def update_fact(
    fact_id: str, content: str | None, metadata: Dict[str, Any], *, hash_content: str | None = None
) -> bool:
    """Update an existing row. ``False`` when no such fact is recorded.

    With *content* ``None`` the row keeps its content and content_hash: a caller that changes only metadata has no
    text of its own to write, and what it read may be behind the row (#24338).

    When the update moves the fact's ``file_path``, the four source-liveness
    observations are reset (#17615 review). They are statements about the document
    the OLD locator named: a `source_seen_at` carried across a relocation says a
    file nobody has looked at was seen, and #17538's retention policy reads that
    field as "last known good". *Never checked* is the truthful state for a
    locator no probe has visited.

    ``source_gone_at`` is deliberately left alone: it is an **event** written only
    when a deletion was witnessed (#17546), and clearing an event here would be
    this layer deciding the witnessed deletion did not happen. What a relocation
    should mean for that event belongs with the code that writes it.
    """
    factory = get_async_session_factory()
    async with factory() as session:
        row = await _row_to_write(session, fact_id)
        if row is None:
            return False
        before = _metadata_for_event(row)
        locator_before = before.get(_LOCATOR_KEY)
        values = _row_values(row.content if content is None else content, metadata, hash_content=hash_content)
        if content is None:
            del values["content"], values["content_hash"]
        for column, value in values.items():
            setattr(row, column, value)
        if (row.metadata_json or {}).get(_LOCATOR_KEY) != locator_before:
            for column, value in _SOURCE_OBSERVATIONS.items():
                setattr(row, column, value)
        await session.commit()
    await _note_for_embedding_switch(fact_id)
    note_fact_change(fact_id, UPDATED, before, metadata)
    return True


async def delete_fact(fact_id: str) -> bool:
    """Remove the durable row. ``False`` when there was nothing to remove."""
    factory = get_async_session_factory()
    async with factory() as session:
        row = await session.get(KnowledgeFact, fact_id)  # who could read it, for the change event
        before = _metadata_for_event(row)
        result = await session.execute(sql_delete(KnowledgeFact).where(KnowledgeFact.id == fact_id))
        await session.commit()
    await _note_for_embedding_switch(fact_id)
    if result.rowcount:
        note_fact_change(fact_id, REMOVED, before, None)
    return bool(result.rowcount)


def _is_as_checked(row: KnowledgeFact | None, checked: Dict[str, Any] | None) -> bool:
    """Whether *row* holds what :func:`load_fact` gave as *checked*; ``None`` stands for no row."""
    if row is None or checked is None:
        return row is None and checked is None
    now = (row.content, dict(row.metadata_json or {}), row.content_hash)
    return now == (checked["content"], checked["metadata"], checked.get("content_hash"))


async def delete_fact_as_checked(
    fact_id: str, checked: Dict[str, Any] | None, before_delete: Callable[[], Awaitable[Dict[str, Any] | None]]
) -> Dict[str, Any] | str:
    """Remove the row only while it is still what was *checked* (#24249, #24293).

    The row is locked from the comparison to the commit, so no write can replace it in between. *before_delete* (the
    vector delete) runs under that lock; its result, when not ``None``, is returned and the row stays. Else the
    answer is ``"removed"``, ``"changed"`` (the row holds something else: nothing was done) or ``"gone"`` (no row
    any more: nothing was done).
    """
    factory = get_async_session_factory()
    async with factory() as session:
        row = await session.get(KnowledgeFact, fact_id, with_for_update=True)
        if row is None and checked is not None:
            return "gone"
        if not _is_as_checked(row, checked):
            return "changed"
        if (failed := await before_delete()) is not None:
            return failed
        before = _metadata_for_event(row)
        if row is not None:
            await session.delete(row)
            await session.commit()
    await _note_for_embedding_switch(fact_id)
    if before is not None:
        note_fact_change(fact_id, REMOVED, before, None)
    return "removed"


async def while_stored(fact_id: str, then: Callable[[str, Dict[str, Any]], Awaitable[None]]) -> bool:
    """Await *then* with the text and metadata of the row, under its lock; ``False`` when there is no row (#24249).

    A write commits its row before it projects it. So no write can replace the row, and project the newer text,
    until *then* is done with this one.
    """
    factory = get_async_session_factory()
    async with factory() as session:
        row = await session.get(KnowledgeFact, fact_id, with_for_update=True)
        if row is None:
            return False
        await then(row.content, dict(row.metadata_json or {}))
    return True


async def _note_for_embedding_switch(fact_id: str) -> None:
    """Every durable write, so a running embedding-model switch replays it before cutover (#19379)."""
    from knowledge.embedding_switch import note_write

    await note_write(fact_id)


async def load_fact(fact_id: str) -> Dict[str, Any] | None:
    """The fact as recorded, with the time its row was created, or ``None``. Never consults Redis."""
    factory = get_async_session_factory()
    async with factory() as session:
        row = await session.get(KnowledgeFact, fact_id)
        if row is None:
            return None
        return {
            "content": row.content,
            "metadata": dict(row.metadata_json or {}),
            "content_hash": row.content_hash,
            "created_at": row.created_at,
        }


async def existing_fact_ids(fact_ids: Sequence[str]) -> set[str]:
    """Which of *fact_ids* have a durable row. Ids only: no content or metadata is read."""
    if not fact_ids:
        return set()
    factory = get_async_session_factory()
    async with factory() as session:
        found = await session.execute(select(KnowledgeFact.id).where(KnowledgeFact.id.in_(list(fact_ids))))
        return set(found.scalars().all())


#: The most copies of one text a duplicate check reads. A copy past it is missed (stored again), never misjudged.
SAME_CONTENT_LIMIT = 200


async def facts_for_content_hash(digest: str) -> list[tuple[str, Dict[str, Any]]]:
    """``(id, metadata)`` of the facts carrying *digest*, in one query: each owner has their own copy (#18122)."""
    columns = select(KnowledgeFact.id, KnowledgeFact.metadata_json)
    factory = get_async_session_factory()
    async with factory() as session:
        found = await session.execute(columns.where(KnowledgeFact.content_hash == digest).limit(SAME_CONTENT_LIMIT))
        return [(fact_id, dict(metadata or {})) for fact_id, metadata in found.all()]


async def digests_and_metadata(fact_ids: Sequence[str]) -> Dict[str, tuple[str | None, Dict[str, Any]]]:
    """``(recorded text digest, metadata)`` of each of *fact_ids* that has a row (#24057)."""
    columns = select(KnowledgeFact.id, KnowledgeFact.content_hash, KnowledgeFact.metadata_json)
    factory = get_async_session_factory()
    async with factory() as session:
        found = await session.execute(columns.where(KnowledgeFact.id.in_(list(fact_ids))))
        return {fact_id: (digest, dict(metadata or {})) for fact_id, digest, metadata in found.all()}


async def facts_of_watched_file(folder_id: str, file_path: str) -> list[tuple[str, Dict[str, Any]]]:
    """``(id, metadata)`` of what was stored from one file of a watched folder (#24057)."""
    recorded = KnowledgeFact.metadata_json
    columns = select(KnowledgeFact.id, recorded).where(
        recorded["file_path"].astext == file_path, recorded["folder_id"].astext == folder_id
    )
    factory = get_async_session_factory()
    async with factory() as session:
        return [(fact_id, dict(metadata or {})) for fact_id, metadata in (await session.execute(columns)).all()]


async def metadata_of_document(doc_id: str, chunk_prefix: str) -> list[Dict[str, Any]]:
    """The metadata of every fact stored as *doc_id* or as a chunk of it, whatever count it says it has (#24057)."""
    columns = select(KnowledgeFact.metadata_json).where(
        or_(KnowledgeFact.id == doc_id, KnowledgeFact.id.startswith(chunk_prefix, autoescape=True))
    )
    factory = get_async_session_factory()
    async with factory() as session:
        return [dict(metadata or {}) for metadata in (await session.execute(columns)).scalars()]


async def fact_ids_for_unique_key(unique_key: str) -> list[str]:
    """Every recorded fact carrying *unique_key*, for idempotent ingest."""
    factory = get_async_session_factory()
    async with factory() as session:
        found = await session.execute(select(KnowledgeFact.id).where(KnowledgeFact.unique_key == unique_key))
        return list(found.scalars().all())


def backfill_candidates() -> tuple:
    """Rows the #16693 backfill may change: flagged by its migration, still unowned and unset.

    Only migration 20260914_092 sets the flag, so a fact stored after deploy is never a
    candidate, whatever its metadata imitates. ``->>`` is NULL when a key is absent or
    holds JSON null.
    """
    return (
        KnowledgeFact.visibility_backfill_candidate.is_(True),
        KnowledgeFact.owner_id.is_(None),
        KnowledgeFact.metadata_json["visibility"].astext.is_(None),
    )


async def clear_backfill_candidates(fact_ids: Sequence[str]) -> None:
    """Drop the backfill flag from *fact_ids*, which the backfill has decided for good.

    Row-only by design: the flag lives in this column and nowhere else, so clearing it
    moves no projection out of step.
    """
    if not fact_ids:
        return
    factory = get_async_session_factory()
    async with factory() as session:
        await session.execute(
            update(KnowledgeFact).where(KnowledgeFact.id.in_(list(fact_ids))).values(visibility_backfill_candidate=None)
        )
        await session.commit()


async def count_facts(*conditions) -> int:
    """How many recorded facts satisfy every one of *conditions*."""
    factory = get_async_session_factory()
    async with factory() as session:
        found = await session.execute(select(func.count()).select_from(KnowledgeFact).where(*conditions))
        return int(found.scalar_one())


async def database_now() -> datetime:
    """The time by the database's clock, which is what sets ``created_at``."""
    factory = get_async_session_factory()
    async with factory() as session:
        return (await session.execute(select(func.now()))).scalar_one()


async def count_facts_through(ceiling: datetime) -> int:
    """How many facts were recorded up to *ceiling*: what a wipe planned then would remove (#21048)."""
    return await count_facts(KnowledgeFact.created_at <= ceiling)


async def delete_facts_through(ceiling: datetime) -> int:
    """Remove every row recorded up to *ceiling*, for the approved knowledge wipe (#21048); how many went."""
    factory = get_async_session_factory()
    async with factory() as session:
        result = await session.execute(sql_delete(KnowledgeFact).where(KnowledgeFact.created_at <= ceiling))
        await session.commit()
    return result.rowcount


async def iter_facts(batch_size: int = 500, *, where: tuple = ()) -> AsyncIterator[List[Dict[str, Any]]]:
    """Every fact recorded when iteration began, oldest first, a batch at a time.

    Keyset-paged on ``(created_at, id)`` under a captured ceiling, not on ``id``
    alone. ``id`` is a UUID4, so it carries no order: a row committed during
    iteration lands at a random point and one that lands *below* the cursor is
    never seen again. For a rebuild that is the worst possible failure — it
    reports success having silently skipped a fact.

    ``created_at`` supplies the order and the ceiling excludes anything created
    after the walk started, which needs no chasing: a fact created now is
    projected by its own write path. ``id`` breaks ties so two rows sharing a
    timestamp cannot hide each other. *where* narrows the walk to rows satisfying every
    clause in it, such as :func:`backfill_candidates`.
    """
    factory = get_async_session_factory()
    ceiling = datetime.now(tz=timezone.utc)
    after: tuple[datetime, str] | None = None
    while True:
        async with factory() as session:
            query = select(KnowledgeFact).where(KnowledgeFact.created_at <= ceiling, *where)
            if after is not None:
                query = query.where(tuple_(KnowledgeFact.created_at, KnowledgeFact.id) > after)
            rows = await session.execute(query.order_by(KnowledgeFact.created_at, KnowledgeFact.id).limit(batch_size))
            batch = list(rows.scalars())
        if not batch:
            return
        after = (batch[-1].created_at, batch[-1].id)
        yield [{"fact_id": r.id, "content": r.content, "metadata": dict(r.metadata_json or {})} for r in batch]


async def record_vector_seen(fact_id: str) -> None:
    """Stamp when ChromaDB last confirmed a vector. An observation, not a flag.

    Nothing reads this to decide whether a fact is vectorised -- that question is
    answered by asking ChromaDB (#15663 rule 3, and the drift #12733 hit). It
    exists so a reconciler can report *when* it last agreed with the vector store.
    """
    factory = get_async_session_factory()
    async with factory() as session:
        await session.execute(
            update(KnowledgeFact)
            .where(KnowledgeFact.id == fact_id)
            .values(vector_seen_at=datetime.now(tz=timezone.utc))
        )
        await session.commit()
