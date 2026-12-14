#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Multi-Modal AI Processing API Endpoints
Provides REST API access to GPU-accelerated multi-modal AI capabilities
"""

import time
import uuid
from typing import List

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from ai_hardware_accelerator import HardwareDevice, accelerated_embedding_generation
from api.multimodal_outcome import raise_if_failed
from api.multimodal_payloads import (
    embedding_payload,
    fusion_payload,
    serialize_search_results,
    stats_payload,
)
from api.schemas_ai_stack import (
    MultimodalBatchSizeData,
    MultimodalEmbeddingData,
    MultimodalFusionData,
    MultimodalOptimizeData,
    MultimodalPerfStatsData,
    MultimodalPerfSummaryData,
    MultiModalResponse,
    MultimodalStatsData,
)
from api.schemas_knowledge import (
    CrossModalSearchRequest,
    CrossModalSearchResponse,
    EmbeddingRequest,
    TextProcessingRequest,
)
from api.system_health import ComponentHealth, register_health_probe
from auth_middleware import get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import resolve_principal_id
from media.audio.upload_limits import read_capped_audio
from media.image_upload import require_image_upload
from multimodal_processor import (
    ModalityType,
    MultiModalInput,
    MultimodalProcessingIntent,
    MultimodalResult,
    processor,
)

# Import AutoBot multi-modal components
from npu_semantic_search import get_npu_search_engine

logger = get_logger(__name__)

# Initialize router
router = APIRouter(tags=["multimodal"])


# Helper functions
def _get_processing_intent(intent_str: str) -> MultimodalProcessingIntent:
    """Convert string intent to MultimodalProcessingIntent enum."""
    intent_mapping = {
        "analysis": MultimodalProcessingIntent.SCREEN_ANALYSIS,
        "visual_qa": MultimodalProcessingIntent.VISUAL_QA,
        "voice_command": MultimodalProcessingIntent.VOICE_COMMAND,
        "automation": MultimodalProcessingIntent.AUTOMATION_TASK,
        "content_generation": MultimodalProcessingIntent.CONTENT_GENERATION,
        "decision_making": MultimodalProcessingIntent.DECISION_MAKING,
    }
    return intent_mapping.get(intent_str.lower(), MultimodalProcessingIntent.SCREEN_ANALYSIS)


def _get_modality_type(modality_str: str) -> ModalityType:
    """Convert string modality to ModalityType enum."""
    modality_mapping = {
        "text": ModalityType.TEXT,
        "image": ModalityType.IMAGE,
        "audio": ModalityType.AUDIO,
        "video": ModalityType.VIDEO,
        "combined": ModalityType.COMBINED,
    }
    return modality_mapping.get(modality_str.lower(), ModalityType.TEXT)


def _principal_id(current_user: dict | None) -> str | None:
    """Owner scope for a multi-modal write (#13688).

    Delegates to the canonical claim resolver rather than reading ``user_id``
    directly: that claim is optional, so reading it alone dropped every
    principal minted without it and split one user across two owner silos
    depending on which endpoint wrote the row.

    Taken from the authenticated principal only — never from the request body,
    which would let a caller write into another tenant's memory.
    """
    return resolve_principal_id(current_user)


def _processed_response(result: MultimodalResult, processing_time: float) -> MultiModalResponse:
    """One builder for the three /process endpoints, so none can drop ``persistence`` (#16926)."""
    raise_if_failed(result, "process")
    metadata = result.metadata or {}
    return MultiModalResponse(
        success=result.success,
        result_id=result.result_id,
        modality=result.modality_type.value,
        processing_time=processing_time,
        confidence=result.confidence,
        result_data=result.result_data or {},
        device_used=metadata.get("device_used"),
        persistence=metadata.get("persistence"),
    )


def _build_image_modal_input(image_data, file, intent: str, question, user_id: str | None) -> MultiModalInput:
    """Helper for process_image. Ref: #1088."""
    input_id = f"image_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
    metadata = {"filename": file.filename, "content_type": file.content_type}
    if question:
        metadata["question"] = question
    return MultiModalInput(
        input_id=input_id,
        modality_type=ModalityType.IMAGE,
        intent=_get_processing_intent(intent),
        data=image_data,
        metadata=metadata,
        user_id=user_id,
    )


# API Endpoints


@router.post("/process/image", response_model=MultiModalResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="process_image",
    error_code_prefix="MULTIMODAL",
)
async def process_image(
    file: UploadFile = File(...),
    intent: str = Form(default="analysis"),
    question: str | None = Form(default=None),
    current_user: dict = Depends(get_current_user),
):
    """
    Process uploaded image with GPU-accelerated vision models.

    Issue #744: Requires authenticated user.
    """
    start_time = time.time()

    require_image_upload(file)

    # Read image data
    image_data = await file.read()
    if len(image_data) == 0:
        raise HTTPException(status_code=400, detail="Empty image file")

    modal_input = _build_image_modal_input(image_data, file, intent, question, _principal_id(current_user))

    # Process with unified processor
    result = await processor.process(modal_input)

    return _processed_response(result, time.time() - start_time)


async def _read_audio_upload(file: UploadFile) -> bytes:
    """The upload's bytes, or a 400 when it is not audio or is empty."""
    if not file.content_type or not file.content_type.startswith("audio/"):
        raise HTTPException(status_code=400, detail="File must be an audio file")
    audio_data = await read_capped_audio(file)
    if len(audio_data) == 0:
        raise HTTPException(status_code=400, detail="Empty audio file")
    return audio_data


def _build_audio_modal_input(audio_data: bytes, file: UploadFile, intent: str, user_id: str | None) -> MultiModalInput:
    return MultiModalInput(
        input_id=f"audio_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}",
        modality_type=ModalityType.AUDIO,
        intent=_get_processing_intent(intent),
        data=audio_data,
        metadata={"filename": file.filename, "content_type": file.content_type},
        user_id=user_id,
    )


@router.post("/process/audio", response_model=MultiModalResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="process_audio",
    error_code_prefix="MULTIMODAL",
)
async def process_audio(
    file: UploadFile = File(...),
    intent: str = Form(default="voice_command"),
    current_user: dict = Depends(get_current_user),
):
    """
    Process uploaded audio with GPU-accelerated speech models.

    Issue #744: Requires authenticated user.
    """
    start_time = time.time()
    audio_data = await _read_audio_upload(file)
    modal_input = _build_audio_modal_input(audio_data, file, intent, _principal_id(current_user))
    result = await processor.process(modal_input)
    return _processed_response(result, time.time() - start_time)


@router.post("/process/text", response_model=MultiModalResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="process_text",
    error_code_prefix="MULTIMODAL",
)
async def process_text(
    request: TextProcessingRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Process text with contextual understanding.

    Issue #744: Requires authenticated user.
    """
    start_time = time.time()

    # Create multi-modal input
    input_id = f"text_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"

    modal_input = MultiModalInput(
        input_id=input_id,
        modality_type=ModalityType.TEXT,
        intent=_get_processing_intent(request.intent),
        data=request.text,
        metadata=request.metadata or {},
        user_id=_principal_id(current_user),
    )

    # Process with unified processor
    result = await processor.process(modal_input)

    return _processed_response(result, time.time() - start_time)


def _device_preference(preferred: str | None) -> HardwareDevice | None:
    """The requested accelerator, or None for auto (and for an unrecognised name)."""
    if not preferred:
        return None
    device_mapping = {
        "gpu": HardwareDevice.GPU,
        "npu": HardwareDevice.NPU,
        "cpu": HardwareDevice.CPU,
    }
    return device_mapping.get(preferred.lower())


@router.post("/embeddings/generate", response_model=MultimodalEmbeddingData)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="generate_embedding",
    error_code_prefix="MULTIMODAL",
)
async def generate_embedding(
    request: EmbeddingRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Generate embeddings for any modality.

    Issue #744: Requires authenticated user.
    """
    start_time = time.time()
    device_preference = _device_preference(request.preferred_device)
    embedding = await accelerated_embedding_generation(
        content=request.content,
        modality=request.modality,
        preferred_device=device_preference,
    )
    return embedding_payload(embedding, request.modality, device_preference, time.time() - start_time)


@router.post("/search/cross-modal", response_model=CrossModalSearchResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="cross_modal_search",
    error_code_prefix="MULTIMODAL",
)
async def cross_modal_search(
    request: CrossModalSearchRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Perform cross-modal similarity search.

    Issue #744: Requires authenticated user.
    """
    start_time = time.time()

    search_engine = await get_npu_search_engine()
    results = await search_engine.cross_modal_search(
        query=request.query,
        query_modality=request.query_modality,
        target_modalities=request.target_modalities,
        limit=request.limit,
        similarity_threshold=request.similarity_threshold,
    )
    serialized_results, total_found = serialize_search_results(results)
    processing_time = time.time() - start_time

    return CrossModalSearchResponse(
        query=str(request.query),
        query_modality=request.query_modality,
        results=serialized_results,
        total_found=total_found,
        processing_time=processing_time,
    )


@router.get("/stats", response_model=MultimodalStatsData)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_multimodal_stats",
    error_code_prefix="MULTIMODAL",
)
async def get_multimodal_stats(
    current_user: dict = Depends(get_current_user),
):
    """
    Get multi-modal processing statistics and system status.

    Issue #744: Requires authenticated user.
    """
    processor_stats = processor.get_stats()
    model_availability = processor_stats.get("model_availability", {})
    return stats_payload(
        processor_stats,
        _get_gpu_stats(),
        await _search_engine_status(),
        _extract_model_availability_flags(model_availability),
        model_availability,
    )


async def _search_engine_status() -> dict:
    """The NPU search engine's health, or an "unavailable" stub when it cannot be reached."""
    try:
        search_engine = await get_npu_search_engine()
        return await search_engine.get_health_status()
    except Exception as e:
        logger.exception("Unexpected error: %s", e)
        return {"error": "Internal server error", "status": "unavailable"}


def _get_gpu_stats() -> tuple:
    """Helper for get_multimodal_stats. Ref: #1088."""
    import torch  # Issue #3016: lazy import — avoid ~3s startup cost

    gpu_available = torch.cuda.is_available()
    gpu_stats = {}
    if gpu_available:
        gpu_stats = {
            "gpu_memory_allocated_mb": torch.cuda.memory_allocated() / 1024 / 1024,
            "gpu_memory_reserved_mb": torch.cuda.memory_reserved() / 1024 / 1024,
            "gpu_device_count": torch.cuda.device_count(),
            "gpu_device_name": (torch.cuda.get_device_name(0) if torch.cuda.device_count() > 0 else None),
        }
    return gpu_available, gpu_stats


def _extract_model_availability_flags(model_availability: dict) -> tuple:
    """Helper for get_multimodal_stats. Ref: #1088."""
    vision = model_availability.get("vision", {})
    vision_available = vision.get("clip_available", False) or vision.get("blip_available", False)
    voice_available = model_availability.get("voice", {}).get("whisper_available", False)
    return vision_available, voice_available


def _create_text_input(text: str, intent: str, user_id: str | None) -> MultiModalInput:
    """Create MultiModalInput for text data (Issue #398: extracted)."""
    return MultiModalInput(
        input_id=f"text_{int(time.time() * 1000)}",
        modality_type=ModalityType.TEXT,
        intent=_get_processing_intent(intent),
        data=text,
        user_id=user_id,
    )


async def _create_image_input(image_file: UploadFile, intent: str, user_id: str | None) -> MultiModalInput:
    """Create MultiModalInput for image file (Issue #398: extracted)."""
    require_image_upload(image_file)  # #19088: gate before the read; the combine route reaches here too
    return MultiModalInput(
        input_id=f"image_{int(time.time() * 1000)}",
        modality_type=ModalityType.IMAGE,
        intent=_get_processing_intent(intent),
        metadata={"filename": image_file.filename},
        data=await image_file.read(),
        user_id=user_id,
    )


async def _create_audio_input(audio_file: UploadFile, intent: str, user_id: str | None) -> MultiModalInput:
    """Create MultiModalInput for audio file (Issue #398: extracted)."""
    audio_data = await read_capped_audio(audio_file)
    return MultiModalInput(
        input_id=f"audio_{int(time.time() * 1000)}",
        modality_type=ModalityType.AUDIO,
        intent=_get_processing_intent(intent),
        data=audio_data,
        metadata={"filename": audio_file.filename},
        user_id=user_id,
    )


async def _collect_modal_inputs(
    text: str | None,
    image_file: UploadFile | None,
    audio_file: UploadFile | None,
    intent: str,
    user_id: str | None,
) -> List[MultiModalInput]:
    """Collect all modal inputs from form data (Issue #398: extracted)."""
    inputs = []

    if text:
        inputs.append(_create_text_input(text, intent, user_id))

    if image_file:
        inputs.append(await _create_image_input(image_file, intent, user_id))

    if audio_file:
        inputs.append(await _create_audio_input(audio_file, intent, user_id))

    return inputs


def _create_combined_input(
    text: str | None,
    image_file: UploadFile | None,
    audio_file: UploadFile | None,
    intent: str,
    user_id: str | None,
) -> MultiModalInput:
    """Create combined MultiModalInput for fusion (Issue #398: extracted)."""
    return MultiModalInput(
        input_id=f"combined_{int(time.time() * 1000)}",
        modality_type=ModalityType.COMBINED,
        intent=_get_processing_intent(intent),
        data="",  # Not used for combined
        metadata={
            "image": image_file.filename if image_file else None,
            "audio": audio_file.filename if audio_file else None,
            "text_preview": text[:100] if text else None,
        },
        user_id=user_id,
    )


@router.post("/fusion/combine", response_model=MultimodalFusionData)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="combine_multimodal_inputs",
    error_code_prefix="MULTIMODAL",
)
async def combine_multimodal_inputs(
    text: str | None = Form(default=None),
    image_file: UploadFile | None = File(default=None),
    audio_file: UploadFile | None = File(default=None),
    intent: str = Form(default="decision_making"),
    current_user: dict = Depends(get_current_user),
):
    """
    Combine multiple modalities using attention-based fusion (Issue #398: refactored).

    Issue #744: Requires authenticated user.
    """
    start_time = time.time()

    # Collect all modal inputs using helper
    owner = _principal_id(current_user)
    inputs = await _collect_modal_inputs(text, image_file, audio_file, intent, owner)

    if not inputs:
        raise HTTPException(status_code=400, detail="At least one input modality required")

    results = [await processor.process(modal_input) for modal_input in inputs]

    # Create combined input and process fusion
    combined_input = _create_combined_input(text, image_file, audio_file, intent, owner)
    fusion_result = await processor._process_combined(combined_input)

    for outcome in (*results, fusion_result):
        raise_if_failed(outcome, "combine_multimodal_inputs")
    return fusion_payload(results, fusion_result, time.time() - start_time)


# Performance monitoring endpoints
@router.get("/performance/stats", response_model=MultimodalPerfStatsData)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_performance_stats",
    error_code_prefix="MULTIMODAL",
)
async def get_performance_stats(
    current_user: dict = Depends(get_current_user),
):
    """
    Get comprehensive performance statistics for multi-modal processing.

    Issue #744: Requires authenticated user.
    """
    # Get performance metrics from monitor
    performance_metrics = await processor.performance_monitor.monitor_processing_performance()

    # Get processor-specific stats
    processor_stats = processor.get_stats()

    # Combine all performance data
    return {
        "success": True,
        "timestamp": time.time(),
        "performance_metrics": performance_metrics,
        "processor_stats": processor_stats,
        "optimization_status": {
            "auto_optimization_enabled": True,
            "mixed_precision_enabled": processor.use_amp,
            "device": str(processor.device),
            "batch_sizes": processor.performance_monitor.batch_sizes,
        },
    }


@router.post("/performance/optimize", response_model=MultimodalOptimizeData)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="optimize_performance",
    error_code_prefix="MULTIMODAL",
)
async def optimize_performance(
    current_user: dict = Depends(get_current_user),
):
    """
    Manually trigger performance optimization.

    Issue #744: Requires authenticated user.
    """
    optimization_result = await processor.performance_monitor.optimize_gpu_memory()

    return {
        "success": True,
        "timestamp": time.time(),
        "optimization_result": optimization_result,
        "message": "Performance optimization completed",
    }


@router.get("/performance/summary", response_model=MultimodalPerfSummaryData)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_performance_summary",
    error_code_prefix="MULTIMODAL",
)
async def get_performance_summary(
    current_user: dict = Depends(get_current_user),
):
    """
    Get a concise performance summary.

    Issue #744: Requires authenticated user.
    """
    summary = processor.performance_monitor.get_performance_summary()

    return {"success": True, "timestamp": time.time(), "summary": summary}


