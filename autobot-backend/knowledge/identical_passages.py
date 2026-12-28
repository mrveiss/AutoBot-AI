# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One place for one text in a search answer (#24060).

Since #24057 every document keeps its own copy of a passage, so a search can hit the same words several times.
Run this after the read filter and before the cut: every copy it then sees is one the person may read. Search
answers only; a list of entries shows every copy.

The other documents are named only when a caller asks (``name_copies``), and only an answer that goes to the
reader who asked may ask. Chat sources and tool results are kept in a conversation that others can open, so
they never do.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Tuple

from autobot_shared.partial_search import settle_search, was_degraded
from knowledge.serving import recounted

#: A post-filter or this step can only remove results, so a search asks its source for this multiple of
#: what is shown.
VISIBILITY_OVERFETCH = 2

#: Metadata key of the kept hit: ``[{"id", "title"}]`` of the other documents that hold the same text.
#: Only this module sets it: a write drops it (``guard_caller_metadata``) and a stored value is stripped here.
ALSO_IN = "also_in"

#: Metadata keys that name the document a hit comes from, the most specific first.
_DOCUMENT_KEYS = ("document_id", "fact_id", "file_path")


def _metadata(hit: Dict[str, Any]) -> Dict[str, Any]:
    found = hit.get("metadata")
    return found if isinstance(found, dict) else {}


def _document_id(hit: Dict[str, Any]) -> str:
    metadata = _metadata(hit)
    values = [metadata.get(key) for key in _DOCUMENT_KEYS] + [hit.get("id"), hit.get("node_id")]
    return str(next((value for value in values if value), ""))


def hit_fact_id(hit: Dict[str, Any]) -> str | None:
    """The id of the stored fact behind *hit*, wherever its search put it."""
    return hit.get("id") or hit.get("fact_id") or _metadata(hit).get("fact_id")


def _text_key(hit: Dict[str, Any]) -> str:
    """The words of *hit* with each line's indentation, which carries meaning in YAML and code."""
    text = str(hit.get("content") or hit.get("text") or "")
    lines = (
        line[: len(line) - len(line.lstrip())] + " ".join(line.split()) if line.strip() else ""
        for line in text.rstrip().lstrip("\r\n").splitlines()
    )
    return "\n".join(lines)


def _unnamed(hit: Dict[str, Any]) -> Dict[str, Any]:
    """*hit* without a stored ``also_in``: it was not worked out for this reader."""
    if ALSO_IN not in _metadata(hit):
        return hit
    return {**hit, "metadata": {key: value for key, value in _metadata(hit).items() if key != ALSO_IN}}


def _naming(hit: Dict[str, Any], copies: List[Dict[str, Any]]) -> Dict[str, Any]:
    """*hit* naming the documents of its *copies*; unchanged when they are all its own document."""
    named: Dict[str, str] = {}
    for other in copies:
        metadata, document = _metadata(other), _document_id(other)
        if document and document != _document_id(hit):
            title = metadata.get("title") or metadata.get("filename") or metadata.get("file_path") or document
            named[document] = str(title)
    if not named:
        return hit
    also_in = [{"id": document, "title": title} for document, title in named.items()]
    return {**hit, "metadata": {**_metadata(hit), ALSO_IN: also_in}}


def _folded(hits: List[Dict[str, Any]], name_copies: bool) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """``(given hit, hit to show)`` for the first, so best, hit of each text; hits without text are never merged."""
    places: Dict[object, List[Dict[str, Any]]] = {}
    for hit in hits:
        places.setdefault(_text_key(hit) or id(hit), []).append(hit)
    pairs = []
    for first, *copies in places.values():
        shown = _unnamed(first)
        pairs.append((first, _naming(shown, copies) if name_copies else shown))
    return pairs


def _still_marked(given: list, kept: list) -> list:
    """*kept*, carrying a degraded mark (#22373) that only a dropped hit of *given* had."""
    return settle_search(kept, bool(kept) and was_degraded(given) and not was_degraded(kept))


def one_place_per_text(
    hits: List[Dict[str, Any]], limit: int | None = None, *, name_copies: bool = False
) -> List[Dict[str, Any]]:
    """*hits* with one place for each text, in their order and cut to *limit*. No given hit is changed."""
    kept = [shown for _, shown in _folded(hits, name_copies)]
    return _still_marked(hits, kept if limit is None else kept[:limit])


def one_place_in_answer(answer: Dict[str, Any], offset: int, limit: int) -> Dict[str, Any]:
    """The page from *offset* of a readable search *answer*, one place for each text across its groups too.

    *answer* comes from ``readable_answer``, so every hit here is the reader's; counts follow what is left.
    """
    groups = answer.get("clusters") or []
    hits = [*(answer.get("results") or []), *(hit for group in groups for hit in group["results"])]
    shown = {id(given): hit for given, hit in _folded(hits, name_copies=True)}

    def page(found: list) -> list:
        return _still_marked(hits, [shown[id(hit)] for hit in found if id(hit) in shown][offset : offset + limit])

    out = {**answer, "results": page(answer.get("results") or [])}
    if "clusters" in answer:
        out["clusters"] = [{**group, "results": page(group["results"])} for group in groups]
    return recounted(out)


def copies_fact_ids(fact_ids: Iterable[str | None], hits: List[Dict[str, Any]]) -> List[str]:
    """*fact_ids* and every one of *hits* holding the same text as one of them (relations of folded copies)."""
    wanted = [found for found in fact_ids if found]
    texts = {_text_key(hit) for hit in hits if hit_fact_id(hit) in wanted} - {""}
    same = [hit_fact_id(hit) for hit in hits if _text_key(hit) in texts]
    return list(dict.fromkeys([*wanted, *(found for found in same if found)]))
