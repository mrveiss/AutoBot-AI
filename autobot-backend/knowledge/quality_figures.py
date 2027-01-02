# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The two totals of the Knowledge health strip: a quality score and a warnings count (#22027).

The score is the five-part data-quality score of ``knowledge/stats.py``, over the facts ``get_all_facts`` would
return, so the strip, ``GET /quality`` and the health dashboard share one definition. A warning is a fact that needs
attention, counted once however many reasons it has: not servable (``knowledge/serving.py``), vectorization failed,
older than the freshness rule allows, its source gone, or an extra copy of another fact. Research-quarantined facts
are counted apart. Only numbers leave this module.

One computation scans every fact, keeps of each only what the figures need, then scores in a worker thread. It is
therefore kept for ``QUALITY_FIGURES_TTL_SECONDS`` per worker process, and callers that arrive together share one
computation. A failure is kept too, for ``QUALITY_FIGURES_RETRY_SECONDS``, so a store that is down is not scanned on
every request.
"""

from __future__ import annotations

import asyncio
import functools
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Set

from autobot_shared.content_digest import content_digest
from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.single_flight import SingleFlight
from knowledge.fact_stream import stream_facts
from knowledge.quarantine import is_quarantined
from knowledge.serving import (
    SUPERSEDED_FIELD,
    VALIDITY_END_FIELDS,
    VALIDITY_START_FIELD,
    is_servable,
    is_superseded,
)
from knowledge.source_liveness import missing_source_ids

logger = get_logger(__name__)

QUALITY_FIGURES_TTL_SECONDS: int = env_int("AUTOBOT_KB_QUALITY_TTL_SECONDS", 300)
QUALITY_FIGURES_RETRY_SECONDS: int = env_int("AUTOBOT_KB_QUALITY_RETRY_SECONDS", 30)
_CACHE_ATTR = "_quality_figures_cache"
_FLIGHT_ATTR = "_quality_figures_flight"
#: What every reader of the knowledge base gets; the quarantined count is for administrators.
_READER_FIELDS = ("quality_status", "quality_score", "warnings_count")
_UNAVAILABLE = {"quality_status": "unavailable", "quality_score": None, "warnings_count": None}


#: The metadata the score, the serving rule and the quarantine rule read; nothing else of a fact is kept.
_FIGURE_METADATA = (
    *("category", "tags", "title", "created_at", "collection", "verification_status", "is_active"),
    *(SUPERSEDED_FIELD, VALIDITY_START_FIELD, *VALIDITY_END_FIELDS),
)


class _TextMark:
    """A fact's text as the figures need it: its length, and whether another fact holds the same."""

    __slots__ = ("_mark", "_length")

    def __init__(self, text: str) -> None:
        self._mark = bytes.fromhex(content_digest(text.encode("utf-8", "surrogatepass")))
        self._length = len(text)

    def __len__(self) -> int:
        return self._length

    def __hash__(self) -> int:
        return hash(self._mark)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _TextMark) and other._mark == self._mark


def _trimmed(fact: Dict[str, Any]) -> Dict[str, Any]:
    metadata = fact.get("metadata")
    if isinstance(metadata, dict) and metadata:
        # The score asks whether there is any metadata, so a fact with none of these keys stays non-empty.
        metadata = {key: metadata[key] for key in _FIGURE_METADATA if key in metadata} or {"kept": False}
    return {**fact, "content": _TextMark(fact.get("content") or ""), "metadata": metadata}


async def _read_facts(kb: Any) -> List[Dict[str, Any]]:
    """Every fact, superseded and quarantined ones included, each with its vectorization stamp."""

    def process(key: Any, data: Dict, collection: str | None) -> Dict[str, Any] | None:
        fact = kb._process_fact_data(key, data, collection)
        if fact:
            stamp = data.get(b"vectorization_status") or data.get("vectorization_status")
            fact["vectorization_status"] = decode_redis_value(stamp) if stamp else None
            fact = _trimmed(fact)
        return fact

    kb.ensure_initialized()
    # No audit entry (#19163): that is owed by a read that hands quarantined facts out, and only counts leave here.
    return [fact async for fact in stream_facts(kb.redis(), process, None, include_quarantined=True)]


