# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The pieces of one document are embedded together and stored with one call per batch (#24626).

A refused call is halved until the piece that causes it is alone. A piece too long for the model is
then split, and dropped if that does not help, and its neighbours go through in a batch again. Any
other refusal of a single piece is raised, so the document fails and nothing further is halved.
"""

from datetime import datetime, timezone
from functools import partial
from typing import Any, Callable, Dict, List, NamedTuple, Set, Tuple

from autobot_shared.env_utils import env_registered
from autobot_shared.logging_manager import get_logger
from knowledge.chunk_identity import doc_chunk_id, stamp_chunk_id
from knowledge.platform_docs import PLATFORM_DOCS_GRANT
from services.knowledge.doc_index_lease import writing_under_lease
from services.knowledge.sync_queue_in_work import writing_under_claim

logger = get_logger(__name__)

BATCH_SIZE = env_registered("AUTOBOT_DOC_INDEX_BATCH_SIZE")
MAX_SPLIT_DEPTH = 4
_PRIORITIES = {1: "critical", 2: "high", 3: "medium"}
_LENGTH_ERROR_PHRASES = (
    "too large",
    "input too long",
    "input is too long",
    "prompt is too long",
    "text is too long",
    "token limit exceeded",
    "too many tokens",
    "sequence length",
    "context length",
    "context size",
    "context window",
    "input length",
    "maximum length",
    "max_length",
    "input truncated",
)
_RATE_LIMIT_PHRASES = ("rate limit", "per minute", "per min ")  # a quota, whatever else the message says


class Piece(NamedTuple):
    """One row to be: its id, text and metadata, and the id of the chunk it came from."""

    chunk_id: str
    content: str
    metadata: Dict[str, Any]
    base: str


def is_length_error(exc: Exception) -> bool:
    """Whether the embedding model refused an input as too long (Ollama, OpenAI and similar, in plain text)."""
    message = str(exc).lower()
    if any(phrase in message for phrase in _RATE_LIMIT_PHRASES):
        return False
    return any(phrase in message for phrase in _LENGTH_ERROR_PHRASES)


def _piece_for_chunk(
    chunk: Dict[str, Any], index: int, total: int, rel_path: str, file_tags: List[str], tier: int, index_run: str
) -> Piece:
    """The id and metadata of one chunk."""
    chunk_id = doc_chunk_id(rel_path, chunk["section"], index)
    metadata: Dict[str, Any] = {
        "source": "autobot_documentation",
        **PLATFORM_DOCS_GRANT,  # #16664: stamped at write so reads need no special case
        "doc_type": chunk["doc_type"],
        "category": chunk["category"],
        "priority": _PRIORITIES.get(tier, "low"),
        "tier": str(tier),
        "file_path": rel_path,
        "section": chunk["section"],
        "subsection": chunk.get("subsection") or "",
        "title": chunk["title"],
        "tags": ",".join(str(t) for t in file_tags),
        "indexed_at": datetime.now(tz=timezone.utc).isoformat(),
        "index_run": index_run,
        "chunk_index": index,
        "total_chunks": total,
        # #4681: lineage fields; LineageService.stamp_upsert() fills them after synthesis.
        "lineage_parent_id": "",
        "lineage_version": 1,
        "lineage_source_run_id": "",
    }
    return Piece(chunk_id, chunk["content"], metadata, chunk_id)


def pieces_for(
    chunks: List[Dict[str, Any]], rel_path: str, file_tags: List[str], tier: int, index_run: str
) -> List[Piece]:
    """One piece per chunk of the document, marked with the run that writes it."""
    return [_piece_for_chunk(c, i, len(chunks), rel_path, file_tags, tier, index_run) for i, c in enumerate(chunks)]


def batches(items: list) -> List[list]:
    """*items* in groups of at most the batch size."""
    return [items[start : start + BATCH_SIZE] for start in range(0, len(items), BATCH_SIZE)]


def _halving(items: list, attempt: Callable[[list], list], refused: Callable[[Any, Exception], list]) -> list:
    """``attempt(items)``; a refused list is halved until the item that causes it is alone.

    What *refused* raises for that item ends the whole call."""
    try:
        return attempt(items)
    except Exception as e:  # a lost claim is a CancelledError and passes
        if len(items) == 1:
            return refused(items[0], e)
    middle = len(items) // 2
    return _halving(items[:middle], attempt, refused) + _halving(items[middle:], attempt, refused)


def _embed_together(model: Any, pieces: List[Piece]) -> List[Tuple[Piece, list]]:
    """One model call for *pieces*."""
    vectors = model.get_text_embedding_batch([piece.content for piece in pieces])
    return list(zip(pieces, vectors, strict=True))


def _split(piece: Piece, depth: int) -> List[Piece]:
    """The two halves of a piece; an empty half is left out."""
    middle = len(piece.content) // 2
    metadata = {**piece.metadata, "chunk_id_parent": piece.chunk_id, "split_depth": depth}
    halves = (("L", piece.content[:middle].strip()), ("R", piece.content[middle:].strip()))
    return [Piece(f"{piece.chunk_id}_{side}{depth}", text, metadata, piece.base) for side, text in halves if text]


def _split_or_drop(model: Any, rel_path: str, depth: int, piece: Piece, error: Exception) -> List[Tuple[Piece, list]]:
    """A piece the model refuses alone: split while too long (#4702), then dropped with a warning (#4665).

    Any other error is raised."""
    if not is_length_error(error):
        raise error
    if depth >= MAX_SPLIT_DEPTH:
        logger.warning("Dropping chunk %s (depth=%d, chars=%d): %s", piece.chunk_id, depth, len(piece.content), error)
        return []
    logger.warning(
        "Oversized chunk — splitting at depth %d (doc=%s, chunk_id=%s, chars=%d)",
        depth,
        rel_path,
        piece.chunk_id,
        len(piece.content),
    )
    return embed_rows(model, _split(piece, depth), rel_path, depth + 1)


def embed_rows(model: Any, pieces: List[Piece], rel_path: str, depth: int = 0) -> List[Tuple[Piece, list]]:
    """(piece, vector) for every piece short enough for the model, split where it had to be."""
    pieces = [piece for piece in pieces if piece.content]
    if not pieces:
        return []
    return _halving(pieces, partial(_embed_together, model), partial(_split_or_drop, model, rel_path, depth))


def _upsert_rows(collection: Any, progress: Any, rows: List[Tuple[Piece, list]]) -> List[str]:
    """One store call; returns the ids of the rows it stored."""
    ids = [piece.chunk_id for piece, _ in rows]
    # this runs in a thread, which the cancel of a lost claim or lease does not end (#24247, #24613)
    with writing_under_claim(), writing_under_lease():
        collection.upsert(
            ids=ids,
            embeddings=[vector for _, vector in rows],
            documents=[piece.content for piece, _ in rows],
            # #18142: the Chroma id is also the stored chunk_id
            metadatas=[stamp_chunk_id(piece.metadata, piece.chunk_id) for piece, _ in rows],
        )
    for _ in rows:
        progress.tick()
    return ids


def _not_stored(row: Tuple[Piece, list], error: Exception) -> List[str]:
    logger.warning("The store refused chunk %s", row[0].chunk_id)
    raise error


def store_batch(indexer: Any, rel_path: str, pieces: List[Piece]) -> Set[str]:
    """Embed and store one batch; returns the ids of the stored rows. Blocking.

    Raises what the model or the store says of a single piece, except that it is too long."""
    rows = embed_rows(indexer._embed_model, pieces, rel_path)
    upsert = partial(_upsert_rows, indexer._collection, indexer._embed_progress)
    stored: Set[str] = set()
    for group in batches(rows):  # split pieces can make a batch longer than it came in
        stored.update(_halving(group, upsert, _not_stored))
    return stored
