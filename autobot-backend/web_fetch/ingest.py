# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
web_fetch.ingest — Optional KB ingest wrapper for scraped web content.

Issue #7401: Scrape-consolidation layer.

When a caller passes ``ingest=True`` to ``POST /knowledge/scrape``, this
module indexes the fetched markdown into ChromaDB via DocIndexerService.
The wrapper is deliberately thin: it delegates all chunking, embedding, and
collision-detection to DocIndexerService._index_file_chunks so we never
duplicate that logic.

Issue #23753: only text the content firewall passed, or its cleaned form, is
stored, and never with the firewall's data frame.
"""

from __future__ import annotations

from autobot_shared.log_url import url_without_query
from autobot_shared.logging_manager import get_logger
from knowledge.source_file import WEB_ENTRY_PREFIX

logger = get_logger(__name__)

#: One sanitizer pass can leave a new match behind. A text still changing after this many passes is refused.
_MAX_SETTLE_PASSES = 5
_LOG_URL_MAX_CHARS = 200


async def ingest_markdown(
    url: str,
    markdown: str,
    title: str = "",
) -> bool:
    """Index ``markdown`` text into ChromaDB under the given ``url`` key.

    Args:
        url:      Source URL — used as the ``rel_path`` identifier in the chunk
                  metadata so search results can link back to the origin.
        markdown: Markdown content to chunk and embed.
        title:    Optional page title for metadata enrichment.

    Returns:
        True when at least one chunk was stored and neither the model nor the store
        refused a piece for another reason than its length; False otherwise
        (also when the content firewall refused the text).

    The function is intentionally fire-and-continue: any ChromaDB errors are
    logged at WARNING level and ``False`` is returned — the scrape response
    still succeeds so the caller gets the markdown even when ingest fails.
    """
    if not markdown or not markdown.strip():
        logger.warning("ingest_markdown: empty content for %s, skipping", _url_for_log(url))
        return False

    try:
        content = await _storable_text(_prepend_title(markdown, title), url)
        if content is None:
            logger.warning("ingest_markdown: the content check refused %s, nothing stored", _url_for_log(url))
            return False

        from services.knowledge.doc_indexer import get_doc_indexer_service

        indexer = get_doc_indexer_service()
        if not indexer._initialized:
            await indexer.initialize()

        # Build a synthetic rel_path that identifies the scraped URL as a source.
        # The path is URL-derived so it sorts sensibly in search metadata.
        rel_path = _url_to_rel_path(url)

        indexed, total = await indexer._index_file_chunks(
            file_str=url,
            content=content,
            rel_path=rel_path,
            tier=3,
        )
        logger.info(
            "ingest_markdown: indexed %d/%d chunks for %s",
            indexed,
            total,
            _url_for_log(url),
        )
        return indexed > 0

    except Exception as exc:
        logger.warning("ingest_markdown failed for %s: %s", _url_for_log(url), exc)
        return False


def _url_for_log(url: str) -> str:
    """*url* without query, fragment or userinfo, cut to a bounded length."""
    return url_without_query(url)[:_LOG_URL_MAX_CHARS]


def _settled(content: str) -> str | None:
    """*content* rewritten as DocIndexerService rewrites it until nothing changes, or None to refuse it.

    The indexer drops frontmatter and sanitises once more before chunking; on settled text that changes nothing.
    """
    from knowledge.query_sanitizer import sanitize_document
    from security.withheld_notices import note_withheld
    from services.knowledge.doc_markdown_chunks import _parse_frontmatter

    for _ in range(_MAX_SETTLE_PASSES):
        result = sanitize_document(_parse_frontmatter(content)[0], source="web_ingest")
        if result.rejected:
            break
        if result.sanitized_text == content:
            return content
        content = result.sanitized_text
    note_withheld("web")
    return None


def _checked_again(firewall, applied: str) -> str | None:
    """Cleaned text as it will be chunked, or None when it carries the data frame or is flagged once settled."""
    from security.content_firewall import TextMode, holds_frame
    from security.withheld_notices import note_withheld

    if not holds_frame(applied):
        settled = _settled(applied)
        if settled is None or not firewall.is_flagged(settled, TextMode.READ):
            return settled
    note_withheld("web")
    return None


async def _storable_text(content: str, url: str) -> str | None:
    """The form of *content* that may be stored, or None to refuse it (#23753).

    Inspected whole, as it will be chunked. The verdict is applied to a list: for a string it would answer the
    text inside the data frame, which is never stored. Every refusal is told through ``note_withheld``.
    """
    from security.content_firewall import ContentSource, FirewallAction, TextMode, apply_verdict, get_content_firewall
    from security.withheld_notices import UNCHECKED, note_withheld

    text = _settled(content)
    if text is None:
        return None
    firewall = get_content_firewall()
    verdict = await firewall.inspect(
        text, source=ContentSource.WEB, context_label=_url_for_log(url), mode=TextMode.READ, structured=True
    )
    if verdict.blocked or verdict.escalated:
        return None  # inspect has already told the person
    try:
        [applied] = apply_verdict(verdict, [text])
        if verdict.unclean:
            return None  # apply_verdict has already told the person
        return applied if verdict.action == FirewallAction.PASS else _checked_again(firewall, applied)
    except Exception:
        note_withheld("web", UNCHECKED)
        raise


async def storable_page_text(markdown: str, url: str, title: str = "") -> str | None:
    """The stored form of a fetched page, or None when it is empty or the content firewall refuses it."""
    if not markdown or not markdown.strip():
        return None
    return await _storable_text(_prepend_title(markdown, title), url)


def _url_to_rel_path(url: str) -> str:
    """Convert a URL into a stable relative-path identifier for chunk metadata.

    Example: ``https://docs.example.com/guide`` → ``web/docs.example.com/guide``
    """
    from urllib.parse import urlparse

    parsed = urlparse(url)
    host = parsed.netloc or "unknown"
    path = (parsed.path or "").strip("/") or "index"
    return f"{WEB_ENTRY_PREFIX}{host}/{path}"


def _prepend_title(markdown: str, title: str) -> str:
    """Prepend an H1 title to markdown when one is provided and not already present."""
    if not title:
        return markdown
    if markdown.startswith("# "):
        return markdown
    return f"# {title}\n\n{markdown}"
