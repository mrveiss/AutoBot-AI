# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failed search leg keeps what the other legs found; it is an error only when nothing else was found (#22373).

The one place that decides between "degraded" and "failed": every retrieval path that has another source
(keyword results, documents, temporary knowledge, the web, the model) goes through here.
"""

import copy
from typing import Any, Awaitable, Iterable

from autobot_shared.embedding_model import SearchFailedError
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: The key that marks a result, or a result's metadata, as coming from a search that partly failed.
DEGRADED_KEY = "degraded"

#: Put before knowledge context that a partly failed search produced.
PARTIAL_SEARCH_NOTE = (
    "Part of the knowledge base search failed: the sources below may be incomplete. "
    "Say so in the answer, and do not say that nothing else matched."
)

#: What a user reads when the search failed and there is nothing to show for it.
SEARCH_FAILED_MESSAGE = "The knowledge base search failed, which is not the same as finding nothing."


def mark_degraded(items: Iterable[Any]) -> None:
    """Flag every dict result, or result object with ``metadata``, as degraded."""
    for item in items:
        if isinstance(item, dict):
            item[DEGRADED_KEY] = True
        else:
            item.metadata = {**item.metadata, DEGRADED_KEY: True}  # a copy: metadata may be a cached fact's


def was_degraded(items: Iterable[Any]) -> bool:
    """Whether any of *items* carries the degraded flag."""
    return any(_carries_mark(item) for item in items)


def _carries_mark(item: Any) -> bool:
    meta = item if isinstance(item, dict) else getattr(item, "metadata", None)
    return isinstance(meta, dict) and meta.get(DEGRADED_KEY) is True


def with_partial_note(context: str, degraded: bool) -> str:
    """*context* led by the partial-search note when *degraded*; an empty context stays empty."""
    if not degraded or not context or context.startswith(PARTIAL_SEARCH_NOTE):
        return context
    return f"{PARTIAL_SEARCH_NOTE}\n\n{context}"


def settle_search(found: list, failed: BaseException | bool | None) -> list:
    """*found*, marked degraded when a leg *failed*; raises ``SearchFailedError`` when there is nothing else."""
    if not failed:
        return found
    if not found:
        raise failed if isinstance(failed, SearchFailedError) else SearchFailedError("knowledge search failed")
    found = [copy.copy(item) for item in found]  # an earlier or cached answer must not be flagged in place
    mark_degraded(found)
    return found


class PartialSearch:
    """Collects the failed legs of one search."""

    def __init__(self) -> None:
        self.failure: SearchFailedError | None = None

    @property
    def degraded(self) -> bool:
        return self.failure is not None

    async def leg(self, search: Awaitable[Any], default: Any = None) -> Any:
        """*search*'s answer, or *default* (``[]``) with the failure remembered when it could not run."""
        try:
            return await search
        except SearchFailedError as exc:
            self.record(exc)
            return [] if default is None else default

    def record(self, exc: Exception) -> None:
        """Remember that a leg failed with *exc*, whatever its type."""
        logger.warning("A search leg failed, carrying on with the others: %s", type(exc).__name__)
        self.failure = exc if isinstance(exc, SearchFailedError) else SearchFailedError("knowledge search failed")

    def settle(self, found: list) -> list:
        """:func:`settle_search` with the failure the legs collected."""
        return settle_search(found, self.failure)
