# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for time-to-first-token capture in streaming (#14211).

Before this fix, ``llm_shared/streaming.py`` never captured a first-chunk
timestamp, so ``autobot_llm_time_to_first_token_seconds`` stayed empty even
when a client streamed a real response (both TTFT dashboard panels rendered
No Data). ``process_llm_stream`` now returns the elapsed time to the first
non-empty content chunk as its third element.
"""

from __future__ import annotations

import asyncio
from contextlib import nullcontext

import pytest

from utils.async_stream_processor import STREAM_BROKE_OFF, iter_llm_stream, process_llm_stream

_MIN_MEASURABLE_DELAY_SECONDS = 0.02


class _FakeStreamContent:
    """Minimal stand-in for ``aiohttp.ClientResponse.content``."""

    def __init__(self, chunks: list[bytes], delay_before_first: float = 0.0) -> None:
        self._chunks = chunks
        self._delay_before_first = delay_before_first

    def __aiter__(self):
        return self._generate()

    async def _generate(self):
        first = True
        for chunk in self._chunks:
            if first and self._delay_before_first:
                await asyncio.sleep(self._delay_before_first)
            first = False
            yield chunk


class _FakeResponse:
    def __init__(self, chunks: list[bytes], delay_before_first: float = 0.0) -> None:
        self.content = _FakeStreamContent(chunks, delay_before_first)


def _ollama_chunks() -> list[bytes]:
    return [
        b'{"message": {"content": "Hello"}}\n',
        b'{"message": {"content": " world"}}\n',
        b'{"done": true, "eval_count": 2, "eval_duration": 1000000}\n',
    ]


class TestTimeToFirstToken:
    """Guard: a completed streaming request observes a non-zero TTFT sample."""

    async def test_completed_stream_reports_positive_ttft(self):
        response = _FakeResponse(_ollama_chunks(), delay_before_first=_MIN_MEASURABLE_DELAY_SECONDS)

        content, completed_successfully, ttft_seconds = await process_llm_stream(response, provider="ollama")

        assert completed_successfully is True
        assert content == "Hello world"
        assert ttft_seconds is not None
        assert ttft_seconds > 0.0, "TTFT must be measurable once a content chunk has arrived (#14211)"
        # Sanity bound: TTFT should be roughly the injected delay, not the
        # whole stream duration (would indicate the *last* chunk was timed).
        assert ttft_seconds < 1.0

    async def test_stream_with_no_content_reports_no_ttft(self):
        """A stream that yields only control chunks (no content) has no TTFT to report."""
        response = _FakeResponse([b'{"done": true}\n'])

        _content, _completed, ttft_seconds = await process_llm_stream(response, provider="ollama")

        assert ttft_seconds is None

    async def test_non_streaming_path_has_no_ttft_by_construction(self):
        """process_llm_stream is only reached on the streaming path; a caller
        that never calls it (non-streaming requests) has no TTFT — verified
        via the default on LLMResponse.time_to_first_token_seconds."""
        from llm_shared.models import LLMResponse

        response = LLMResponse(content="ok")
        assert response.time_to_first_token_seconds is None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


_THINKING = b'{"message": {"role": "assistant", "content": "", "thinking": "hmm"}}\n'
_ANSWER = b'{"message": {"content": "ok"}}\n'
_DONE = b'{"done": true}\n'


class TestThinkingChunksAndChunkCaps:
    """#23416: ``max_chunks`` bounds content-bearing chunks; ``max_total_chunks`` bounds every chunk."""

    async def test_thinking_only_chunks_do_not_count_toward_max_chunks(self):
        response = _FakeResponse([_THINKING] * 50 + [_ANSWER, _DONE])

        content, completed, _ = await process_llm_stream(response, provider="ollama", max_chunks=5)

        assert (content, completed) == ("ok", True), "50 thinking chunks must not hit a 5-chunk content cap"

    async def test_content_chunks_still_hit_max_chunks(self):
        response = _FakeResponse([_ANSWER] * 10 + [_DONE])

        content, completed, _ = await process_llm_stream(response, provider="ollama", max_chunks=3)

        assert completed is False
        assert content == "ok" * 3

    async def test_thinking_chunks_count_toward_max_total_chunks(self):
        response = _FakeResponse([_THINKING] * 50 + [_ANSWER, _DONE])

        content, completed, _ = await process_llm_stream(
            response, provider="ollama", max_chunks=1000, max_total_chunks=10
        )

        assert (content, completed) == ("", False), "a runaway think loop still ends at the total bound"

    async def test_exactly_max_chunks_content_then_done_completes_with_usage(self):
        response = _FakeResponse([_ANSWER] * 3 + [_DONE])

        content, completed, _ = await process_llm_stream(response, provider="ollama", max_chunks=3)

        assert (content, completed) == ("ok" * 3, True), "the done chunk after exactly max_chunks pieces is read"

    async def test_one_content_chunk_over_max_chunks_is_cut_at_max_chunks_pieces(self):
        response = _FakeResponse([_ANSWER] * 4 + [_DONE])

        content, completed, _ = await process_llm_stream(response, provider="ollama", max_chunks=3)

        assert (content, completed) == ("ok" * 3, False)

    async def test_usage_of_a_done_chunk_after_exactly_max_chunks_content_is_recorded(self):
        done = b'{"done": true, "prompt_eval_count": 7, "eval_count": 3}\n'
        sink: dict = {}

        texts = [t async for t in iter_llm_stream(_FakeResponse([_ANSWER] * 3 + [done]), max_chunks=3, usage_sink=sink)]

        assert texts == ["ok"] * 3
        assert sink["prompt_tokens"] == 7 and sink["completion_tokens"] == 3


