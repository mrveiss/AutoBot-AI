# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a context reindex reads: each chunk's row, and the durable record of the fact it belongs to (#23802).

The record is the source of truth for a chunk's document, for who may read it and for whether search serves
it. The row's own reference keys
are used only to find the record: the vector writer puts the literal string ``"None"`` in them when a fact has
no source relationship.
"""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, NamedTuple

from autobot_shared.content_digest import content_digest
from knowledge.ownership import AccessLevel, VisibilityLevel
from knowledge.quarantine import is_quarantined
from knowledge.serving import is_servable
from knowledge.utils import decode_id_list
from knowledge.vector_repair import ABSENT_REFERENCE_VALUES, fact_id_from_metadata

#: The caller's quarantine-filtered read of chunks by id: ``(id, document, metadata, vector length)`` each.
Fetch = Callable[[Any, list], Awaitable[list]]

SKIP_FACT_NOT_FOUND = "fact_not_found"
SKIP_NO_DOCUMENT = "no_document"
SKIP_QUARANTINED = "quarantined"
SKIP_WITHHELD = "withheld"
SKIP_CHANGED = "changed_during_run"

#: The key of a vector row that says which group its context was written for (:func:`context_group`).
CONTEXT_GROUP_FIELD = "context_group"

#: The metadata fields :func:`group_key` reads.
GROUP_FIELDS = frozenset(
    {"owner_id", "user_id", "visibility", "access_level", "organization_id", "shared_with", "group_ids", "document_id"}
)


class ReadChunk(NamedTuple):
    """One chunk as read: its row, and its fact record (``None`` when there is none)."""

    row_id: str
    text: str
    metadata: dict
    length: int
    fact: dict | None

    @property
    def record(self) -> dict:
        """The fact record's metadata; empty without a record."""
        return (self.fact or {}).get("metadata") or {}

    @property
    def recorded_text(self) -> str | None:
        """The fact record's text; ``None`` without a record."""
        return (self.fact or {}).get("content")


async def recorded_facts(fact_ids: list[str]) -> dict[str, dict]:
    """``{fact id: record}`` of the recorded facts among *fact_ids*, in one query; raises when it fails."""
    from knowledge import fact_store
    from models.knowledge_fact import KnowledgeFact

    found: dict[str, dict] = {}
    async for batch in fact_store.iter_facts(len(fact_ids), where=(KnowledgeFact.id.in_(fact_ids),)):
        found.update({fact["fact_id"]: fact for fact in batch})
    return found


async def read_chunks(collection: Any, row_ids: list, fetch: Fetch) -> list[ReadChunk]:
    """The rows *fetch* still returns for *row_ids*, each with its fact record."""
    rows = await fetch(collection, row_ids)
    if not rows:
        return []
    fact_ids = {row_id: fact_id_from_metadata(metadata or {}) or row_id for row_id, _, metadata, _ in rows}
    facts = await recorded_facts(list(set(fact_ids.values())))
    return [
        ReadChunk(row_id, text or "", metadata or {}, length, facts.get(fact_ids[row_id]))
        for row_id, text, metadata, length in rows
    ]


def document_of(metadata: dict) -> str:
    """The document id the fact record holds; an absent one is ``""``."""
    document_id = str(metadata.get("document_id") or "")
    return "" if document_id in ABSENT_REFERENCE_VALUES else document_id


def _plain(value: Any) -> str:
    """*value* as a store holds it: an enum member gives its value, not ``Class.MEMBER``."""
    return str(getattr(value, "value", value))


def group_key(metadata: dict) -> tuple:
    """Chunks with the same key belong to one document and are read by the same readers.

    Everything ``KnowledgeOwnership.check_access`` decides from, with its defaults, and the document id.
    """
    return (
        str(metadata.get("owner_id") or metadata.get("user_id") or ""),
        _plain(metadata.get("visibility") or VisibilityLevel.PRIVATE),
        _plain(metadata.get("access_level") or AccessLevel.USER_CONTENT),
        str(metadata.get("organization_id") or ""),
        tuple(sorted(decode_id_list(metadata.get("shared_with")))),
        tuple(sorted(decode_id_list(metadata.get("group_ids")))),
        document_of(metadata),
    )


def context_group(metadata: dict) -> str:
    """:func:`group_key` of *metadata*, in the form a vector row holds it."""
    return content_digest(json.dumps(group_key(metadata)))


def chunk_skip_reason(chunk: ReadChunk) -> str | None:
    """Why *chunk* is neither enriched nor summarised, or ``None``."""
    if chunk.fact is None:
        return SKIP_FACT_NOT_FOUND
    if is_quarantined(chunk.fact):
        return SKIP_QUARANTINED
    if not is_servable(chunk.fact):  # rejected, superseded, expired: what search withholds
        return SKIP_WITHHELD
    return None if document_of(chunk.record) else SKIP_NO_DOCUMENT


def unchanged(before: ReadChunk, now: ReadChunk | None) -> bool:
    """Whether a chunk read as not yet enriched is still that: same texts, same group, still to be served."""
    if now is None or now.metadata.get("has_context") or chunk_skip_reason(now) is not None:
        return False
    return (
        now.text == before.text
        and now.recorded_text == before.recorded_text
        and group_key(now.record) == group_key(before.record)
    )
