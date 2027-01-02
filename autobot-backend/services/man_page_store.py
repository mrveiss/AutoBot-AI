# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How a man page's text gets into the knowledge base without losing a person's edit (#24106).

``store_page_text`` writes a page as one fact (the ingestion path and the scan task), ``store_page_document`` as a
document in chunks (the host scan). Both decide by :func:`may_replace_page_text`, write only over the fact that was
judged, and keep a pending mark on the text until its vectors are written.
"""

from __future__ import annotations

from collections import Counter
from enum import Enum
from itertools import zip_longest
from typing import NamedTuple, Optional

from autobot_shared.content_digest import content_digest
from autobot_shared.logging_manager import get_logger
from knowledge.document_ingest import chunk_fact_id, chunk_texts, chunks_held
from knowledge.ingest_sanitize import sanitize_fact_content
from knowledge.judged_write import JudgedFact, only_as_judged, read_judged, serve_stored_row
from knowledge.write_scope import internal_write_scope

logger = get_logger(__name__)

#: Fact metadata: the digest of the text ingestion last wrote, and whether that write is still unfinished.
TEXT_DIGEST = "man_page_text_digest"
TEXT_PENDING = "man_page_text_pending"


class PageWrite(Enum):
    """What became of one page. All but the first two are offered again by the next scan."""

    HELD = "held"  # nothing to write: the text is there, or a person's edit is kept
    STORED = "stored"
    UNFINISHED = "unfinished"  # the text is stored; its vectors are missing, or not recorded as written
    OVERTAKEN = "overtaken"  # a person wrote while the page was stored, and has the last word
    REFUSED = "refused"  # the store did not take it

    @property
    def is_done(self) -> bool:
        """Whether the page needs no further scan."""
        return self in (PageWrite.HELD, PageWrite.STORED)


class BatchOutcome(NamedTuple):
    """How many pages were stored (*unfinished* of them without vectors), refused, overtaken or already held."""

    indexed: int = 0
    storage_failed: int = 0
    unfinished: int = 0
    overtaken: int = 0
    held: int = 0

    @classmethod
    def of(cls, writes: Counter) -> BatchOutcome:
        """The counts of a ``Counter`` of :class:`PageWrite`."""
        unfinished = writes[PageWrite.UNFINISHED]
        stored = writes[PageWrite.STORED] + unfinished
        return cls(stored, writes[PageWrite.REFUSED], unfinished, writes[PageWrite.OVERTAKEN], writes[PageWrite.HELD])

    def plus(self, other: BatchOutcome) -> BatchOutcome:
        return BatchOutcome(*(mine + theirs for mine, theirs in zip(self, other)))

    @property
    def nothing_taken(self) -> bool:
        """Whether the store refused every page it was given."""
        return bool(self.storage_failed) and not (self.indexed or self.overtaken or self.held)

    @property
    def open_items(self) -> dict:
        """The pages the next scan takes up again, by reason, under the names the routes and the scan task answer."""
        return {
            "items_failed": self.storage_failed,
            "items_without_vectors": self.unfinished,
            "items_overtaken": self.overtaken,
        }

    def __str__(self) -> str:
        again = f"{self.unfinished} without vectors yet, {self.overtaken} edited meanwhile"
        return f"{self.indexed} man pages ({self.storage_failed} failed, {again})"


async def store_page_text(kb, content: str, metadata: dict) -> PageWrite:
    """Make the knowledge base hold this text of a page.

    A known ``unique_key`` is answered ``duplicate`` whatever the text says, so a changed page updates its fact,
    unless a person edited it.
    """
    text = sanitize_fact_content(content, dict(metadata))[0]
    metadata = {**metadata, TEXT_DIGEST: content_digest(text), TEXT_PENDING: True}
    with internal_write_scope():
        result = await kb.store_fact(content=content, metadata=metadata) or {}
    fact_id = result.get("fact_id", "")
    if result.get("status") != "duplicate":
        return await _finish_text(kb, result, None, fact_id, text)
    fact = await read_judged(kb, fact_id)
    if fact is None:
        return PageWrite.REFUSED
    return await _refresh_page_fact(kb, fact, content, text)


def may_replace_page_text(fact: JudgedFact, text: Optional[str]) -> bool:
    """The one rule for a held man-page fact: writing *text* over it loses no person's edit.

    True when it already says *text*, or says what ingestion last wrote. A fact stored before the digest may also
    take a new text when no update ever stamped it (an edit does; so do some automatic writers, and those facts
    are kept). A *text* of None drops the fact, which that last case never allows. Metadata that cannot be read
    allows nothing.
    """
    held = fact.metadata
    if held is None:
        return False
    if fact.content == text or held.get(TEXT_DIGEST) == content_digest(fact.content):
        return True
    return text is not None and TEXT_DIGEST not in held and "updated_at" not in held


def _log_kept(fact_id: str) -> None:
    logger.info("Man page fact %s keeps its text: edited since ingestion, or no record of what was", fact_id)


async def _refresh_page_fact(kb, fact: JudgedFact, content: str, text: str) -> PageWrite:
    """Bring a held page fact up to *text* (*content* sanitized); a text ingestion did not write is kept."""
    held = fact.metadata or {}
    if not may_replace_page_text(fact, text):
        _log_kept(fact.fact_id)
        return PageWrite.HELD
    if fact.content != text or held.get(TEXT_PENDING):
        return await _write_page_text(kb, fact, content, text)
    if held.get(TEXT_DIGEST) == content_digest(text):
        return PageWrite.HELD
    # A fact stored before the digest, with this very text.
    recorded = await _record_text(kb, fact.fact_id, text)
    return PageWrite.HELD if recorded is PageWrite.STORED else recorded


async def _write_page_text(kb, fact: JudgedFact, content: str, text: str) -> PageWrite:
    """Write the text, marked as pending, over nothing but the fact that was judged."""
    marks = {TEXT_DIGEST: content_digest(text), TEXT_PENDING: True}
    with only_as_judged({fact.fact_id: fact.row}):
        updated = await kb.update_fact(fact.fact_id, content=content, metadata=marks, touch=False)
    return await _finish_text(kb, updated, fact, fact.fact_id, text)


async def _finish_text(kb, written: dict, judged: Optional[JudgedFact], fact_id: str, text: str) -> PageWrite:
    """Clear the pending mark of a text that was *written* with its vectors; without them it stays."""
    if written.get("status") == "success" and not written.get("search_stale"):
        return await _record_text(kb, fact_id, text)
    return await _what_became_of(kb, written, judged, fact_id, text)


async def _what_became_of(kb, written: dict, judged: Optional[JudgedFact], fact_id: str, text: str) -> PageWrite:
    """What became of a write that was answered as an error, or without its vectors: the row says it.

    The row is written before its Redis copy and the vectors. So when the row holds the page's text, or another one
    than its copy does, the copy or the vectors can be the older ones, and are brought in line with the row here.
    """
    failed = written.get("status") != "success"
    now = await read_judged(kb, fact_id) if fact_id else None
    if now is None:
        return PageWrite.REFUSED if failed else PageWrite.OVERTAKEN
    if now.content == text:
        if failed:
            await serve_stored_row(kb, fact_id)
        return PageWrite.UNFINISHED
    if failed and judged is not None and now.row == judged.row:
        return PageWrite.REFUSED  # nothing was written
    if now.metadata is None or not failed:  # a refused write left the edit's copy and vectors alone
        await serve_stored_row(kb, fact_id)
    return PageWrite.OVERTAKEN


async def _record_text(kb, fact_id: str, text: str, pending: bool = False) -> PageWrite:
    """Record *text* as what ingestion wrote, and whether its vectors are still *pending*.

    Only while the fact says it, before and after: a write that came in between has the last word and is served.
    """
    marks = {TEXT_DIGEST: content_digest(text), TEXT_PENDING: pending}
    fact, marked = await read_judged(kb, fact_id), {}
    if fact is not None and fact.content == text and fact.metadata is not None:
        with only_as_judged({fact_id: fact.row}):
            marked = await kb.update_fact(fact_id, metadata=marks, touch=False)
        fact = await read_judged(kb, fact_id)
    if fact is None:
        return PageWrite.OVERTAKEN
    if fact.content != text:
        await serve_stored_row(kb, fact_id)
        return PageWrite.OVERTAKEN
    return PageWrite.STORED if marked.get("status") == "success" and not pending else PageWrite.UNFINISHED


async def store_page_document(kb, content: str, metadata: dict, doc_id: str) -> dict:
    """``add_document`` of a scanned page under the same rule: a document a person edited is kept.

    ``status`` ``kept``: nothing was written.
    """
    chunks = chunk_texts(content)
    texts = [sanitize_fact_content(chunk, dict(metadata))[0] for chunk in chunks]
    ids = [chunk_fact_id(doc_id, index) for index in range(max(len(texts), await chunks_held(kb, doc_id)))]
    before = {fact_id: await read_judged(kb, fact_id) for fact_id in ids}
    for fact_id, text in zip_longest(ids, texts):
        fact = before[fact_id]
        if fact is not None and not may_replace_page_text(fact, text):
            _log_kept(fact_id)
            return {"status": "kept", "fact_id": fact_id}
    metadata = {**metadata, TEXT_PENDING: True}
    with internal_write_scope(), only_as_judged({fact_id: held and held.row for fact_id, held in before.items()}):
        result = await kb.add_document(content=content, metadata=metadata, doc_id=doc_id)
    unfound = bool(result.get("search_stale"))
    writes = [
        await _finish_chunk(kb, before[fact_id], fact_id, chunk, text, unfound)
        for fact_id, chunk, text in zip(ids, chunks, texts)
    ]
    return _document_answer(result, {PageWrite.UNFINISHED, *writes} if unfound else set(writes))


def _document_answer(result: dict, writes: set) -> dict:
    """*result* of ``add_document`` when every chunk is done; else an error that says what is missing."""
    if all(write.is_done for write in writes):
        return result
    message = "The page is not stored completely"
    if PageWrite.OVERTAKEN in writes:
        message = "The page was edited while it was stored; the edit is kept"
    elif writes <= {PageWrite.STORED, PageWrite.HELD, PageWrite.UNFINISHED} and result.get("status") in (
        "success",
        "duplicate",
    ):
        message = "The text of the page is stored, its vectors are not"
    return {"status": "error", "message": message}


async def _finish_chunk(
    kb, before: Optional[JudgedFact], fact_id: str, chunk: str, text: str, unfound: bool
) -> PageWrite:
    """:func:`_finish_text` for one chunk of a document; one that ``add_document`` did not get to is left alone."""
    now = await read_judged(kb, fact_id)
    if now is None or (now.content != text and before is not None and now.row == before.row):
        return PageWrite.HELD  # the document's own status says that it is not complete
    held = now.metadata or {}
    if now.content == text and held.get(TEXT_PENDING) and before is not None and before.content == text:
        return await _write_page_text(kb, now, chunk, text)  # an earlier run did not get to its vectors
    if held.get(TEXT_DIGEST) == content_digest(text) and not held.get(TEXT_PENDING):
        return PageWrite.HELD
    return await _record_text(kb, fact_id, text, pending=unfound)
