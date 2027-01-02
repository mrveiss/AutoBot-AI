# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The worker manager's pulse probe: which model to ask, what to ask it, and saying when it could not (#24342).

These answers to a canary are a failure of the worker, and no others:

- ``timeout``: no answer in time.
- ``exception``: the request raised.
- ``inference_error``: the worker answered with an error, or could no longer be reached.
- ``malformed_response``: a vector was asked for, and the answer's result holds none.
- ``canary_token_missing``: an answer with generated text (``output`` or ``text``) that lacks the expected token.

The manager counts a silent heartbeat before any canary. A passed canary that took far longer than the pool's is
logged and is no failure. The failures counted are those in a row.

Everything else is "not probed", of two kinds (#24441):

- The worker answered the request without an error, but the answer cannot show whether the model works: it returns
  no vectors, or its answer holds no generated text. This ends the run of failures.
- The answer is simulated or comes from the cache, or nothing was asked (the health could not be asked; the worker
  is busy and getting on with its work; no loaded model it can answer for). This neither adds to the run nor ends it.
"""

import asyncio
import random
from typing import Any, Mapping, NamedTuple
from uuid import uuid4

from autobot_shared.embedding_model import is_embedding_model_id
from autobot_shared.npu.worker_requests import EMBED, GENERATE, takes_in
from autobot_shared.npu_worker_report import measured_figures, reported_loaded_models, reported_task_types

#: How long the worker has to say which models are loaded.
_HEALTH_TIMEOUT_S = 10


class CanaryOutcome(NamedTuple):
    """What a canary showed: a pass when both texts are None."""

    failure: str | None = None
    #: Why the answer cannot judge the worker.
    not_probed: str | None = None
    #: The worker answered the request without an error, whatever the answer can show.
    answered: bool = False


def _getting_on(client: Any, health: Mapping[str, Any]) -> bool:
    """Whether the worker has work queued and may still be doing it, so a canary would only add to the queue.

    A busy worker is asked again when it has finished no model call since the last look: a hung one finishes none.
    What was seen is kept on the worker's *client*. A worker that reports no ``model_calls`` is probed as before.
    """
    done = health.get("model_calls")
    if not isinstance(done, int) or not measured_figures(health)["queue_depth"]:
        client.calls_when_busy = None
        return False
    before, client.calls_when_busy = getattr(client, "calls_when_busy", None), done
    return done != before


async def model_to_probe(client: Any) -> tuple[str | None, str | None]:
    """One of the loaded models the worker can answer for, or None and why none can be probed."""
    try:
        health = await asyncio.wait_for(client.check_health(), timeout=_HEALTH_TIMEOUT_S)
    except asyncio.TimeoutError:
        health = {}
    if health.get("status") != "healthy":
        return None, "the worker could not be asked for its health"
    if reported_task_types(health) == []:
        return None, "the worker takes no tasks"
    if _getting_on(client, health):
        return None, "the worker is busy and getting on with its work"
    models = reported_loaded_models(health)
    if not models:
        return None, "the worker reports no loaded model"
    if health.get("platform") == "windows" and "task_types" not in health:
        health = {**health, "task_types": [EMBED]}  # an older installed worker: vectors, and no text
    able = [model for model in models if takes_in(health, EMBED if is_embedding_model_id(model) else GENERATE)]
    if not able:
        if takes_in(health, GENERATE):
            return None, f"the worker returns no vectors for {models[0]}"
        return None, "the worker generates no text and has no embedding model loaded"
    return random.choice(able), None  # nosec B311  # which model a health check asks, not security


async def canary_failure(client: Any, model_id: str, canary: Mapping[str, Any], timeout_s: float) -> CanaryOutcome:
    """What one canary request shows about the worker."""
    prompt = canary.get("canary_prompt", "Reply with exactly: PULSE_OK")
    if canary.get("probe_mode") == "embedding" or is_embedding_model_id(model_id):
        return await _embedding_canary(client, model_id, prompt, timeout_s)

    result = await asyncio.wait_for(
        client.run_inference(model_id=model_id, input_text=prompt, max_tokens=16), timeout=timeout_s
    )
    if result.get("error"):
        return CanaryOutcome(failure="inference_error")
    text = result.get("output", result.get("text"))
    if text is None:
        return CanaryOutcome(not_probed=f"the answer of {model_id} holds no generated text", answered=True)
    if canary.get("expected_token", "PULSE_OK") not in text:
        return CanaryOutcome(failure="canary_token_missing")
    return CanaryOutcome()


async def _embedding_canary(client: Any, model_id: str, prompt: str, timeout_s: float) -> CanaryOutcome:
    """A vector for a text no cache holds."""
    data = {"texts": [f"{prompt} {uuid4().hex}"], "model_id": model_id}
    result = await asyncio.wait_for(client.offload_heavy_processing("embedding_batch", data), timeout=timeout_s)
    if result.get("unsupported"):
        why = f"the worker returns no vectors for {model_id}"
        return CanaryOutcome(not_probed=why, answered=not result.get("not_sent"))
    if result.get("mock"):  # before the error: such an answer is no success, and no fault either
        return CanaryOutcome(not_probed=f"the answers of {model_id} are not confirmed as real")
    if result.get("error"):
        return CanaryOutcome(failure="inference_error")
    if not result.get("embeddings"):
        return CanaryOutcome(failure="malformed_response")
    if result.get("cache_hit"):
        return CanaryOutcome(not_probed=f"the answer of {model_id} came from the worker's cache")
    return CanaryOutcome()
