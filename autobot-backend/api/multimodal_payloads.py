#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response payload builders for the multi-modal routes (split out of ``api.multimodal``, #22964)."""

import contextlib
import time
from typing import Iterator

from fastapi import HTTPException

from media.audio.disk_reserve import MediaLimitError
from media.core.pipeline import INVALID_MEDIA_TEXT, decode_base64_media
from media.embedding_input import REFUSED_MEDIA_TEXT, RefusedMediaError
from multimodal_processor import MultimodalResult


def uploaded_content(content: str | bytes, modality: str) -> str | bytes:
    """Request content: image and audio given as text is base64, refused with a 400 when it is not (#24529)."""
    if modality not in ("image", "audio") or not isinstance(content, str):
        return content
    try:
        return decode_base64_media(content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=INVALID_MEDIA_TEXT) from exc


@contextlib.contextmanager
def media_refusals() -> Iterator[None]:
    """Content that cannot be embedded is answered in fixed words, never with an exception's text (#24529)."""
    try:
        yield
    except RefusedMediaError as exc:
        raise HTTPException(status_code=400, detail=REFUSED_MEDIA_TEXT) from exc
    except MediaLimitError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.user_message) from exc


def serialize_search_results(results: dict) -> tuple[dict, int]:
    """Cross-modal search hits as plain dicts per modality, and the total hit count."""
    serialized = {
        modality: [
            {
                "content": hit.content,
                "modality": hit.modality,
                "metadata": hit.metadata,
                "score": hit.score,
                "doc_id": hit.doc_id,
                "source_modality": hit.source_modality,
                "fusion_confidence": hit.fusion_confidence,
            }
            for hit in hits
        ]
        for modality, hits in results.items()
    }
    return serialized, sum(len(hits) for hits in serialized.values())


def embedding_payload(embedding, modality: str, device_preference, processing_time: float) -> dict:
    """The ``/embeddings/generate`` body."""
    return {
        "success": True,
        "embedding": embedding.tolist(),
        "dimension": len(embedding),
        "modality": modality,
        "processing_time": processing_time,
        "device_used": str(device_preference) if device_preference else "auto",
    }


def stats_payload(
    processor_stats: dict, gpu: tuple, search_engine_status: dict, flags: tuple, model_availability: dict
) -> dict:
    """The ``/stats`` body; ``gpu`` is (available, stats), ``flags`` is (vision, audio) availability (#675).

    ``model_availability`` is the handler's own value, computed once for the flags too.
    """
    return {
        "success": True,
        "timestamp": time.time(),
        "processor_stats": processor_stats,
        "gpu_available": gpu[0],
        "gpu_stats": gpu[1],
        "search_engine_status": search_engine_status,
        "vision_models_available": flags[0],
        "audio_models_available": flags[1],
        "model_availability": model_availability,
        "system_status": "healthy",
    }


def fusion_payload(results: list[MultimodalResult], fusion_result: MultimodalResult, processing_time: float) -> dict:
    """The ``/fusion/combine`` body; every result has already passed ``raise_if_failed``."""
    return {
        "success": True,
        "fusion_result": fusion_result.result_data,
        "individual_results": [
            {
                "modality": r.modality_type.value,
                "confidence": r.confidence,
                "data": r.result_data,
                "persistence": (r.metadata or {}).get("persistence"),
            }
            for r in results
        ],
        "processing_time": processing_time,
        "fusion_confidence": fusion_result.confidence,
        "modalities_combined": len(results),
    }
