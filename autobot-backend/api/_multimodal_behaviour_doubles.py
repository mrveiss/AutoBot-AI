# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Doubles and the patching shared by the ``api.multimodal`` behaviour tests (#22754).

The processor, the NPU search engine, the embedding generator and the GPU probe are patched in at the names
``api/multimodal.py`` looks them up, so no test loads a model, imports ``torch`` or touches a device. The real
``MultimodalResult`` and ``MultiModalInput`` types are used. Authentication is an overridden dependency.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np

from api import multimodal as multimodal_api
from api._behaviour_helpers import behaviour_client, build_app
from multimodal_processor import ModalityType, MultimodalProcessingIntent, MultimodalResult

#: Where the multimodal router is mounted in these tests.
BASE = "/api/multimodal"
USER = {"user_id": "u-1", "username": "alice", "role": "admin"}
MODELS = {"vision": {"clip_available": True}, "voice": {"whisper_available": False}}
STATS = {"requests": 7, "model_availability": MODELS}
BATCH_SIZES = {"text": 8, "image": 4}


def result(modality: ModalityType = ModalityType.IMAGE) -> MultimodalResult:
    """A successful processing result carrying a device and a persistence outcome."""
    return MultimodalResult(
        result_id="r-1",
        input_id="i-1",
        modality_type=modality,
        intent=MultimodalProcessingIntent.SCREEN_ANALYSIS,
        success=True,
        confidence=0.9,
        result_data={"label": "cat"},
        processing_time=0.1,
        metadata={"device_used": "cpu", "persistence": "stored"},
    )


def _processor() -> SimpleNamespace:
    monitor = SimpleNamespace(
        monitor_processing_performance=AsyncMock(return_value={"gpu": "idle"}),
        optimize_gpu_memory=AsyncMock(return_value={"freed_mb": 12}),
        get_performance_summary=Mock(return_value={"healthy": True}),
        batch_sizes=dict(BATCH_SIZES),
    )
    return SimpleNamespace(
        process=AsyncMock(return_value=result()),
        _process_combined=AsyncMock(return_value=result(ModalityType.COMBINED)),
        get_stats=Mock(return_value=STATS),
        performance_monitor=monitor,
        use_amp=True,
        device="cpu",
    )


def _engine() -> SimpleNamespace:
    hit = SimpleNamespace(
        content="a cat",
        modality="text",
        metadata={"k": "v"},
        score=0.8,
        doc_id="d-1",
        source_modality="image",
        fusion_confidence=0.7,
    )
    return SimpleNamespace(
        cross_modal_search=AsyncMock(return_value={"text": [hit]}),
        get_health_status=AsyncMock(return_value={"status": "ok"}),
    )


async def _read_audio(upload) -> bytes:
    """Stand-in for the capped audio read: the bytes as sent (the size cap is configuration, not a route rule)."""
    return await upload.read()


def install_multimodal_doubles(monkeypatch) -> SimpleNamespace:
    """Replace every collaborator ``api/multimodal.py`` reaches; return the doubles."""
    ns = SimpleNamespace(
        processor=_processor(),
        engine=_engine(),
        embed=AsyncMock(return_value=np.array([0.5, 0.25])),
    )
    monkeypatch.setattr(multimodal_api, "processor", ns.processor)
    monkeypatch.setattr(multimodal_api, "get_npu_search_engine", AsyncMock(return_value=ns.engine))
    monkeypatch.setattr(multimodal_api, "accelerated_embedding_generation", ns.embed)
    monkeypatch.setattr(multimodal_api, "_get_gpu_stats", Mock(return_value=(False, {})))
    monkeypatch.setattr(multimodal_api, "read_capped_audio", _read_audio)
    return ns


def multimodal_client():
    """A client for the multimodal router, authenticated as ``USER``."""
    application = build_app(multimodal_api.router, BASE, {multimodal_api.get_current_user: lambda: USER})
    return behaviour_client(application)
