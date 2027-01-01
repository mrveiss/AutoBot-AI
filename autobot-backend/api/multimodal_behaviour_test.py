# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.multimodal`` routes (#22754).

Replaces the ``inspect.getsource`` assertions of the ``test_batch_171_*`` tests (the multimodal block of the
migration tests): a request the route refuses keeps its status (400 for a wrong or empty upload, an unusable batch
size, or a fusion with no input), a success answers with the shape its response model promises, and the health probe
reports the processor. The doubles are in ``tests/_multimodal_behaviour_doubles.py``; importing ``api.multimodal``
loads no model (the processor is a lazy proxy and ``torch`` is imported inside ``_get_gpu_stats``, which the tests
patch).

A failing collaborator is not asserted here: since #22964/#22965 it raises the ``@with_error_handling`` envelope (a
500 with fixed text and no exception text), and ``api/multimodal_failures_test.py`` is the one home for that contract.
The old ``test_batch_171_health_check_simple_pattern`` and the health check in the all-endpoints and 100-percent tests
name ``multimodal.health_check``, which no longer exists (the module registers ``probe_multimodal`` instead), and
``hasattr(multimodal, "torch")`` is false since ``torch`` became a lazy import: both were already failing.
"""

from __future__ import annotations

import pytest

from api import multimodal as multimodal_api
from api import system_health
from api.multimodal import HardwareDevice, probe_multimodal
from multimodal_processor import ModalityType, MultimodalProcessingIntent
from tests._multimodal_behaviour_doubles import (
    BASE,
    BATCH_SIZES,
    MODELS,
    STATS,
    USER,
    install_multimodal_doubles,
    multimodal_client,
    result,
)

_PNG = ("pic.png", b"\x89PNG-bytes", "image/png")
_WAV = ("clip.wav", b"RIFF\x00\x00\x00\x00WAVE", "audio/wav")


@pytest.fixture
def ns(monkeypatch):
    return install_multimodal_doubles(monkeypatch)


@pytest.fixture
def client(ns):
    return multimodal_client()


def _processed(response, modality: str) -> dict:
    body = response.json()
    assert (response.status_code, body["success"], body["modality"]) == (200, True, modality)
    return body


def test_processing_an_image_hands_the_processor_the_upload_and_answers_its_result(client, ns) -> None:
    response = client.post(
        f"{BASE}/process/image", files={"file": _PNG}, data={"intent": "visual_qa", "question": "what is it"}
    )

    body = _processed(response, "image")
    assert (body["result_id"], body["confidence"], body["result_data"]) == ("r-1", 0.9, {"label": "cat"})
    assert (body["device_used"], body["persistence"]) == ("cpu", "stored")
    sent = ns.processor.process.call_args.args[0]
    assert (sent.modality_type, sent.intent, sent.data, sent.user_id) == (
        ModalityType.IMAGE,
        MultimodalProcessingIntent.VISUAL_QA,
        _PNG[1],
        USER["user_id"],
    )
    assert sent.metadata == {"filename": "pic.png", "content_type": "image/png", "question": "what is it"}


def test_an_image_upload_that_is_not_an_image_or_is_empty_is_a_400_and_never_reaches_the_processor(client, ns) -> None:
    wrong_type = client.post(f"{BASE}/process/image", files={"file": ("pic.png", b"x", "text/plain")})
    empty = client.post(f"{BASE}/process/image", files={"file": ("pic.png", b"", "image/png")})

    assert (wrong_type.status_code, wrong_type.json()["detail"]) == (400, "File must be an image")
    assert (empty.status_code, empty.json()["detail"]) == (400, "Empty image file")
    assert ns.processor.process.called is False


def test_processing_audio_hands_the_processor_the_upload_and_answers_its_result(client, ns) -> None:
    response = client.post(f"{BASE}/process/audio", files={"file": _WAV}, data={"intent": "voice_command"})

    assert (response.status_code, response.json()["success"]) == (200, True)
    sent = ns.processor.process.call_args.args[0]
    assert (sent.modality_type, sent.intent, sent.data, sent.user_id) == (
        ModalityType.AUDIO,
        MultimodalProcessingIntent.VOICE_COMMAND,
        _WAV[1],
        USER["user_id"],
    )
    assert sent.metadata == {"filename": "clip.wav", "content_type": "audio/wav"}


def test_an_audio_upload_that_is_not_audio_or_is_empty_is_a_400_and_never_reaches_the_processor(client, ns) -> None:
    wrong_type = client.post(f"{BASE}/process/audio", files={"file": ("clip.wav", b"x", "image/png")})
    empty = client.post(f"{BASE}/process/audio", files={"file": ("clip.wav", b"", "audio/wav")})

    assert (wrong_type.status_code, wrong_type.json()["detail"]) == (400, "File must be an audio file")
    assert (empty.status_code, empty.json()["detail"]) == (400, "Empty audio file")
    assert ns.processor.process.called is False


def test_processing_text_hands_the_processor_the_text_and_its_metadata(client, ns) -> None:
    response = client.post(
        f"{BASE}/process/text", json={"text": "hello", "intent": "content_generation", "metadata": {"k": 1}}
    )

    assert (response.status_code, response.json()["success"]) == (200, True)
    sent = ns.processor.process.call_args.args[0]
    assert (sent.modality_type, sent.intent, sent.data, sent.metadata, sent.user_id) == (
        ModalityType.TEXT,
        MultimodalProcessingIntent.CONTENT_GENERATION,
        "hello",
        {"k": 1},
        USER["user_id"],
    )


def test_generating_an_embedding_answers_the_vector_with_the_device_chosen_by_the_generator(client, ns) -> None:
    auto = client.post(f"{BASE}/embeddings/generate", json={"content": "hi", "modality": "text"})

    assert (auto.status_code, auto.json()["embedding"], auto.json()["dimension"]) == (200, [0.5, 0.25], 2)
    assert (auto.json()["success"], auto.json()["modality"], auto.json()["device_used"]) == (True, "text", "auto")
    assert ns.embed.await_args.kwargs["preferred_device"] is None


@pytest.mark.parametrize(
    ("name", "device"),
    [("GPU", HardwareDevice.GPU), ("NPU", HardwareDevice.NPU), ("cpu", HardwareDevice.CPU)],
)
def test_an_embedding_preference_reaches_the_generator_as_the_matching_device(client, ns, name, device) -> None:
    request = {"content": "hi", "modality": "text", "preferred_device": name}

    response = client.post(f"{BASE}/embeddings/generate", json=request)

    assert response.json()["device_used"] == str(device)
    assert ns.embed.await_args.kwargs == {"content": "hi", "modality": "text", "preferred_device": device}


def test_a_cross_modal_search_answers_the_hits_per_modality(client, ns) -> None:
    request = {"query": "cat", "query_modality": "text", "target_modalities": ["text"], "limit": 5}

    response = client.post(f"{BASE}/search/cross-modal", json=request)

    assert (response.status_code, response.json()["query"], response.json()["total_found"]) == (200, "cat", 1)
    assert response.json()["results"] == {
        "text": [
            {
                "content": "a cat",
                "modality": "text",
                "metadata": {"k": "v"},
                "score": 0.8,
                "doc_id": "d-1",
                "source_modality": "image",
                "fusion_confidence": 0.7,
            }
        ]
    }
    kwargs = ns.engine.cross_modal_search.await_args.kwargs
    assert (kwargs["query"], kwargs["query_modality"], kwargs["target_modalities"], kwargs["limit"]) == (
        "cat",
        "text",
        ["text"],
        5,
    )


def test_the_stats_answer_the_processor_the_search_engine_and_the_model_flags(client) -> None:
    response = client.get(f"{BASE}/stats")

    body = response.json()
    assert (response.status_code, body["success"], body["system_status"]) == (200, True, "healthy")
    assert (body["processor_stats"], body["gpu_available"], body["gpu_stats"]) == (STATS, False, {})
    assert (body["search_engine_status"], body["model_availability"]) == ({"status": "ok"}, MODELS)
    assert (body["vision_models_available"], body["audio_models_available"]) == (True, False)


def test_combining_inputs_processes_each_one_and_fuses_them(client, ns) -> None:
    ns.processor.process.side_effect = lambda given: result(given.modality_type)
    response = client.post(
        f"{BASE}/fusion/combine", files={"image_file": _PNG}, data={"text": "caption", "intent": "decision_making"}
    )

    body = response.json()
    assert (response.status_code, body["success"], body["modalities_combined"]) == (200, True, 2)
    assert (body["fusion_result"], body["fusion_confidence"]) == ({"label": "cat"}, 0.9)
    assert body["individual_results"] == [
        {"modality": kind, "confidence": 0.9, "data": {"label": "cat"}, "persistence": "stored"}
        for kind in ("text", "image")
    ]
    inputs = [call.args[0] for call in ns.processor.process.await_args_list]
    assert [i.modality_type for i in inputs] == [ModalityType.TEXT, ModalityType.IMAGE]
    assert {i.user_id for i in inputs} == {USER["user_id"]}
    combined, fused = ns.processor.fuse_results.call_args.args
    assert (combined.modality_type, combined.metadata) == (ModalityType.COMBINED, {"text_preview": "caption"})
    assert [r.modality_type for r in fused] == [ModalityType.IMAGE]


def test_combining_nothing_is_a_400_and_a_non_image_upload_is_refused_before_processing(client, ns) -> None:
    nothing = client.post(f"{BASE}/fusion/combine")
    not_an_image = client.post(f"{BASE}/fusion/combine", files={"image_file": ("pic.png", b"x", "text/plain")})

    assert (nothing.status_code, nothing.json()["detail"]) == (400, "At least one input modality required")
    assert (not_an_image.status_code, not_an_image.json()["detail"]) == (400, "File must be an image")
    assert ns.processor.process.called is False


def test_the_performance_stats_summary_and_optimisation_answer_what_the_monitor_reports(client, ns) -> None:
    stats = client.get(f"{BASE}/performance/stats").json()
    summary = client.get(f"{BASE}/performance/summary").json()
    optimised = client.post(f"{BASE}/performance/optimize").json()

    assert (stats["success"], stats["performance_metrics"], stats["processor_stats"]) == (True, {"gpu": "idle"}, STATS)
    assert stats["optimization_status"] == {
        "auto_optimization_enabled": True,
        "mixed_precision_enabled": True,
        "device": "cpu",
        "batch_sizes": BATCH_SIZES,
    }
    assert (summary["success"], summary["summary"]) == (True, {"healthy": True})
    assert (optimised["success"], optimised["optimization_result"]) == (True, {"freed_mb": 12})
    assert optimised["message"] == "Performance optimization completed"


def test_updating_a_batch_size_records_it_and_answers_the_old_and_new_size(client, ns) -> None:
    response = client.post(f"{BASE}/performance/batch-size", params={"modality": "text", "batch_size": 16})

    body = response.json()
    assert (response.status_code, body["success"], body["modality"]) == (200, True, "text")
    assert (body["old_batch_size"], body["new_batch_size"]) == (8, 16)
    assert ns.processor.performance_monitor.batch_sizes == {"text": 16, "image": 4}


@pytest.mark.parametrize(
    ("params", "error"),
    [
        ({"modality": "video", "batch_size": 4}, "Unknown modality; available modalities: text, image"),
        ({"modality": "text", "batch_size": 0}, "Batch size must be between 1 and 128"),
        ({"modality": "text", "batch_size": 129}, "Batch size must be between 1 and 128"),
    ],
    ids=["unknown-modality", "too-small", "too-large"],
)
def test_a_batch_size_it_cannot_apply_is_a_400_with_its_reason_and_changes_nothing(client, ns, params, error) -> None:
    response = client.post(f"{BASE}/performance/batch-size", params=params)

    assert (response.status_code, response.json()["detail"]) == (400, error)
    assert ns.processor.performance_monitor.batch_sizes == BATCH_SIZES


async def test_the_registered_health_probe_reports_ok_while_a_processor_is_bound() -> None:
    assert system_health._PROBES["multimodal"] is probe_multimodal

    health = await probe_multimodal()

    assert (health.name, health.status, health.detail) == ("multimodal", "ok", None)


async def test_the_health_probe_reports_down_when_the_processor_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(multimodal_api, "processor", None)

    health = await probe_multimodal()

    assert (health.name, health.status, health.detail) == ("multimodal", "down", "processor unavailable")
