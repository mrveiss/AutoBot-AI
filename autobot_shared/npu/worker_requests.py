# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The bodies the NPU worker client sends, in the shapes both workers accept (#24342).

The Windows worker reads ``task_type``, ``model_name`` and ``input_data``; the container worker reads ``model_id``,
``input_text`` and the generation settings. Each ignores the other's names.
"""

import json
import time
from typing import Any, Awaitable, Callable, Dict, List, Tuple

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.http_egress_guard import EGRESS_POLICY
from autobot_shared.npu_worker_report import reported_task_types
from autobot_shared.ssot_constants import LLMDefaults

#: The task type of a request for generated text, and of one for a vector.
GENERATE = "chat_inference"
EMBED = "embedding_generation"

#: The task type of a search over sent documents.
SEARCH = "semantic_search"

#: The client's task names that go over the wire under another task type.
_WIRE_TASK_TYPES = {"embedding_batch": EMBED, "text_analysis": GENERATE, "knowledge_processing": GENERATE}

#: How long a worker's list is believed without being read again. No health read reaches some URLs, and one that
#: started to take a task since would stay left out. Longer than the registry's longest health interval (#24465).
_TASK_TYPES_TTL_S = env_float_clamped("AUTOBOT_NPU_TASK_TYPES_TTL_SECONDS", 600.0, positive_finite=True)
#: When each worker said what it takes, and what, by URL; a worker that says nothing is not here (#24440).
_task_types: Dict[str, Tuple[float, Tuple[str, ...]]] = {}

#: ``(path, body, pairing_instance) -> headers``: how this process signs a request to a worker.
SignRequest = Callable[[str, bytes, str], Awaitable[Dict[str, str]]]
_sign: SignRequest | None = None


def wire_task_type(task_type: str) -> str:
    """The task type that goes over the wire for *task_type*."""
    return _WIRE_TASK_TYPES.get(task_type, task_type)


def takes_in(health: Dict[str, Any], task_type: str) -> bool:
    """Whether the worker of this ``/health`` answer takes *task_type*.

    A worker lists them as ``task_types``. One that lists none is older than the list, and is sent what it was sent.
    """
    listed = reported_task_types(health)
    return listed is None or wire_task_type(task_type) in listed


def healthy_and_takes(health: Dict[str, Any], task_type: str) -> bool:
    """Whether the worker of this ``/health`` answer is healthy and takes *task_type*."""
    return health.get("status") == "healthy" and takes_in(health, task_type)


def remember_task_types(url: str, health: Dict[str, Any]) -> Dict[str, Any]:
    """Keep what the worker at *url* listed, for a caller that picks a worker without asking it; returns *health*."""
    listed = reported_task_types(health)
    if listed is None:
        _task_types.pop(url.rstrip("/"), None)
    else:
        _task_types[url.rstrip("/")] = (time.monotonic(), tuple(listed))
    return health


def _listed_by(url: str) -> Tuple[str, ...] | None:
    """What the worker at *url* listed; None when it listed nothing, or too long ago."""
    read_at, listed = _task_types.get(url.rstrip("/"), (0.0, None))
    return None if listed is None or time.monotonic() - read_at >= _TASK_TYPES_TTL_S else listed


def worker_takes(url: str, task_type: str) -> bool:
    """Whether the worker at *url* takes *task_type*, as far as it has said."""
    listed = _listed_by(url)
    return listed is None or wire_task_type(task_type) in listed


def takes_nothing(url: str) -> bool:
    """Whether the worker at *url* said it takes no task."""
    return _listed_by(url) == ()


def taking(urls: List[str], task_type: str) -> List[str]:
    """Those of *urls* whose workers take *task_type*."""
    return [url for url in urls if worker_takes(url, task_type)]


def not_taken(task_type: str) -> Dict[str, Any]:
    """The answer for a task that no request was sent for, as no worker asked takes it."""
    return {
        "success": False,
        "error": f"No NPU worker asked here takes {task_type} tasks",
        "unsupported": True,
        "not_sent": True,
        "fallback": True,
    }


def register_worker_signer(sign: SignRequest) -> None:
    """The backend holds the workers' key; it says here how a request that changes a worker is signed."""
    global _sign
    _sign = sign


async def post_model_load(http_client: Any, endpoint: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """``POST /models/load``, signed over the bytes sent for a worker that gives a ``pairing_instance``.

    The Windows worker accepts it only so; the container worker gives none and checks nobody. The endpoint is one the
    server was configured with, never a requester's, so the egress policy is ``EGRESS_POLICY`` (#17576).
    """
    # No redirect is followed: the signed body would go to a host that was not asked for
    health_url = f"{endpoint}/health"
    async with await http_client.get(health_url, allow_redirects=False, guard_egress=EGRESS_POLICY) as health:
        if 300 <= health.status < 400:
            return _load_failed("The worker answered with a redirect")
        instance = (await health.json()).get("pairing_instance") or ""  # also given while it answers 503
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if instance and _sign:
        headers = await _sign("/models/load", body, instance)
    url = f"{endpoint}/models/load"
    async with await http_client.post(
        url, data=body, headers=headers, allow_redirects=False, guard_egress=EGRESS_POLICY
    ) as response:
        if 300 <= response.status < 400:
            return _load_failed("The worker answered with a redirect")
        answer = await response.json()
        if response.status == 200:
            return answer
        return _load_failed(_detail_text(answer.get("detail")))


def _load_failed(why: str) -> Dict[str, Any]:
    return {"success": False, "error": why}


def _detail_text(detail: Any) -> str:
    """A worker's ``detail`` as one line: text as it is, a validation error's list by field and message."""
    if isinstance(detail, list):
        parts = [
            f"{'.'.join(str(step) for step in item.get('loc', []))}: {item.get('msg', '')}"
            for item in detail
            if isinstance(item, dict)
        ]
        detail = "; ".join(parts)
    return detail if isinstance(detail, str) and detail else "Model loading failed"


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
