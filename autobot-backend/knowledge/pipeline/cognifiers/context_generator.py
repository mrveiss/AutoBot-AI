# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Context Generator Cognifier - prepend LLM-generated context to each chunk.

Issue #1498: Contextual Retrieval - +35% RAG retrieval accuracy.
"""

import asyncio
import json

from autobot_shared.content_digest import content_digest
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client
from autobot_shared.ssot_config import config
from autobot_shared.time_utils import now_utc
from knowledge.pipeline.base import BaseCognifier, PipelineContext
from knowledge.pipeline.registry import TaskRegistry
from llm_shared.admission import AdmissionPriority
from llm_shared.response_failure import response_failed
from llm_shared.types import LLMType
from services.llm_service import get_llm_service

logger = get_logger(__name__)

_SUMMARY_PROMPT = (
    "You are summarizing a document for a retrieval system.\n"
    "Produce a concise 3-5 sentence summary covering the main topic, key facts,\n"
    "and scope of the document. Do not include opinions or speculation.\n\n"
    "Document:\n{doc_text}"
)

_CHUNK_PROMPT = (
    "Document summary: {doc_summary}\n\n"
    "Here is a chunk from this document:\n"
    "<chunk>{chunk_text}</chunk>\n\n"
    "Write a single concise sentence (max 30 words) that situates this chunk"
    " within the document context. The sentence will be prepended to the chunk"
    " to improve retrieval. Output only the sentence."
)

_DOC_TEXT_LIMIT = 4000
_CACHE_KEY_PREFIX = "context:summary:"


@TaskRegistry.register_cognifier("add_context")
class ContextGeneratorCognifier(BaseCognifier):
    """Prepend LLM-generated context sentences to each chunk (Issue #1498)."""

    def __init__(self, model=None, ttl_days=None):
        self.model = model or config.context_model
        # #13386: the config field is typed ``int`` now, so no parse happens
        # here. It previously read ``int(config.context_summary_ttl_days)`` on a
        # ``str`` field whose default was "", which made constructing this
        # cognifier raise anywhere a .env was absent.
        days = ttl_days or config.context_summary_ttl_days
        self.ttl_seconds = days * 86400
        self.llm = get_llm_service()

    async def process(self, context: PipelineContext) -> PipelineContext:
        if not self.is_enabled() or not context.chunks:
            return context
        await self.enrich(context.chunks, await self.summarize(context))
        logger.info(
            "Enriched %d chunks with context (model=%s)",
            len(context.chunks),
            self.model,
        )
        return context

    async def summarize(self, context: PipelineContext) -> str:
        """The cached or new summary of all of *context*'s chunks; empty when none could be made."""
        doc_text = "\n\n".join(c.content for c in context.chunks)
        return await self._get_or_create_summary(doc_text, str(context.document_id or ""))

    async def enrich(self, chunks: list, doc_summary: str) -> None:
        """Give each of *chunks* a context from a summary already made."""
        for chunk in chunks:
            await self._enrich_chunk(chunk, doc_summary)

    async def _get_or_create_summary(self, doc_text: str, doc_id: str) -> str:
        cache_key = f"{_CACHE_KEY_PREFIX}{doc_id}:{content_digest(doc_text)}"
        redis = get_redis_client(async_client=False, database="knowledge")
        cached = await asyncio.to_thread(redis.get, cache_key)
        if cached:
            return json.loads(cached).get("summary", "")
        summary = await self._call_llm_for_summary(doc_text)
        if not summary:
            # A failed/admission-timed-out call returns "": never cache a failure
            # as the document summary, so a later run retries (#21917).
            return summary
        payload = json.dumps(
            {
                "summary": summary,
                "model": self.model,
                "created_at": now_utc().isoformat(),
            }
        )
        await asyncio.to_thread(redis.setex, cache_key, self.ttl_seconds, payload)
        return summary

    async def _call_llm_for_summary(self, doc_text: str) -> str:
        prompt = _SUMMARY_PROMPT.format(doc_text=doc_text[:_DOC_TEXT_LIMIT])
        try:
            response = await self.llm.chat(
                [{"role": "user", "content": prompt}], llm_type=LLMType.ANALYSIS, priority=AdmissionPriority.BACKGROUND
            )
            if response_failed(response, what="Context summary"):
                return ""
            return response.content.strip()
        except Exception as e:  # noqa: BLE001
            logger.error("Context summary LLM call failed: %s", e)
            return ""

    async def _enrich_chunk(self, chunk, doc_summary: str) -> None:
        original = chunk.content
        ctx_text = await self._generate_chunk_context(doc_summary, original)
        if ctx_text:
            chunk.content = f"{ctx_text}\n\n{original}"
        chunk.metadata["contextual_text"] = ctx_text
        chunk.metadata["original_chunk"] = original
        chunk.metadata["has_context"] = bool(ctx_text)
        chunk.metadata["context_model"] = self.model
        chunk.metadata["context_generated_at"] = now_utc().isoformat()

    async def _generate_chunk_context(self, doc_summary: str, chunk_text: str) -> str:
        if not doc_summary:
            return ""
        prompt = _CHUNK_PROMPT.format(doc_summary=doc_summary, chunk_text=chunk_text)
        try:
            response = await self.llm.chat(
                [{"role": "user", "content": prompt}], llm_type=LLMType.ANALYSIS, priority=AdmissionPriority.BACKGROUND
            )
            if response_failed(response, what="Chunk context"):
                return ""
            return response.content.strip()
        except Exception as e:  # noqa: BLE001
            logger.error("Chunk context LLM call failed: %s", e)
            return ""

    @staticmethod
    def is_enabled() -> bool:
        # config.context_enabled is a bool (CONTEXT_ENABLED via ssot_config);
        # #7437 left a stale ``.lower()`` string check here. Read the bool
        # directly so the cognifier actually activates when enabled (#10644).
        return bool(config.context_enabled)
