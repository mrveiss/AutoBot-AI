# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The worker manager's pulse probe: which model to ask, what to ask it, and saying when it could not (#24342)."""

import asyncio
import random
from typing import Any, Mapping

from autobot_shared.embedding_model import is_embedding_model_id
from autobot_shared.npu_worker_report import reported_loaded_models
from models.npu_models import NPUWorkerStatus, WorkerStatus

#: How long the worker has to say which models are loaded.
_HEALTH_TIMEOUT_S = 10


async def model_to_probe(client: Any) -> tuple[str | None, str | None]:
    """One of the models the worker's ``/health`` lists as loaded, or None and why none can be probed."""
    try:
        health = await asyncio.wait_for(client.check_health(), timeout=_HEALTH_TIMEOUT_S)
    except asyncio.TimeoutError:
        health = {}
    if health.get("status") != "healthy":
        return None, "the worker could not be asked for its health"
    models = reported_loaded_models(health)
    if not models:
        return None, "the worker reports no loaded model"
    return random.choice(models), None  # nosec B311  # which model a health check asks, not security


async def canary_failure(
    client: Any, model_id: str, canary: Mapping[str, Any], timeout_s: float
) -> tuple[str | None, str | None]:
    """The failure class of one canary request, or why its answer tells nothing; both None when it passed."""
    prompt = canary.get("canary_prompt", "Reply with exactly: PULSE_OK")
    if canary.get("probe_mode") == "embedding" or is_embedding_model_id(model_id):
        data = {"texts": [prompt], "model_id": model_id}
        result = await asyncio.wait_for(client.offload_heavy_processing("embedding_batch", data), timeout=timeout_s)
        if result.get("error"):
            return "inference_error", None
        if not result.get("embeddings"):
            return "malformed_response", None
        if result.get("mock"):
            return None, f"the answers of {model_id} are not confirmed as real"
        return None, None

    result = await asyncio.wait_for(
        client.run_inference(model_id=model_id, input_text=prompt, max_tokens=16), timeout=timeout_s
    )
    if result.get("error"):
        return "inference_error", None
    text = result.get("output") or result.get("text") or str(result)
    return (None if canary.get("expected_token", "PULSE_OK") in text else "canary_token_missing"), None


def not_probed_status(worker_id: str, status: NPUWorkerStatus | None, why: str) -> NPUWorkerStatus:
    """*status* with a message that its inference was not checked, and why; an unknown status when there is none."""
    current = status or NPUWorkerStatus(id=worker_id, status=WorkerStatus.UNKNOWN)
    return current.model_copy(update={"error_message": f"Not probed: {why}"})
