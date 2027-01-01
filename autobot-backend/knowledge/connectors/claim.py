# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who owns a fact a connector stores, and under which id (#16693, #18122).

A sync is system work: unclaimed content is a shared document. A crawl a person asked for runs inside their
write scope: it is theirs and private, whatever their role, since the request names no owner or reach.
"""

import asyncio
import hashlib
from contextlib import contextmanager
from typing import Any, Dict, Iterator, Mapping

from autobot_shared.key_material import is_key_material, value_holds_key
from autobot_shared.secret_redaction import scan_content_for_credentials
from autobot_shared.time_utils import now_utc
from knowledge.connectors.models import SourceLeftOut, SyncResult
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


def _keeps_a_key(text: str) -> bool:
    """Whether *text* holds a private key besides the PEM blocks, which the store masks as a whole.

    The store's other rules can hit a part of a key in another format and leave the rest, so they do not count.
    """
    if not is_key_material(text.encode("utf-8", errors="replace")):
        return False
    for block in reversed(scan_content_for_credentials(text)):
        if block.pattern == "pem_private_key":
            text = f"{text[: block.start]}\n{text[block.end :]}"
    return is_key_material(text.encode("utf-8", errors="replace"))


def _stores_a_key(text: str, metadata: Mapping[str, Any]) -> bool:
    return _keeps_a_key(text) or value_holds_key(metadata)  # the store masks nothing in the metadata


async def leave_out_key_material(text: str, source_id: str, metadata: Mapping[str, Any]) -> None:
    """Raise :class:`SourceLeftOut` for a source that would put a private key into the knowledge base (#24170)."""
    if await asyncio.to_thread(_stores_a_key, text, metadata):
        raise SourceLeftOut(f"{source_id} holds a private key")


def new_tally(connector_id: str) -> SyncResult:
    """An empty count for one crawl to fill in."""
    return SyncResult(connector_id=connector_id, started_at=now_utc(), completed_at=None, status="running")


def ingest_counts(tally: SyncResult) -> Dict[str, int]:
    """Pages newly stored, already in the knowledge base, and not stored: failed, or left out on purpose."""
    not_stored = len(tally.errors) + tally.sources_left_out
    return {"stored": tally.added, "duplicate": tally.duplicates, "failed": not_stored}


def ingest_report(tally: SyncResult) -> Dict[str, Any]:
    """:func:`ingest_counts` for a route's answer; not a success when no page is in the KB though some were read."""
    report: Dict[str, Any] = ingest_counts(tally)
    if report["failed"] and not (tally.added or tally.duplicates):
        report.update(success=False, error="No crawled page was stored")
    return report


def ingest_note(tally: SyncResult, ingest: bool) -> str:
    """The counts as a line of an agent tool's answer; empty when ingest was not asked for."""
    if not ingest:
        return ""
    return "\nKnowledge base: {stored} stored, {duplicate} already there, {failed} not stored.\n".format(
        **ingest_counts(tally)
    )
