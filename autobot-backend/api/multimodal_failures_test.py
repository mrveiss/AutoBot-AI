# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failing multimodal route answers the standard error envelope, never a 200 ``success: false``.

The handlers carry no ``except Exception`` of their own, so a failure reaches ``with_error_handling``:
a non-2xx ``detail.error`` envelope with fixed text. The deliberate 400s pass through unchanged.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.multimodal as route
from auth_middleware import get_current_user
from multimodal_processor import MultiModalProcessor

_LEAK = "leak-sentinel-dsn-9f3a"
_BASE = "/api/multimodal"
_IMAGE = {"file": ("shot.png", b"png-bytes", "image/png")}
_WAV_BYTES = b"RIFF\x00\x00\x00\x00WAVE"
_AUDIO = {"file": ("clip.wav", _WAV_BYTES, "audio/wav")}


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(route.router, prefix=_BASE)
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1", "role": "admin"}
    return TestClient(app)


def _failing_processor():
    processor = MagicMock()
    processor.process = AsyncMock(side_effect=RuntimeError(_LEAK))
    processor._process_combined = AsyncMock(side_effect=RuntimeError(_LEAK))
    processor.get_stats.side_effect = RuntimeError(_LEAK)
    monitor = processor.performance_monitor
    monitor.monitor_processing_performance = AsyncMock(side_effect=RuntimeError(_LEAK))
    monitor.optimize_gpu_memory = AsyncMock(side_effect=RuntimeError(_LEAK))
    monitor.get_performance_summary.side_effect = RuntimeError(_LEAK)
    return processor


def _assert_envelope(response, operation):
    error = response.json()["detail"]["error"]
    assert response.status_code == 500
    assert error["category"] == route.ErrorCategory.SERVER_ERROR.value
    assert error["code"].startswith("MULTIMODAL_")
    assert error["details"]["operation"] == operation
    assert error["trace_id"]
    assert _LEAK not in response.text


_ROUTES = [
    ("post", "/process/image", {"files": _IMAGE}, "process_image"),
    ("post", "/process/audio", {"files": _AUDIO}, "process_audio"),
    ("post", "/process/text", {"json": {"text": "hi"}}, "process_text"),
    ("post", "/fusion/combine", {"data": {"text": "hi"}}, "combine_multimodal_inputs"),
    ("get", "/stats", {}, "get_multimodal_stats"),
    ("get", "/performance/stats", {}, "get_performance_stats"),
    ("post", "/performance/optimize", {}, "optimize_performance"),
    ("get", "/performance/summary", {}, "get_performance_summary"),
]


@pytest.mark.parametrize(("verb", "path", "kwargs", "operation"), _ROUTES)
def test_failing_processor_answers_the_error_envelope(client, verb, path, kwargs, operation):
    with (
        patch.object(route, "processor", _failing_processor()),
        patch.object(route, "_get_gpu_stats", return_value=(False, {})),
    ):
        response = getattr(client, verb)(_BASE + path, **kwargs)

    _assert_envelope(response, operation)


def test_failing_embedding_generation_answers_the_error_envelope(client):
    with patch.object(route, "accelerated_embedding_generation", AsyncMock(side_effect=RuntimeError(_LEAK))):
        response = client.post(_BASE + "/embeddings/generate", json={"content": "hi", "modality": "text"})

    _assert_envelope(response, "generate_embedding")


def test_failing_cross_modal_search_is_an_error_never_empty_hits(client):
    engine = SimpleNamespace(cross_modal_search=AsyncMock(side_effect=RuntimeError(_LEAK)))
    with patch.object(route, "get_npu_search_engine", AsyncMock(return_value=engine)):
        response = client.post(_BASE + "/search/cross-modal", json={"query": "cat", "query_modality": "text"})

    _assert_envelope(response, "cross_modal_search")
    assert "results" not in response.json()
    assert "total_found" not in response.json()


def test_unreachable_search_engine_fails_the_search_route(client):
    with patch.object(route, "get_npu_search_engine", AsyncMock(side_effect=RuntimeError(_LEAK))):
        response = client.post(_BASE + "/search/cross-modal", json={"query": "cat", "query_modality": "text"})

    _assert_envelope(response, "cross_modal_search")