_FAILED = b'{"error": "model runner stopped"}\n'


class _DroppedResponse(_FakeResponse):
    """A response whose connection fails once its chunks are read."""

    def __init__(self, chunks: list[bytes]) -> None:
        super().__init__(chunks)
        self.content = self._drop(chunks)

    @staticmethod
    async def _drop(chunks: list[bytes]):
        for chunk in chunks:
            yield chunk
        raise ConnectionResetError("reset by peer")


class TestAnAnswerThatStoppedEarly:
    """#24603: an error after some text is reported, and the final chunk's own text is read."""

    async def test_an_error_after_text_keeps_the_text_and_reports_the_error(self):
        finish: dict = {}

        content, completed, _ = await process_llm_stream(_FakeResponse([_ANSWER, _FAILED]), finish_sink=finish)

        assert (content, completed) == ("ok", False)
        assert finish == {"error": "model runner stopped", "done_reason": "incomplete"}

    @pytest.mark.parametrize(
        ("response", "max_chunks", "error"),
        [
            pytest.param(lambda: _DroppedResponse([_ANSWER]), 5, {"error": STREAM_BROKE_OFF}, id="dropped"),
            pytest.param(lambda: _FakeResponse([_ANSWER]), 5, {"error": STREAM_BROKE_OFF}, id="closed-without-done"),
            pytest.param(lambda: _FakeResponse([_ANSWER] * 3), 1, {}, id="our-own-limit-is-no-error"),
        ],
    )
    async def test_an_answer_cut_by_anything_else_is_kept_and_marked(self, response, max_chunks, error):
        finish: dict = {}

        content, completed, _ = await process_llm_stream(response(), max_chunks=max_chunks, finish_sink=finish)

        assert (content, completed) == ("ok", False)
        assert finish == {**error, "done_reason": "incomplete"}

        texts: list = []
        sink: dict = {}
        with pytest.raises((RuntimeError, ConnectionResetError)) if error else nullcontext():
            async for text in iter_llm_stream(response(), max_chunks=max_chunks, usage_sink=sink):
                texts.append(text)
        assert texts == ["ok"]
        assert error or sink == {"done_reason": "incomplete"}

    async def test_a_connection_that_drops_before_any_text_leaves_no_answer(self):
        content, completed, _ = await process_llm_stream(_DroppedResponse([]))

        assert (content, completed) == ("", False)
        with pytest.raises(ConnectionResetError):
            _ = [text async for text in iter_llm_stream(_DroppedResponse([]))]

    async def test_the_sink_of_a_streaming_caller_gets_the_reason_the_answer_ended(self):
        sink: dict = {}
        last = b'{"done": true, "done_reason": "length"}\n'

        assert [text async for text in iter_llm_stream(_FakeResponse([_ANSWER, last]), usage_sink=sink)] == ["ok"]
        assert sink == {"done_reason": "length"}

    async def test_a_streaming_caller_gets_the_text_and_then_the_error(self):
        texts: list = []

        with pytest.raises(RuntimeError, match="incomplete.*model runner stopped"):
            async for text in iter_llm_stream(_FakeResponse([_ANSWER, _FAILED])):
                texts.append(text)

        assert texts == ["ok"]

    async def test_text_in_the_done_chunk_is_part_of_the_answer(self):
        last = b'{"message": {"content": " all"}, "done": true, "done_reason": "stop"}\n'

        content, completed, _ = await process_llm_stream(_FakeResponse([_ANSWER, last]), max_chunks=1)

        assert (content, completed) == ("ok all", True)
