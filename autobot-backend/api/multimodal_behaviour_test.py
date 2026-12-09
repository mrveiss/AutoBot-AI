# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.multimodal`` routes (#22754).

Replaces the ``inspect.getsource`` assertions of the ``test_batch_171_*`` tests (the multimodal block of the
migration tests): a request the route refuses keeps its status (400 for a wrong or empty upload, or a fusion with no
input), a failing collaborator never reaches the caller as its cause, and a success answers with the shape its
response model promises. The doubles are in ``tests/_multimodal_behaviour_doubles.py``; importing ``api.multimodal`` loads no
model (the processor is a lazy proxy and ``torch`` is imported inside ``_get_gpu_stats``, which the tests patch).

The ``@with_error_handling`` envelope (``MULTIMODAL`` prefix, category ``server_error``, the operation names) that the
old strings asserted is not reachable on any of these routes: every handler body sits inside its own ``try`` that
swallows the failure into a ``success: false`` body, so the decorator never sees an exception. The tests assert that
body and that the cause never appears in it; the HTTP status of a swallowed failure is deliberately not asserted
(the old strings pinned the unreachable 500; whether a 200 carrying ``success: false`` is right is reported as a
defect candidate on #22754). The old ``test_batch_171_health_check_simple_pattern`` and the health check in the
all-endpoints and 100-percent tests name ``multimodal.health_check``, which no longer exists (the module registers
``probe_multimodal`` instead), and ``hasattr(multimodal, "torch")`` is false since ``torch`` became a lazy import:
both were already failing.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest

from api.multimodal import HardwareDevice
from multimodal_processor import ModalityType, MultimodalProcessingIntent
from tests._behaviour_app import LEAK
from tests._multimodal_behaviour_doubles import (
    BASE,
    BATCH_SIZES,
    MODELS,
    STATS,
    USER,
    install_multimodal_doubles,
    multimodal_client,
)

_PNG = ("pic.png", b"\x89PNG-bytes", "image/png")
_WAV = ("clip.wav", b"RIFF-bytes", "audio/wav")
_GENERIC = "Internal server error"


@pytest.fixture
def ns(monkeypatch):
    return install_multimodal_doubles(monkeypatch)


@pytest.fixture
def client(ns):
    return multimodal_client()


def _boom(*, asynchronous: bool = True):
    return (AsyncMock if asynchronous else Mock)(side_effect=KeyError(LEAK))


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
    assert (body["device_used"], body["persistence"], body["error_message"]) == ("cpu", "stored", None)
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


@pytest.mark.parametrize(
    ("path", "modality", "kwargs", "message"),
    [
        ("/process/image", "image", {"files": {"file": _PNG}}, "Image processing failed"),
        ("/process/audio", "audio", {"files": {"file": _WAV}}, "Audio processing failed"),
        ("/process/text", "text", {"json": {"text": "hello"}}, "Text processing failed"),
    ],
    ids=["image", "audio", "text"],
)
def test_a_failing_processor_answers_an_unsuccessful_result_with_fixed_text_and_never_its_cause(
    client, ns, path, modality, kwargs, message
) -> None:
    ns.processor.process = _boom()

    response = client.post(f"{BASE}{path}", **kwargs)

    body = response.json()
    assert (body["success"], body["modality"], body["confidence"]) == (False, modality, 0.0)
    assert body["error_message"] == message
    assert LEAK not in response.text


def test_generating_an_embedding_answers_the_vector_and_the_device_asked_for(client, ns) -> None:
    auto = client.post(f"{BASE}/embeddings/generate", json={"content": "hi", "modality": "text"})
    request = {"content": "hi", "modality": "text", "preferred_device": "GPU"}
    gpu = client.post(f"{BASE}/embeddings/generate", json=request)

    assert (auto.status_code, auto.json()["embedding"], auto.json()["dimension"]) == (200, [0.5, 0.25], 2)
    assert (auto.json()["success"], auto.json()["modality"], auto.json()["device_used"]) == (True, "text", "auto")
    assert gpu.json()["device_used"] == str(HardwareDevice.GPU)
    assert ns.embed.await_args_list[1].kwargs == {
        "content": "hi",
        "modality": "text",
        "preferred_device": HardwareDevice.GPU,
    }


def test_a_failing_embedding_generator_answers_a_fixed_failure_and_never_its_cause(client, ns) -> None:
    ns.embed.side_effect = KeyError(LEAK)

    response = client.post(f"{BASE}/embeddings/generate", json={"content": "hi", "modality": "text"})

    body = response.json()
    assert (body["success"], body["error"]) == (False, _GENERIC)
    assert LEAK not in response.text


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


def test_a_failing_search_engine_answers_no_hits_and_never_its_cause(client, ns) -> None:
    ns.engine.cross_modal_search = _boom()

    response = client.post(f"{BASE}/search/cross-modal", json={"query": "cat", "query_modality": "text"})

    assert (response.json()["results"], response.json()["total_found"]) == ({}, 0)
    assert LEAK not in response.text


def test_the_stats_answer_the_processor_the_search_engine_and_the_model_flags(client) -> None:
    response = client.get(f"{BASE}/stats")

    body = response.json()
    assert (response.status_code, body["success"], body["system_status"]) == (200, True, "healthy")
    assert (body["processor_stats"], body["gpu_available"], body["gpu_stats"]) == (STATS, False, {})
    assert (body["search_engine_status"], body["model_availability"]) == ({"status": "ok"}, MODELS)
    assert (body["vision_models_available"], body["audio_models_available"]) == (True, False)


def test_stats_with_an_unavailable_search_engine_still_answer_with_a_fixed_engine_status(client, monkeypatch) -> None:
    from api import multimodal as multimodal_api

    monkeypatch.setattr(multimodal_api, "get_npu_search_engine", _boom())

    response = client.get(f"{BASE}/stats")

    body = response.json()
    assert (body["success"], body["search_engine_status"]) == (True, {"error": _GENERIC, "status": "unavailable"})
    assert LEAK not in response.text


def test_a_failing_stats_collaborator_answers_a_fixed_failure_and_never_its_cause(client, ns) -> None:
    ns.processor.get_stats = _boom(asynchronous=False)

    response = client.get(f"{BASE}/stats")

    body = response.json()
    assert (body["success"], body["error"], body["system_status"]) == (False, _GENERIC, "error")
    assert (body["vision_models_available"], body["audio_models_available"]) == (False, False)
    assert LEAK not in response.text


def test_combining_inputs_processes_each_one_and_fuses_them(client, ns) -> None:
    response = client.post(
        f"{BASE}/fusion/combine", files={"image_file": _PNG}, data={"text": "caption", "intent": "decision_making"}
    )

    body = response.json()
    assert (response.status_code, body["success"], body["modalities_combined"]) == (200, True, 2)
    assert (body["fusion_result"], body["fusion_confidence"]) == ({"label": "cat"}, 0.9)
    assert (
        body["individual_results"]
        == [{"modality": "image", "confidence": 0.9, "data": {"label": "cat"}, "persistence": "stored"}] * 2
    )
    inputs = [call.args[0] for call in ns.processor.process.await_args_list]
    assert [i.modality_type for i in inputs] == [ModalityType.TEXT, ModalityType.IMAGE]
    assert {i.user_id for i in inputs} == {USER["user_id"]}
    combined = ns.processor._process_combined.await_args.args[0]
    assert (combined.modality_type, combined.metadata["image"], combined.metadata["text_preview"]) == (
        ModalityType.COMBINED,
        "pic.png",
        "caption",
    )


def test_combining_nothing_is_a_400_and_a_non_image_upload_is_refused_before_processing(client, ns) -> None:
    nothing = client.post(f"{BASE}/fusion/combine")
    not_an_image = client.post(f"{BASE}/fusion/combine", files={"image_file": ("pic.png", b"x", "text/plain")})

    assert (nothing.status_code, nothing.json()["detail"]) == (400, "At least one input modality required")
    assert (not_an_image.status_code, not_an_image.json()["detail"]) == (400, "File must be an image")
    assert ns.processor.process.called is False


def test_a_failing_fusion_answers_a_fixed_failure_and_never_its_cause(client, ns) -> None:
    ns.processor.process = _boom()

    response = client.post(f"{BASE}/fusion/combine", data={"text": "caption"})

    body = response.json()
    assert (body["success"], body["error"]) == (False, _GENERIC)
    assert LEAK not in response.text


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


@pytest.mark.parametrize(
    ("verb", "path", "breaker"),
    [
        ("get", "/performance/stats", ("monitor_processing_performance", True)),
        ("post", "/performance/optimize", ("optimize_gpu_memory", True)),
        ("get", "/performance/summary", ("get_performance_summary", False)),
    ],
    ids=["stats", "optimize", "summary"],
)
def test_a_failing_monitor_answers_a_fixed_failure_and_never_its_cause(client, ns, verb, path, breaker) -> None:
    name, asynchronous = breaker
    setattr(ns.processor.performance_monitor, name, _boom(asynchronous=asynchronous))

    response = getattr(client, verb)(f"{BASE}{path}")

    body = response.json()
    assert (body["success"], body["error"]) == (False, _GENERIC)
    assert LEAK not in response.text


def test_updating_a_batch_size_records_it_and_answers_the_old_and_new_size(client, ns) -> None:
    response = client.post(f"{BASE}/performance/batch-size", params={"modality": "text", "batch_size": 16})

    body = response.json()
    assert (response.status_code, body["success"], body["modality"]) == (200, True, "text")
    assert (body["old_batch_size"], body["new_batch_size"]) == (8, 16)
    assert ns.processor.performance_monitor.batch_sizes == {"text": 16, "image": 4}


@pytest.mark.parametrize(
    ("params", "error"),
    [
        ({"modality": "video", "batch_size": 4}, "Unknown modality: video"),
        ({"modality": "text", "batch_size": 0}, "Batch size must be between 1 and 128"),
        ({"modality": "text", "batch_size": 129}, "Batch size must be between 1 and 128"),
    ],
    ids=["unknown-modality", "too-small", "too-large"],
)
def test_a_batch_size_it_cannot_apply_is_reported_and_changes_nothing(client, ns, params, error) -> None:
    response = client.post(f"{BASE}/performance/batch-size", params=params)

    assert (response.json()["success"], response.json()["error"]) == (False, error)
    assert ns.processor.performance_monitor.batch_sizes == BATCH_SIZES


def test_a_failing_batch_size_store_answers_a_fixed_failure_and_never_its_cause(client, ns) -> None:
    class Failing(dict):
        def __contains__(self, key) -> bool:
            raise KeyError(LEAK)

    ns.processor.performance_monitor.batch_sizes = Failing()

    response = client.post(f"{BASE}/performance/batch-size", params={"modality": "text", "batch_size": 4})

    assert (response.json()["success"], response.json()["error"]) == (False, _GENERIC)
    assert LEAK not in response.text
