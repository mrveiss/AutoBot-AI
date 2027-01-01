# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every synthesis is recorded exactly once, whole clips too; a request with no audio records no rate (#13767)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.tts_client import TTSClient, TTSWorkerUnavailable
from services.tts_client_test import (
    BLOCKING_URL_SUFFIX,
    STREAM_URL_SUFFIX,
    _framed,
    _make_routing_http_client,
    _real_wav,
)


@pytest.fixture
def metrics():
    recorder = MagicMock()
    with patch("autobot_shared.monitoring.prometheus_metrics.get_metrics_manager", return_value=recorder):
        yield recorder


def _worker(responses: dict):
    return patch("services.tts_client.get_http_client", return_value=_make_routing_http_client(responses))


def _rates(metrics: MagicMock) -> list:
    return [(c.args[0], c.args[1]) for c in metrics.record_tts_synthesis.call_args_list]


@pytest.mark.asyncio
async def test_a_whole_clip_is_recorded_once_as_blob(metrics):
    with _worker({BLOCKING_URL_SUFFIX: (200, _real_wav(1.0))}):
        await TTSClient().synthesize("hello")

    assert _rates(metrics) == [("blob", pytest.approx(1.0))]
    metrics.record_tts_first_chunk.assert_called_once()


@pytest.mark.asyncio
async def test_a_refused_whole_clip_records_nothing(metrics):
    with _worker({BLOCKING_URL_SUFFIX: (500, b"")}):
        with pytest.raises(TTSWorkerUnavailable):
            await TTSClient().synthesize("hello")

    metrics.record_tts_synthesis.assert_not_called()
    metrics.record_tts_first_chunk.assert_not_called()


@pytest.mark.asyncio
async def test_the_fallback_to_the_whole_clip_is_recorded_once(metrics):
    with _worker({STREAM_URL_SUFFIX: (404, b""), BLOCKING_URL_SUFFIX: (200, _real_wav(1.0))}):
        async for _ in TTSClient().stream_or_synthesize("hello"):
            pass

    assert _rates(metrics) == [("blob", pytest.approx(1.0))]
    metrics.record_tts_first_chunk.assert_called_once()


@pytest.mark.asyncio
async def test_a_stream_that_times_out_after_two_chunks_keeps_its_rate(metrics):
    chunks = [_real_wav(0.5), _real_wav(0.5)]
    http = _make_routing_http_client({STREAM_URL_SUFFIX: (200, b"")})
    reads = [part for chunk in chunks for part in (len(chunk).to_bytes(4, "big"), chunk)]
    answer = http.tracked_request("POST", STREAM_URL_SUFFIX)
    response = answer.__aenter__.return_value
    response.content.readexactly = AsyncMock(side_effect=[*reads, TimeoutError()])
    http.tracked_request = MagicMock(return_value=answer)
    with patch("services.tts_client.get_http_client", return_value=http):
        with pytest.raises(TimeoutError):
            async for _ in TTSClient().stream_or_synthesize("hello"):
                pass

    assert _rates(metrics) == [("stream", pytest.approx(0.5))]


@pytest.mark.asyncio
async def test_a_stream_that_fails_before_its_first_chunk_records_nothing(metrics):
    with _worker({STREAM_URL_SUFFIX: (200, (100).to_bytes(4, "big") + b"short")}):
        with pytest.raises(RuntimeError, match="truncated mid-chunk"):
            async for _ in TTSClient().stream_or_synthesize("hello"):
                pass

    metrics.record_tts_synthesis.assert_not_called()
    metrics.record_tts_first_chunk.assert_not_called()


@pytest.mark.asyncio
async def test_a_stream_the_caller_abandons_keeps_its_rate(metrics):
    with _worker({STREAM_URL_SUFFIX: (200, _framed([_real_wav(0.5), _real_wav(0.5)]))}):
        stream = TTSClient().stream_or_synthesize("hello")
        await anext(stream)
        await stream.aclose()

    assert _rates(metrics) == [("stream", pytest.approx(0.5))]


@pytest.mark.asyncio
async def test_a_cloned_clip_is_not_recorded(metrics):
    with _worker({"/tts/clone-voice": (200, _real_wav(1.0))}):
        await TTSClient().clone_voice("hello", b"reference")

    metrics.record_tts_synthesis.assert_not_called()
    metrics.record_tts_first_chunk.assert_not_called()
