# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
The shared half of the cognifiers that extract items from chunks (#24526).

Entities, facts, relationships, causal edges and events are all read the same way: chunks in
batches, one model call per batch, one call per chunk as the fallback. Each subclass keeps its
prompts, its converter and its result type.
"""

from typing import Any, Awaitable, Callable, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from knowledge.pipeline.base import BaseCognifier
from knowledge.pipeline.cognifiers.llm_utils import batched_chunk_extract, parse_or_fallback, user_turn
from knowledge.pipeline.models.chunk import ProcessedChunk
from llm_shared.admission import AdmissionPriority
from llm_shared.json_utils import extract_json_object
from llm_shared.response_failure import response_failed
from llm_shared.types import LLMType
from services.llm_service import get_llm_service

logger = get_logger(__name__)


class ChunkExtractor(BaseCognifier):
    """Batched and per-chunk model calls of an extracting cognifier.

    A subclass sets ``label`` (used in logs) and ``batch_prompt``, and defines
    ``_process_batch`` and ``_extract_from_chunk``.
    """

    label: str
    batch_prompt: str
    _process_batch: Callable[..., Awaitable[List[Any]]]

    def __init__(self, batch_size: int = 5, mode: str = "auto", nlp_threshold: int = 500) -> None:
        """
        Args:
            batch_size: Number of chunks to process per LLM batch
            mode: Extraction mode — "llm", "nlp", or "auto"
            nlp_threshold: Chunk count above which auto selects NLP (#2052)
        """
        self.batch_size = batch_size
        self.mode = mode
        self.nlp_threshold = nlp_threshold
        self.llm = get_llm_service()

    def _select_mode(self, chunks: List[ProcessedChunk]) -> str:
        """The configured mode; on "auto", "nlp" above ``nlp_threshold`` chunks, else "llm"."""
        if self.mode != "auto":
            return self.mode
        return "nlp" if len(chunks) > self.nlp_threshold else "llm"

    async def _in_batches(self, chunks: List[ProcessedChunk], *batch_args: Any) -> List[Any]:
        """Run ``_process_batch`` over the chunks, ``batch_size`` at a time."""
        items: List[Any] = []
        for i in range(0, len(chunks), self.batch_size):
            items.extend(await self._process_batch(chunks[i : i + self.batch_size], *batch_args))
        return items

    async def _batched_extract(
        self,
        chunks: List[ProcessedChunk],
        convert: Callable[[List[Any], ProcessedChunk], List[Any]],
        extract_one: Callable[[ProcessedChunk], Awaitable[List[Any]]],
        aux_of: Callable[[ProcessedChunk], str] | None = None,
    ) -> List[Any]:
        """One model call for the whole batch (#10598); per chunk when batching is off or fails (#11090)."""
        return await batched_chunk_extract(
            chunks,
            llm=self.llm,
            batch_prompt_template=self.batch_prompt,
            llm_type=LLMType.EXTRACTION,
            max_chunk_chars=config.cognifier_batch_max_chunk_chars,
            convert=convert,
            extract_one=extract_one,
            aux_of=aux_of,
        )

    async def _raw_items(self, prompt: str, chunk: ProcessedChunk) -> List[Any]:
        """The list in the model's reply to one chunk's prompt.

        A failed call gives an empty list so the pipeline goes on; an unparsable reply
        raises, so a broken prompt or model shows as an error (#10645).
        """
        try:
            response = await self.llm.chat(
                user_turn(prompt),
                llm_type=LLMType.EXTRACTION,
                structured_output=True,
                priority=AdmissionPriority.BACKGROUND,
            )
        except Exception as e:
            logger.error("%s extraction LLM call failed (transient) for chunk %s: %s", self.label, chunk.id, e)
            return []
        if response_failed(response, what=f"{self.label} extraction"):
            return []
        parsed = extract_json_object(response.content)
        return parsed if isinstance(parsed, list) else []

    def _parse_llm_response(self, content: str) -> list:
        """The list in a reply, or an empty one when it does not parse."""
        parsed = parse_or_fallback(content, [])
        return parsed if isinstance(parsed, list) else []
