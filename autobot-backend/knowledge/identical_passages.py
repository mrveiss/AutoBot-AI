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

import json
from typing import Any, Dict, Iterable, List, Tuple

from autobot_shared.partial_search import settle_search, was_degraded
from knowledge.serving import readable_answer

#: A post-filter or this step can only remove results, so a search asks its source for this multiple of
#: what is shown.
VISIBILITY_OVERFETCH = 2

#: The most rows one search asks its source for, as ``knowledge.search`` clamps its own fetch.
SEARCH_FETCH_CEILING = 500

#: Metadata key of the kept hit: ``[{"id", "title"}]`` of the other documents that hold the same text.
#: Only this module sets it: a write drops it (``guard_caller_metadata``) and a stored value is stripped here.
ALSO_IN = "also_in"

#: Metadata keys that name the document a hit comes from, the most specific first.
_DOCUMENT_KEYS = ("document_id", "fact_id", "file_path")


def fetch_size(shown: int) -> int:
    """How many rows to ask for so that *shown* are left, never more than the ceiling."""
    return min(shown * VISIBILITY_OVERFETCH, SEARCH_FETCH_CEILING)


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
    """The text of *hit* line by line; only line endings, trailing blanks and blank lines at the ends are ignored."""
    text = str(hit.get("content") or hit.get("text") or "")
    return "\n".join(line.rstrip() for line in text.splitlines()).strip("\n")


def _unnamed(hit: Dict[str, Any]) -> Dict[str, Any]:
    """*hit* without a stored ``also_in``: it was not worked out for this reader.

    A stored fact hash, as a graph relation returns it, holds its metadata as a JSON string.
    """
    stored = hit.get("metadata")
    try:
        found = json.loads(stored) if isinstance(stored, str) else stored
    except ValueError:
        return hit
    if not isinstance(found, dict) or ALSO_IN not in found:
        return hit
    kept = {key: value for key, value in found.items() if key != ALSO_IN}
    return {**hit, "metadata": json.dumps(kept, ensure_ascii=False) if isinstance(stored, str) else kept}


def _naming(hit: Dict[str, Any], copies: List[Dict[str, Any]]) -> Dict[str, Any]:
    """*hit* naming the documents of its *copies*; unchanged when they are all its own document."""
    named: Dict[str, str] = {}
    for other in copies:
        metadata, document = _metadata(other), _document_id(other)
        if document and document != _document_id(hit):
            title = metadata.get("title") or metadata.get("filename") or metadata.get("file_path") or document
            named[document] = str(title)
    if not named or not isinstance(hit.get("metadata") or {}, dict):  # a related fact may carry stored JSON
        return hit
    also_in = [{"id": document, "title": title} for document, title in named.items()]
    return {**hit, "metadata": {**_metadata(hit), ALSO_IN: also_in}}


def _best_scored(shown: Dict[str, Any], group: List[Dict[str, Any]]) -> Dict[str, Any]:
    """*shown* with the best score of its *group*, so a later ``min_score`` does not lose a text a copy passes."""
    scores = [hit["score"] for hit in group if isinstance(hit.get("score"), (int, float))]
    if not scores or max(scores) <= (shown.get("score") or 0):
        return shown
    return {**shown, "score": max(scores)}


def _folded(hits: List[Dict[str, Any]], name_copies: bool) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """``(given hit, hit to show)`` for the first hit of each text; hits without text are never merged."""
    places: Dict[object, List[Dict[str, Any]]] = {}
    for hit in hits:
        places.setdefault(_text_key(hit) or id(hit), []).append(hit)
    pairs = []
    for group in places.values():
        first, copies = group[0], group[1:]
        shown = _best_scored(_unnamed(first), group)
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


async def one_place_in_answer(answer: Dict[str, Any], offset: int, limit: int) -> Dict[str, Any]:
    """The page from *offset* of a readable search *answer*, one place for each text across its groups too.

    *answer* comes from ``readable_answer``, so every hit here is the reader's. In a grouped answer each group is
    paged and the ungrouped hits are not, as ``knowledge.search_components.response_builder`` does.
    """
    groups = answer.get("clusters") or []
    plain = answer.get("results") or []
    hits = [*plain, *(hit for group in groups for hit in group["results"])]
    shown = {id(given): hit for given, hit in _folded(hits, name_copies=True)}

    def page(found: list, part: slice) -> list:
        return _still_marked(hits, [shown[id(hit)] for hit in found if id(hit) in shown][part])

    wanted = slice(offset, offset + limit)
    out = {**answer, "results": page(plain, slice(None) if "clusters" in answer else wanted)}
    if "clusters" in answer:
        out["clusters"] = [{**group, "results": page(group["results"], wanted)} for group in groups]

    async def every(found: list) -> list:
        return found

    return await readable_answer(out, every)  # counts, averages and empty groups follow what is left


def one_place_across(found: Dict[str, list], limits: Dict[str, int]) -> Dict[str, list]:
    """One place for each text over several collections of one answer, each cut to its own limit.

    A text shown in an earlier collection of *limits* takes no place in a later one.
    """
    taken: set = set()
    joined: list = []
    for key, limit in limits.items():
        texts = [_text_key(hit) or id(hit) for hit in found[key]]
        taken.update(list(dict.fromkeys(text for text in texts if text not in taken))[:limit])
        joined.extend(hit for hit, text in zip(found[key], texts) if text in taken)
    shown = {id(given): hit for given, hit in _folded(joined, name_copies=True)}
    return {key: _still_marked(found[key], [shown[id(h)] for h in found[key] if id(h) in shown]) for key in limits}


def same_fact(first: Dict[str, Any] | None, second: Dict[str, Any] | None) -> bool:
    """Whether two hits' metadata name one stored fact; without an id nobody can tell, so they do not."""
    found = (first or {}).get("fact_id")
    return bool(found) and found == (second or {}).get("fact_id")


def one_per_stored_hit(hits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """*hits* with one entry for each passage of each fact, the best scored; safe before the read filter.

    Before that filter only hits of one fact id are merged: equal texts of two facts may have different readers.
    """
    best: Dict[object, Dict[str, Any]] = {}
    for hit in hits:
        found = hit_fact_id(hit)
        key = (found, _text_key(hit)) if found else id(hit)
        if key not in best or (hit.get("score") or 0) > (best[key].get("score") or 0):
            best[key] = hit
    return list(best.values())


def hybrid_merge_key(result: Any) -> Tuple[str, str]:
    """``(fact, whole text)`` of a ranked hit: the two search legs merge one passage of one fact, nothing else.

    A hit without a fact id is the same hit only when its metadata, which decides who reads it, is the same too.
    """
    metadata = result.metadata or {}
    found = metadata.get("fact_id") or repr(sorted(metadata.items()))
    return str(found), _text_key({"content": result.content})


def copies_fact_ids(fact_ids: Iterable[str | None], hits: List[Dict[str, Any]]) -> List[str]:
    """*fact_ids* and every one of *hits* holding the same text as one of them (relations of folded copies)."""
    wanted = [found for found in fact_ids if found]
    texts = {_text_key(hit) for hit in hits if hit_fact_id(hit) in wanted} - {""}
    same = [hit_fact_id(hit) for hit in hits if _text_key(hit) in texts]
    return list(dict.fromkeys([*wanted, *(found for found in same if found)]))
