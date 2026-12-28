# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who owns a fact a connector stores, and under which id (#16693, #18122).

A sync is system work: unclaimed content is a shared document. A crawl a person asked for runs inside their
write scope: it is theirs and private, whatever their role, since the request names no owner or reach.
"""

import hashlib
from contextlib import contextmanager
from typing import Any, Dict, Iterator

from autobot_shared.time_utils import now_utc
from knowledge.connectors.models import SyncResult
from knowledge.ingestion_visibility import stamp_if_document
from knowledge.ownership import VisibilityLevel
from knowledge.write_scope import current_caller_write, retention_exempt_writes, server_source_type


def claim_for_writer(metadata: Dict[str, Any], source_id: str) -> str:
    """Stamp *metadata* for storage and return the fact id to store it under.

    A caller's id is their own: *source_id* is derived from the URL, so sharing it would let one person's
    crawl overwrite, and take over, the fact a sync or another person stored for the same page.
    """
    caller = current_caller_write()
    if caller is None:
        stamp_if_document(metadata)
        return source_id
    metadata.update(owner_id=caller.user_id, visibility=VisibilityLevel.PRIVATE.value)
    if caller.org_id:
        metadata["organization_id"] = caller.org_id
    return hashlib.sha256(f"{caller.user_id}:{source_id}".encode("utf-8")).hexdigest()[:32]


@contextmanager
def writing_for(metadata: Dict[str, Any], source_id: str) -> Iterator[str]:
    """:func:`claim_for_writer`'s id, for a store made in this block that keeps the page's ``source_type``."""
    with server_source_type(metadata["source_type"]), retention_exempt_writes():
        yield claim_for_writer(metadata, source_id)


async def settle_stored_source(kb: Any, fact_id: str, stored: Dict[str, Any], source_id: str) -> None:
    """Raise when the source was not stored; drop its earlier text when the new one is found elsewhere (#23881)."""
    from knowledge.document_ingest import drop_replaced_by_duplicate  # lazy: pulls the KB stack in

    if stored.get("status") == "error":
        raise RuntimeError("store_fact failed for source %s: %s" % (source_id, stored.get("message")))
    await drop_replaced_by_duplicate(kb, fact_id, stored)


def new_tally(connector_id: str) -> SyncResult:
    """An empty count for one crawl to fill in."""
    return SyncResult(connector_id=connector_id, started_at=now_utc(), completed_at=None, status="running")


def ingest_counts(tally: SyncResult) -> Dict[str, int]:
    """Pages newly stored, already in the knowledge base, and not stored."""
    return {"stored": tally.added, "duplicate": tally.duplicates, "failed": len(tally.errors)}


def ingest_report(tally: SyncResult) -> Dict[str, Any]:
    """:func:`ingest_counts` for a route's answer; not a success when pages failed and none is in the KB."""
    report: Dict[str, Any] = ingest_counts(tally)
    if tally.errors and not (tally.added or tally.duplicates):
        report.update(success=False, error="No crawled page was stored")
    return report


def ingest_note(tally: SyncResult, ingest: bool) -> str:
    """The counts as a line of an agent tool's answer; empty when ingest was not asked for."""
    if not ingest:
        return ""
    return "\nKnowledge base: {stored} stored, {duplicate} already there, {failed} not stored.\n".format(
        **ingest_counts(tally)
    )