def test_failing_batch_size_update_answers_the_error_envelope(client):
    class _Exploding:
        def __contains__(self, item):
            raise RuntimeError(_LEAK)

    processor = SimpleNamespace(performance_monitor=SimpleNamespace(batch_sizes=_Exploding()))
    with patch.object(route, "processor", processor):
        response = client.post(_BASE + "/performance/batch-size", params={"modality": "image", "batch_size": 4})

    _assert_envelope(response, "update_batch_size")


def test_stats_keeps_reporting_when_only_the_search_engine_is_down(client):
    processor = MagicMock()
    processor.get_stats.return_value = {"model_availability": {}}
    with (
        patch.object(route, "processor", processor),
        patch.object(route, "_get_gpu_stats", return_value=(False, {})),
        patch.object(route, "get_npu_search_engine", AsyncMock(side_effect=RuntimeError(_LEAK))),
    ):
        response = client.get(_BASE + "/stats")

    body = response.json()
    assert response.status_code == 200
    assert body["search_engine_status"]["status"] == "unavailable"
    assert _LEAK not in response.text


def test_batch_size_refusals_are_client_errors(client):
    processor = SimpleNamespace(performance_monitor=SimpleNamespace(batch_sizes={"image": 8}))
    with patch.object(route, "processor", processor):
        unknown = client.post(_BASE + "/performance/batch-size", params={"modality": "<b>x</b>", "batch_size": 4})
        too_big = client.post(_BASE + "/performance/batch-size", params={"modality": "image", "batch_size": 999})

    assert unknown.status_code == too_big.status_code == 400
    assert "<b>x</b>" not in unknown.text
    assert "image" in unknown.json()["detail"]


@pytest.mark.parametrize(("path", "kwargs"), [(p, k) for _, p, k, _ in _ROUTES[:3]])
def test_a_crashing_internal_route_answers_the_envelope_through_the_real_process(client, path, kwargs):
    real = MultiModalProcessor()
    with (
        patch.object(route, "processor", real),
        patch.object(real, "_route_to_processor", new=AsyncMock(side_effect=RuntimeError(_LEAK))),
    ):
        response = client.post(_BASE + path, **kwargs)

    assert response.status_code == 500
    assert response.json()["detail"]["error"]["code"].startswith("MULTIMODAL_")
    assert _LEAK not in response.text


def test_a_failed_fusion_answers_the_envelope_never_a_200(client):
    real = MultiModalProcessor()
    with (
        patch.object(route, "processor", real),
        patch.object(real, "_route_to_processor", new=AsyncMock(side_effect=RuntimeError(_LEAK))),
    ):
        response = client.post(_BASE + "/fusion/combine", data={"text": "hi"})

    _assert_envelope(response, "combine_multimodal_inputs")


def test_deliberate_400s_are_kept(client):
    with patch.object(route, "processor", _failing_processor()):
        wrong_type = client.post(_BASE + "/process/image", files={"file": ("a.png", b"x", "text/plain")})
        empty_image = client.post(_BASE + "/process/image", files={"file": ("a.png", b"", "image/png")})
        not_audio = client.post(_BASE + "/process/audio", files={"file": ("a.wav", b"x", "text/plain")})
        empty_audio = client.post(_BASE + "/process/audio", files={"file": ("a.wav", b"", "audio/wav")})
        no_input = client.post(_BASE + "/fusion/combine", data={"intent": "decision_making"})

    assert [r.status_code for r in (wrong_type, empty_image, not_audio, empty_audio, no_input)] == [400] * 5
    assert _LEAK not in "".join(r.text for r in (wrong_type, empty_image, not_audio, empty_audio, no_input))


def test_process_audio_builds_its_input_through_the_builder(client):
    seen = []
    sentinel = object()
    result = MagicMock(success=True, result_id="r-1", confidence=0.9, result_data={}, metadata={})
    result.modality_type.value = "audio"
    fake = MagicMock()
    fake.process = AsyncMock(return_value=result)

    def _stub(*args):
        seen.append(args)
        return sentinel

    with patch.object(route, "processor", fake), patch.object(route, "_build_audio_modal_input", _stub):
        response = client.post(_BASE + "/process/audio", files=_AUDIO, data={"intent": "voice_command"})

    assert response.status_code == 200
    assert len(seen) == 1
    ((audio_data, upload, intent, user_id),) = seen
    assert audio_data == _WAV_BYTES
    assert (upload.filename, upload.content_type) == ("clip.wav", "audio/wav")
    assert intent == "voice_command"
    assert user_id == "u1"
    fake.process.assert_awaited_once_with(sentinel)