@router.post("/performance/batch-size", response_model=MultimodalBatchSizeData)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_batch_size",
    error_code_prefix="MULTIMODAL",
)
async def update_batch_size(
    modality: str,
    batch_size: int,
    current_user: dict = Depends(get_current_user),
):
    """
    Update optimal batch size for a specific modality.

    Issue #744: Requires authenticated user.
    """
    if modality not in processor.performance_monitor.batch_sizes:
        allowed = ", ".join(processor.performance_monitor.batch_sizes)
        raise HTTPException(400, f"Unknown modality; available modalities: {allowed}")

    if batch_size < 1 or batch_size > 128:
        raise HTTPException(400, "Batch size must be between 1 and 128")

    old_size = processor.performance_monitor.batch_sizes[modality]
    processor.performance_monitor.batch_sizes[modality] = batch_size

    return {
        "success": True,
        "timestamp": time.time(),
        "modality": modality,
        "old_batch_size": old_size,
        "new_batch_size": batch_size,
        "message": f"Updated {modality} batch size from {old_size} to {batch_size}",
    }


@register_health_probe("multimodal")
async def probe_multimodal(
    request: Request | None = None,
) -> ComponentHealth:
    """Issue #3333: probe registration for multimodal module.

    Lightweight check: confirm the module-imported ``processor`` is
    bound. Skips the lazy torch import the handler performs.
    """
    try:
        if processor is None:
            return ComponentHealth(name="multimodal", status="down", detail="processor unavailable")
        return ComponentHealth(name="multimodal", status="ok")
    except Exception as exc:
        return ComponentHealth(
            name="multimodal",
            status="down",
            detail=f"probe error: {type(exc).__name__}",
        )


# Health check endpoint
