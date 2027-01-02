# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The bodies the NPU worker client sends, in the shapes both workers accept (#24342).

The Windows worker reads ``task_type``, ``model_name`` and ``input_data``; the container worker reads ``model_id``,
``input_text`` and the generation settings. Each ignores the other's names.
"""

import json
from typing import Any, Awaitable, Callable, Dict, Tuple

from autobot_shared.ssot_constants import LLMDefaults

#: The task type of a request for generated text, and of one for a vector.
GENERATE = "chat_inference"
EMBED = "embedding_generation"

#: What asks a worker for one answer: ``NPUWorkerClient.run_inference``.
RunInference = Callable[..., Awaitable[Dict[str, Any]]]


def inference_body(
    model_id: str, input_text: str, max_tokens: int, temperature: float, top_p: float, task_type: str
) -> Dict[str, Any]:
    """The body of ``POST /inference``."""
    return {
        "model_id": model_id,
        "input_text": input_text,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "top_p": top_p,
        "task_type": task_type,
        "model_name": model_id,
        "input_data": {"text": input_text},
    }


def prompt_for(task_type: str, data: Dict[str, Any]) -> Tuple[str, int] | None:
    """The prompt and token budget of a task answered with text; None for any other task type."""
    if task_type == "text_analysis":
        prompt = f"Analyze the following text and extract key insights:\n\n{data.get('text', '')}"
        return prompt, data.get("max_tokens", LLMDefaults.ANALYSIS_MAX_TOKENS)
    if task_type == "knowledge_processing":
        knowledge = json.dumps(data.get("knowledge_data", {}))
        prompt = f"Process and summarize this knowledge data:\n\n{knowledge}"
        return prompt, data.get("max_tokens", LLMDefaults.KNOWLEDGE_MAX_TOKENS)
    return None


async def embed_texts(run_inference: RunInference, data: Dict[str, Any]) -> Dict[str, Any]:
    """One vector for each of ``data["texts"]``.

    A vector the worker does not confirm as real is made up: the batch then fails, with ``mock``, and holds no
    vectors. ``cache_hit`` when any came from its cache. A worker that answers without an error and without a
    ``result`` makes no vectors: ``unsupported``.
    """
    embeddings, mock, cache_hit = [], False, False
    for text in data.get("texts", []):
        answer = await run_inference(model_id=data.get("model_id", "default"), input_text=text, task_type=EMBED)
        result = answer.get("result")
        if not (result and result.get("embedding")):
            failed = {"success": False, "error": answer.get("error") or "The worker returned no embedding"}
            if result is None and not answer.get("error"):
                failed["unsupported"] = True
            return failed
        embeddings.append(result["embedding"])
        mock = mock or result.get("mock") is not False
        cache_hit = cache_hit or bool(result.get("cache_hit"))
    if mock:
        return {"success": False, "error": "The worker's vectors are not real", "mock": True, "fallback": True}
    return {"success": True, "embeddings": embeddings, "mock": False, "cache_hit": cache_hit}
