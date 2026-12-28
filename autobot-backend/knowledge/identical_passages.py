# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One place for one text in a search answer (#24060).

Since #24057 every document keeps its own copy of a passage, so a search can hit the same words several times.
Run this after the read filter and before the cut: every copy it then sees is one the person may read, so the
names it adds are theirs to see. Search answers only; a list of entries shows every copy.
"""

from __future__ import annotations

from typing import Any, Dict, List

from autobot_shared.partial_search import settle_search, was_degraded
from services.content_fingerprint import compute_fingerprint

#: A post-filter or this step can only remove results, so a search asks its source for this multiple of
#: what is shown.
VISIBILITY_OVERFETCH = 2

#: Metadata key of the kept hit: ``[{"id", "title"}]`` of the other documents that hold the same text.
ALSO_IN = "also_in"

#: Metadata keys that name the document a hit comes from, the most specific first.
_DOCUMENT_KEYS = ("document_id", "file_path", "fact_id")


def _metadata(hit: Dict[str, Any]) -> Dict[str, Any]:
    found = hit.get("metadata")
    return found if isinstance(found, dict) else {}


def _document_id(hit: Dict[str, Any]) -> str:
    metadata = _metadata(hit)
    values = [metadata.get(key) for key in _DOCUMENT_KEYS] + [hit.get("id"), hit.get("node_id")]
    return str(next((value for value in values if value), ""))


def _named_in(hit: Dict[str, Any]) -> Dict[str, str]:
    """``{document id: title}`` already recorded on *hit* by an earlier pass."""
    entries = _metadata(hit).get(ALSO_IN) or []
    return {str(e["id"]): str(e.get("title") or e["id"]) for e in entries if isinstance(e, dict) and e.get("id")}


def _documents_of(hit: Dict[str, Any]) -> Dict[str, str]:
    """``{document id: title}`` of every document *hit* stands for."""
    metadata, document = _metadata(hit), _document_id(hit)
    own = {}
    if document:
        own[document] = str(metadata.get("title") or metadata.get("filename") or metadata.get("file_path") or document)
    return {**own, **_named_in(hit)}


def _naming(hit: Dict[str, Any], others: Dict[str, str]) -> Dict[str, Any]:
    """A copy of *hit* naming the *others*; *hit* itself when they are all its own document."""
    named = {**_named_in(hit), **others}
    named.pop(_document_id(hit), None)
    if not named:
        return hit
    also_in = [{"id": document, "title": title} for document, title in named.items()]
    return {**hit, "metadata": {**_metadata(hit), ALSO_IN: also_in}}


def one_place_per_text(hits: List[Dict[str, Any]], limit: int | None = None) -> List[Dict[str, Any]]:
    """*hits* with one place for each text, in their order and cut to *limit*; hits without text are never merged.

    The first, so best, hit of a text is kept and names the other documents. No given hit is changed.
    A degraded mark (#22373) survives even when only a folded copy carried it.
    """
    kept: List[Dict[str, Any]] = []
    places: Dict[str, int] = {}
    others: Dict[int, Dict[str, str]] = {}
    for hit in hits:
        text = str(hit.get("content") or hit.get("text") or "")
        key = compute_fingerprint(text) if text.strip() else ""
        if key and key in places:
            others.setdefault(places[key], {}).update(_documents_of(hit))
            continue
        if key:
            places[key] = len(kept)
        kept.append(hit)
    for place, documents in others.items():
        kept[place] = _naming(kept[place], documents)
    kept = kept if limit is None else kept[:limit]
    return settle_search(kept, was_degraded(hits) and not was_degraded(kept))


def also_in_note(hit: Dict[str, Any]) -> str:
    """`` (also in: A, B)`` for a text answer about *hit*; empty when no other document holds its text."""
    titles = ", ".join(_named_in(hit).values())
    return f" (also in: {titles})" if titles else ""
