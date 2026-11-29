# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Essential Story Generator — always-loaded compact memory summary (#3787).

Produces a short, high-quality fact summary (~300–800 tokens depending on
model tier) that is prepended to every LLM system prompt so every model
has persistent top-memories without requiring a RAG retrieval round-trip.
"""

import asyncio
import contextlib
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

import yaml

from autobot_shared.env_utils import env_flag, env_float, env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.token_count import estimate_fast
from constants.threshold_constants import CategoryDefaults
from constants.ttl_constants import TTL_5_MINUTES
from knowledge.acl_epoch import principal_scope_key
from knowledge.acl_epoch import trusted_acl_epoch as _trusted_epoch
from knowledge.fact_stream import get_facts_page
from knowledge.search_filters import (
    KbPrincipal,
    filter_for_principal,
    filter_search_results_by_permission,
    require_kb_principal,
)

logger = get_logger(__name__)

_YAML_PATH = Path(__file__).parent.parent / "config" / "context_windows.yaml"

# Fallback budget when model is unknown or YAML is unavailable
_DEFAULT_BUDGET = 600

# #18073: the scan walks the whole store one SCAN page at a time. Pass 1 keeps only a slim
# (id, quality, access, last_accessed) tuple per eligible fact, so the ranking is exact (the usage
# boost needs the busiest fact over the WHOLE scan); pass 2 re-reads just the top ``_CANDIDATE_POOL_SIZE``
# bodies for the token-budget cut.
_SCAN_PAGE_SIZE: int = env_int_clamped("AUTOBOT_ESSENTIAL_STORY_SCAN_PAGE_SIZE", 200, min_v=1)
_CANDIDATE_POOL_SIZE: int = env_int_clamped("AUTOBOT_ESSENTIAL_STORY_CANDIDATE_POOL_SIZE", 200, min_v=1)

# The scan is off the hot path: the rendered story is cached per (model, principal scope, KB ACL epoch) for this long,
# so one principal triggers at most one store scan per TTL. The epoch (``knowledge/acl_epoch.py``, the same token
# the RAG tiers key on) is replaced by every revocation -- private, unshare, delete, quarantine -- so a story that
# shows a fact somebody may no longer read is orphaned at once, not at TTL expiry. The store-side index that
# removes the scan is #22593. A superadmin never uses the cache (#19860): every root read is audited, as before it.
_STORY_CACHE_TTL: int = env_int_clamped("AUTOBOT_ESSENTIAL_STORY_CACHE_TTL_SECONDS", TTL_5_MINUTES, min_v=1)
_STORY_CACHE_KEY = "autobot:essential_story:story:{model_name}:{scope}"

# Rebuilds in flight, by cache key: concurrent misses of one (model, principal, epoch) share ONE rebuild
# (the shielded in-flight task pattern of ``knowledge/fact_aggregate.fact_rows``).
_INFLIGHT: Dict[str, "asyncio.Future[str]"] = {}

# The missing-ownership_manager condition is logged once per process, not once per turn.
_missing_manager_logged = False

# A2 (#12553): usage-aware reinforcement. The always-loaded facts are ranked by
# an effective score that boosts a fact's static ``quality_score`` by how often
# it is actually recalled (``access_count``, from A1 #12552) and how recently
# (``last_accessed``). Tunable per deployment; **weight 0 (or the flag off)
# reproduces the pre-A2 quality_score ordering** (with a deterministic fact_id
# tiebreaker so equal-quality facts no longer flip on Redis SCAN order).


_REINFORCE_ENABLED: bool = env_flag("AUTOBOT_ESSENTIAL_STORY_REINFORCE", True)
_REINFORCE_WEIGHT: float = env_float("AUTOBOT_ESSENTIAL_STORY_REINFORCE_WEIGHT", 0.3, reject_nan=True)
_REINFORCE_RECENCY_HALFLIFE_SECONDS: float = env_float(
    "AUTOBOT_ESSENTIAL_STORY_RECENCY_HALFLIFE_SECONDS", float(30 * 24 * 3600), reject_nan=True
)


def _recency_factor(timestamp_iso: str | None, now: datetime) -> float:
    """Exponential-decay recency score in ``[0, 1]`` from an ISO timestamp.

    ``1.0`` for a just-now access, halving every half-life. Returns ``0.0`` when
    the timestamp is missing or unparseable so a never-accessed fact gets no
    recency boost. Mirrors ``verbatim_store._recency_factor`` (GH#11163).
    """
    if not timestamp_iso:
        return 0.0
    try:
        ts = datetime.fromisoformat(timestamp_iso)
    except (ValueError, TypeError):
        return 0.0
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    age = (now - ts).total_seconds()
    if age <= 0:
        return 1.0
    return 0.5 ** (age / _REINFORCE_RECENCY_HALFLIFE_SECONDS)


def _fact_id(fact: Dict[str, Any]) -> str:
    """Stable identifier for tie-breaking (facts carry ``fact_id``, not ``id``)."""
    return str(fact.get("fact_id") or fact.get("id") or "")


def _fact_access_count(fact: Dict[str, Any]) -> int:
    """Parsed non-negative ``access_count`` for a fact, 0 on anything unusable."""
    try:
        return max(int((fact.get("metadata") or {}).get("access_count", 0) or 0), 0)
    except (TypeError, ValueError):
        return 0


def _fact_quality(fact: Dict[str, Any]) -> float:
    """Parsed ``quality_score`` for a fact, 0.0 on anything unusable."""
    try:
        return float((fact.get("metadata") or {}).get("quality_score", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


# Slim ranking record kept per eligible fact during the scan: (fact_id, quality, access_count, last_accessed).
Slim = Tuple[str, float, int, Any]


def _slim(fact: Dict[str, Any]) -> Slim:
    """The ranking record of *fact*."""
    return (
        _fact_id(fact),
        _fact_quality(fact),
        _fact_access_count(fact),
        (fact.get("metadata") or {}).get("last_accessed"),
    )


def _slim_score(slim: Slim, now: datetime, max_access: int) -> float:
    """Rank key from a slim record: static quality boosted by usage + recency (A2).

    ``quality + weight * (usage_boost + recency)`` where both boost terms are normalised to ``[0, 1]`` —
    usage against the busiest fact over the whole scan (``max_access``) — so the reinforcement is
    **bounded** (max ``2*weight``): a large quality gap always wins, while usage/recency break near-ties.
    With reinforcement disabled or ``weight <= 0`` this is the raw ``quality_score`` (pre-A2 ordering).
    """
    _, quality, access, last_accessed = slim
    if not _REINFORCE_ENABLED or _REINFORCE_WEIGHT <= 0.0:
        return quality
    usage_boost = math.log1p(access) / math.log1p(max_access) if max_access > 0 else 0.0
    return quality + _REINFORCE_WEIGHT * (usage_boost + _recency_factor(last_accessed, now))


def _effective_score(fact: Dict[str, Any], now: datetime, max_access: int = 0) -> float:
    """Rank key for a whole fact (see :func:`_slim_score`)."""
    return _slim_score(_slim(fact), now, max_access)


async def _eligible_page(page: List[Dict[str, Any]], principal: KbPrincipal, kb: Any) -> List[Dict[str, Any]]:
    """The facts of *page* that *principal* may rank, filtered BEFORE any ranking (#18073).

    ``SYSTEM_SCOPE`` and ordinary principals go through :func:`filter_for_principal`, the one visibility
    filter shared with RAG and chat grounding (#16664). A superadmin's root read (#19860, owner decision:
    ``search_filters.filter_for_principal``) is audited ONCE over the final selection, not per page, so
    here it is the same admin visibility, unaudited.
    """
    manager = getattr(kb, "ownership_manager", None)
    if getattr(principal, "is_superadmin", False):
        return await filter_search_results_by_permission(
            page, principal.user_id, principal.company_id, [], ownership_manager=manager, is_admin=True
        )
    return await filter_for_principal(page, principal, manager)


async def _scan_pages(kb: Any, principal: KbPrincipal):
    """Yield every page of the store, reduced to the facts *principal* may rank (quarantine dropped store-side)."""
    cursor = 0
    while True:
        cursor, page = await get_facts_page(kb, cursor, _SCAN_PAGE_SIZE)
        yield await _eligible_page(page, principal, kb)
        if cursor == 0:
            return


async def _rank_ids(kb: Any, principal: KbPrincipal, now: datetime) -> List[str]:
    """Ids of the best ``_CANDIDATE_POOL_SIZE`` eligible facts, ranked EXACTLY over the whole store (pass 1).

    Only slim tuples are held. A fact with no id cannot be tie-broken, reinforced or re-read, so it is not a
    candidate; id-ful duplicates (SCAN may repeat a key) collapse to one entry.
    """
    slims: Dict[str, Slim] = {}
    async for eligible in _scan_pages(kb, principal):
        slims.update({s[0]: s for s in map(_slim, eligible) if s[0]})
    max_access = max((s[2] for s in slims.values()), default=0)
    ranked = sorted(slims.values(), key=lambda s: (-_slim_score(s, now, max_access), s[0]))
    return [s[0] for s in ranked[:_CANDIDATE_POOL_SIZE]]


async def _read_bodies(kb: Any, principal: KbPrincipal, ids: List[str]) -> List[Dict[str, Any]]:
    """The facts for *ids*, in the order of *ids* (pass 2); re-filtered, so a fact that turned private is dropped."""
    wanted = set(ids)
    found: Dict[str, Dict[str, Any]] = {}
    async with contextlib.aclosing(_scan_pages(kb, principal)) as pages:
        async for eligible in pages:
            found.update({_fact_id(f): f for f in eligible if _fact_id(f) in wanted})
            if len(found) == len(wanted):
                break  # every candidate body is in hand: the rest of the second scan is wasted
    return [found[i] for i in ids if i in found]


def _select_within_budget(ranked: List[Dict[str, Any]], max_tokens: int, count_tokens) -> List[Dict[str, Any]]:
    """Leading facts of *ranked* whose summed token estimate fits *max_tokens*."""
    selected: List[Dict[str, Any]] = []
    used_tokens = 0
    for fact in ranked:
        tokens = count_tokens(fact.get("content", ""))
        if used_tokens + tokens > max_tokens:
            break
        selected.append(fact)
        used_tokens += tokens
    return selected


def _log_missing_manager_once() -> None:
    """Warn, once per process, that the KB has no ownership_manager so every story is empty."""
    global _missing_manager_logged
    if not _missing_manager_logged:
        _missing_manager_logged = True
        logger.warning("essential_story: the knowledge base has no ownership_manager; stories are empty")


async def _record_access(kb: Any, selected: List[Dict[str, Any]]) -> None:
    """A1 (#12552): reinforce the facts surfaced to the model; never blocks or fails story generation.

    Fires once per (model, principal, epoch) rebuild, not once per turn -- the cached story is served without it.
    """
    try:
        surfaced_ids = [f.get("fact_id") or f.get("id") for f in selected]
        await kb.record_fact_access([fid for fid in surfaced_ids if fid])
    except Exception:
        logger.debug("essential_story: record_fact_access skipped", exc_info=True)


def _retire(key: str, task: "asyncio.Future[str]") -> None:
    """Done-callback of a rebuild: drop it from ``_INFLIGHT`` and observe its outcome.

    Every waiter sees a failure through ``shield``; retrieving ``task.exception()`` here keeps the loop from
    logging "exception was never retrieved" when the only waiter was cancelled.
    """
    if _INFLIGHT.get(key) is task:
        del _INFLIGHT[key]
    if not task.cancelled():
        task.exception()


class EssentialStoryGenerator:
    """Generate a compact always-loaded memory summary for LLM system prompts."""

    async def generate(self, model_name: str | None = None, principal: KbPrincipal | None = None) -> str:
        """Generate compact memory summary fitting the model's token budget.

        ``principal`` (#16665) is who the story is for: only facts that principal may read are
        used. A missing principal yields an empty story, never an unscoped one.

        The story is cached under ``(model, principal scope, KB ACL epoch)``: a revocation replaces the epoch,
        so the next turn rebuilds. ``_cache_key`` says when the cache is bypassed, read and write alike.

        Never raises; returns empty string on any error so callers are
        unaffected when the knowledge base is unavailable.
        """
        try:
            model = model_name or "default"
            principal = require_kb_principal(principal)
            key = await self._cache_key(model, principal)
            if key is None:
                return await self._build(model, principal)
            fresh = await self._get_story(key)
            if fresh is not None:
                return fresh  # within the TTL and the epoch: no store scan on the chat hot path
            return await self._single_flight(key, model, principal)
        except Exception:
            logger.warning(
                "EssentialStoryGenerator.generate failed — returning empty string",
                exc_info=True,
            )
            return ""

    async def _cache_key(self, model: str, principal: KbPrincipal) -> str | None:
        """The cache key for *principal*'s story, or None when the cache must be bypassed (read and write alike).

        A superadmin's root read is audited per generation and a cache hit would skip it (#19860); with no
        trustworthy epoch there is nothing safe to key on.
        """
        epoch = None if getattr(principal, "is_superadmin", False) else await _trusted_epoch()
        if epoch is None:
            return None
        return _STORY_CACHE_KEY.format(model_name=model, scope=principal_scope_key(principal, epoch))

    async def _build(self, model: str, principal: KbPrincipal | None) -> str:
        """Scan the store as *principal* and render the story for *model* (uncached)."""
        facts = await self._fetch_top_facts(await self._get_token_budget(model), principal)
        return await self._format_output(facts)

    async def _rebuild(self, key: str, model: str, principal: KbPrincipal | None) -> str:
        """One cache-miss rebuild: build, then cache under *key*."""
        story = await self._build(model, principal)
        await self._set_story(key, story)
        return story

    async def _single_flight(self, key: str, model: str, principal: KbPrincipal | None) -> str:
        """Run the rebuild for *key* once however many callers miss together (a cancelled caller is shielded)."""
        task = _INFLIGHT.get(key)
        if task is None:
            task = asyncio.ensure_future(self._rebuild(key, model, principal))
            _INFLIGHT[key] = task
            task.add_done_callback(lambda t: _retire(key, t))
        return await asyncio.shield(task)

    async def _get_token_budget(self, model_name: str) -> int:
        """Read essential_story_tokens from context_windows.yaml for model."""
        try:
            # #7467: was sync `_YAML_PATH.read_text` blocking the event loop.
            text = await asyncio.to_thread(_YAML_PATH.read_text, encoding="utf-8")
            data: Dict[str, Any] = yaml.safe_load(text)
            models: Dict[str, Any] = data.get("models", {})
            entry = models.get(model_name) or {}
            if "essential_story_tokens" in entry:
                return int(entry["essential_story_tokens"])
            context_tokens = int(entry.get("context_window_tokens", 0))
            if context_tokens <= 8192:
                return 300
            if context_tokens <= 32768:
                return 600
            return 800
        except Exception:
            logger.warning(
                "Could not read token budget for %s — using %d",
                model_name,
                _DEFAULT_BUDGET,
            )
            return _DEFAULT_BUDGET

    def _estimate_tokens(self, text: str) -> int:
        """Approximate token count via the shared estimator (#13694).

        Was ``len(text.split()) * 1.3``, which returns **1** for any
        non-space-delimited script — so a CJK essential story was budgeted as a
        single token and every fact fitted. AutoBot is i18n across 11 locales,
        so that is not hypothetical.

        The replacement is not accurate either; see
        ``autobot_shared.token_count`` for the measured error in both
        directions. What changes is that this site now agrees with every other
        token estimate in the system instead of disagreeing with all of them.
        """
        return estimate_fast(text)

    async def _fetch_top_facts(self, max_tokens: int, principal: KbPrincipal | None = None) -> List[Dict[str, Any]]:
        """Query KB, sort by quality_score desc, return top facts within budget (as *principal*, #16665)."""
        from knowledge._composed import get_knowledge_base

        principal = require_kb_principal(principal)  # before any read: None raises, caught by generate()

        kb = await get_knowledge_base()
        if getattr(kb, "ownership_manager", None) is None:
            _log_missing_manager_once()  # no visibility decision is possible: an empty story, no wasted scan
            return []
        # #18073: rank the whole eligible set (was: the first 200 scanned, ranked after the cut, #3808).
        # A2 (#12553): the usage-aware effective score, ties broken by fact_id so equal scores never flip.
        now = datetime.now(tz=timezone.utc)
        bodies = await _read_bodies(kb, principal, await _rank_ids(kb, principal, now))
        selected = _select_within_budget(bodies, max_tokens, self._estimate_tokens)
        if getattr(principal, "is_superadmin", False):
            # #19860: one audited root read per generation, over what is actually surfaced.
            selected = await filter_for_principal(selected, principal, getattr(kb, "ownership_manager", None))
        await _record_access(kb, selected)
        return selected

    async def _format_output(self, facts: List[Dict[str, Any]]) -> str:
        """Format facts as a compact ## Essential Context block."""
        if not facts:
            return ""
        lines = ["## Essential Context"]
        for fact in facts:
            meta = fact.get("metadata") or {}
            category = meta.get("category", CategoryDefaults.GENERAL)
            content = fact.get("content", "").strip()
            if content:
                lines.append(f"[{category}] {content}")
        if len(lines) == 1:
            return ""
        return "\n".join(lines)

    async def _get_story(self, key: str) -> str | None:
        """The rendered story cached under *key* (model, principal, epoch), else None."""
        try:
            from autobot_shared.redis_client import get_redis_client

            redis = await get_redis_client(database="knowledge")
            value = await redis.get(key)
            if value is None:
                return None
            return value.decode("utf-8") if isinstance(value, bytes) else value
        except Exception:
            logger.debug("Essential story cache get failed", exc_info=True)
            return None

    async def _set_story(self, key: str, story: str) -> None:
        """Cache the rendered story under *key* for ``_STORY_CACHE_TTL`` seconds."""
        try:
            from autobot_shared.redis_client import get_redis_client

            redis = await get_redis_client(database="knowledge")
            await redis.setex(key, _STORY_CACHE_TTL, story)
        except Exception:
            logger.debug("Essential story cache set failed", exc_info=True)


__all__ = ["EssentialStoryGenerator"]