def _extra_copies(facts: List[Dict[str, Any]]) -> Set[str]:
    """Ids of the facts whose text an earlier fact already holds; the earliest is not one of them."""
    seen: Set[str] = set()
    extra: Set[str] = set()
    for fact in sorted(facts, key=lambda f: (str(f.get("timestamp") or ""), f["fact_id"])):
        if fact["content"] in seen:
            extra.add(fact["fact_id"])
        seen.add(fact["content"])
    return extra


def _is_stale(kb: Any, fact: Dict[str, Any], now: datetime) -> bool:
    """Older than the freshness rule of the quality score allows. A fact without a timestamp is not."""
    written = kb._parse_fact_timestamp(fact)
    return written is not None and kb._get_age_bucket((now - written).days) == "older"


def _warned(kb: Any, facts: List[Dict[str, Any]], missing: Set[str]) -> Set[str]:
    """Ids of the facts that need attention, each once."""
    now = datetime.now(tz=timezone.utc)
    flagged = _extra_copies(facts)
    for fact in facts:
        if (
            fact["fact_id"] in missing
            or fact.get("vectorization_status") == "failed"
            or not is_servable(fact)
            or _is_stale(kb, fact, now)
        ):
            flagged.add(fact["fact_id"])
    return flagged


async def _figures_of(kb: Any, facts: List[Dict[str, Any]], missing: Set[str]) -> Dict[str, Any]:
    """The figures of *facts*. Runs on a loop of its own in a worker thread: it only computes."""
    own = [fact for fact in facts if not is_quarantined(fact)]
    scored = [fact for fact in own if not is_superseded(fact)]
    score = None  # nothing to score is "not assessed", never a perfect score
    if scored:
        score = kb._calc_overall_quality_score(await kb._calc_all_quality_dimensions(scored))
    return {
        "quality_status": "ok",
        "quality_score": score,
        "warnings_count": len(_warned(kb, own, missing)),
        "quarantined_count": len(facts) - len(own),
    }


def _keep(kb: Any, figures: Dict[str, Any], seconds: int) -> None:
    setattr(kb, _CACHE_ATTR, (time.monotonic() + seconds, figures))


async def _compute(kb: Any) -> Dict[str, Any]:
    missing = await missing_source_ids()  # first: without the database the scan would be for nothing
    facts = await _read_facts(kb)
    figures = await asyncio.to_thread(asyncio.run, _figures_of(kb, facts, missing))
    _keep(kb, figures, QUALITY_FIGURES_TTL_SECONDS)
    return figures


async def quality_figures(kb: Any) -> Dict[str, Any]:
    """The figures of *kb*; ``unavailable`` and no numbers when they could not be read."""
    if kb is None:
        return dict(_UNAVAILABLE)
    cached = getattr(kb, _CACHE_ATTR, None)
    if cached and time.monotonic() < cached[0]:
        return dict(cached[1])
    flight = getattr(kb, _FLIGHT_ATTR, None)
    if flight is None:
        flight = SingleFlight()
        setattr(kb, _FLIGHT_ATTR, flight)
    try:
        return dict(await flight.run(None, functools.partial(_compute, kb)))
    except Exception as exc:
        logger.warning("Knowledge quality figures are unavailable: %s", type(exc).__name__)
        _keep(kb, _UNAVAILABLE, QUALITY_FIGURES_RETRY_SECONDS)
        return dict(_UNAVAILABLE)


def reader_totals(figures: Dict[str, Any]) -> Dict[str, Any]:
    """The part of *figures* for a reader who is not an administrator."""
    return {name: figures[name] for name in _READER_FIELDS}
