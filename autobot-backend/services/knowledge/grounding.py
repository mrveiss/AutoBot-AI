# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
The text knowledge retrieval hands the model: ``[Source N]`` formatting and the token budget.

Moved out of service.py in #23773, to keep that file under its size ceiling.
"""

from os.path import commonprefix
from typing import Any, Dict, List, Tuple

from autobot_shared.logging_manager import get_llm_logger
from autobot_shared.ssot_config import config

from .rag_firewall import inspect_and_quarantine

logger = get_llm_logger("chat_knowledge_service")

# #10652, #10736: prepended to the KB context to instruct the model to cite sources.
# Controlled by chat_citation_instruction_enabled (AUTOBOT_CHAT_CITATION_INSTRUCTION).
CITATION_INSTRUCTION = (
    "Answer the user's question using the knowledge sources below. Cite the sources "
    "you rely on inline as [Source N]. If the sources do not contain the answer, say "
    "you don't know rather than guessing."
)


def _source_label(number: int) -> str:
    """What precedes source *number*'s text in the context."""
    return f"[Source {number}] "


def build_grounded_context(contents: List[str]) -> str:
    """Build the KB context block: optional grounding instruction + [Source N] labels (#10652).

    Shared by ChatKnowledgeService.format_knowledge_context and
    budget_grounded_context so the format + grounding instruction never drift
    between the two paths.
    """
    if not contents:
        return ""
    lines: List[str] = []
    if config.chat_citation_instruction_enabled:
        lines.append(CITATION_INSTRUCTION)
    lines.append("KNOWLEDGE CONTEXT:")
    for i, content in enumerate(contents, 1):
        lines.append(f"{_source_label(i)}{content.strip()}")
    return "\n".join(lines)


def _sources_within(context: str, length: int, numbers: int) -> int:
    """How many of the *numbers* sources have text in the first *length* characters of *context*.

    Searched from the last one back: a source's own text may imitate a label, and that can only list fewer.
    """
    end = len(context)
    for number in range(numbers, 0, -1):
        label = _source_label(number)
        start = context.rfind(label, 0, end)
        if start < 0:
            continue
        if context[start + len(label) : length].strip():
            return number
        end = start
    return 0


def keep_cited_sources(retrieved: str, in_prompt: str, knowledge: Dict[str, Any] | None) -> str:
    """After the prompt budget cut *retrieved* to *in_prompt*, keep only the sources still in it (#23796).

    *knowledge* is the turn's own ``citations`` and ``used_knowledge``, never the shared session's (#23903). The list is
    cut down in place: the turn returns that same list. A source cut part-way stays.
    Numbering is ``build_grounded_context``'s: the Nth citation that has content.

    Returns the knowledge to send: ``""`` when the cut left none of its sources, so that the prompt never asks
    for an answer from sources it does not hold.
    """
    if knowledge is None or in_prompt == retrieved:
        return in_prompt
    citations = knowledge.get("citations")
    if citations:
        numbered = [c for c in citations if c.get("content")]
        length = len(commonprefix([retrieved, in_prompt]))
        citations[:] = numbered[: _sources_within(retrieved, length, len(numbered))]
        if not citations:
            in_prompt = ""
    if not (in_prompt and citations):
        knowledge["used_knowledge"] = False
    return in_prompt


async def budget_grounded_context(
    kb_results: List[Dict[str, Any]],
    model_name: str | None = None,
    *,
    context_label: str = "budget_grounded_context",
) -> Tuple[str, List[Dict[str, Any]]]:
    """Estimate tokens, compress when over budget, rebuild via build_grounded_context. (#10837)

    Shared by ChatKnowledgeService.conversation_aware_retrieve and
    async_chat_workflow._budget_kb_context so the
    compress+rebuild sequence is never duplicated.  Each dict in kb_results must
    have a ``"content"`` key; dicts without content are silently skipped.

    #16930: every return path is inspected by the content firewall before the
    caller sees it, not only the uncompressed one. The string built here is not
    one anything else inspected (``compress_kb_results`` keeps a SUBSET of the
    results), so an earlier verdict is never carried over to it. This covers
    ``async_chat_workflow._budget_kb_context`` too, whose ``kb_results`` get no
    other check.

    #23773: ``kb_results`` must hold the unscrubbed text. A QUARANTINE verdict
    scrubs them in place after the context is built, so a second rebuild from
    them would give the model the placeholders.

    Args:
        kb_results: Dicts with at least a ``"content"`` key (citations or raw KB dicts).
        model_name: Active LLM model name for per-model budget tuning.  Pass the
            selected model (llm_handler path) or None to use the YAML default
            (async_chat_workflow path).
        context_label: Short description of the call site, surfaced in the
            firewall's own logging when it quarantines or blocks (#15026's
            ``context_label`` convention).

    Returns:
        Tuple of (context_str, effective_kb_results) where:
        - empty input → ("", [])
        - under budget → (context_str, kb_results) — full original list unchanged
        - compressed → (context_str, trimmed) — trimmed is the subset kept in the
          prompt, so callers can rebind citations to the trimmed list and avoid
          showing the user sources the model never saw (#10837 regression fix).
        - firewall blocks or escalates either string → ("", []) — never a partial context with
          no citations to explain it, same contract as an empty/under-threshold
          retrieval.
    """
    if not kb_results:
        return "", []

    from context_window_manager import ContextWindowManager
    from services.memory.compression import ContextCompressionService

    raw_context = build_grounded_context([r.get("content", "") for r in kb_results if r.get("content")])
    if not raw_context:
        return "", []

    cwm = ContextWindowManager()
    kc_tokens = cwm.estimate_tokens(raw_context)
    max_kb_tokens = cwm.get_max_history_tokens(model_name=model_name)
    if not await cwm.async_should_compress(content_tokens=kc_tokens, model_name=model_name):
        context, results = raw_context, kb_results
    else:
        svc = ContextCompressionService(
            model_thresholds={
                name: spec.get("compression_threshold", 8192)
                for name, spec in cwm.config.get("models", {}).items()
                if isinstance(spec, dict)
            }
        )
        trimmed = await svc.compress_kb_results(kb_results, max_tokens=max_kb_tokens)
        if not trimmed:
            return "", []
        compressed = build_grounded_context([r.get("content", "") for r in trimmed if r.get("content")])
        logger.info(
            "[#10837] KB compressed: %d → %d results (%d tokens)",
            len(kb_results),
            len(trimmed),
            cwm.estimate_tokens(compressed),
        )
        context, results = compressed, trimmed

    # #23706: a quarantined context also scrubs the citations returned with it.
    should_block, context = await inspect_and_quarantine(context, context_label=context_label, citation_lists=[results])
    if should_block:
        return "", []
    return context, results
