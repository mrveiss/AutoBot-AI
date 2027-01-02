# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Async Stream Processor - Replaces timeout-based streaming with completion detection
Handles LLM streaming responses using natural completion signals instead of timeouts
"""

import asyncio
import json
from dataclasses import dataclass
from enum import Enum
from typing import Any, AsyncIterator, Dict, List, Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import ModelConfig
from llm_shared import streaming
from llm_shared.models import INCOMPLETE_FINISH_REASON
from llm_shared.usage import ollama_usage

logger = get_logger(__name__)

#: Raised (and logged) when a stream is cut by a limit or provider error before any answer text arrived (#23416).
NO_ANSWER_CONTENT = "stream ended before any answer content was produced"

#: Raised to a streaming caller when the provider reports an error after part of the answer was yielded (#24603).
PARTIAL_ANSWER_ERROR = "the answer is incomplete, the provider reported an error"

# Issue #380: Module-level frozenset for O(1) lookup
_OPENAI_PROVIDERS = frozenset({"openai", "gpt"})


def ollama_error_of(chunk: Any) -> str | None:
    """The error a parsed Ollama stream line reports, or None: the one recognition of that line (#24603)."""
    return chunk.get("error") if isinstance(chunk, dict) else None


class StreamCompletionSignal(Enum):
    """Signals that indicate stream completion"""

    DONE_CHUNK_RECEIVED = "done_chunk_received"
    JSON_COMPLETION = "json_completion"
    PROVIDER_SPECIFIC = "provider_specific"
    CONNECTION_CLOSED = "connection_closed"
    ERROR_CONDITION = "error_condition"
    MAX_CHUNKS_REACHED = "max_chunks_reached"


@dataclass
class StreamProcessingResult:
    """Result of stream processing"""

    content: str
    completed_successfully: bool
    completion_signal: StreamCompletionSignal
    total_chunks: int
    processing_time: float
    metadata: Dict[str, Any]
    error_message: str | None = None


class StreamProcessor:
    """Base stream processor for different LLM providers"""

    def __init__(self, provider: str, max_chunks: int = ModelConfig.DEFAULT_MAX_CHUNKS):
        """Initialize stream processor with provider and chunk limit."""
        self.provider = provider
        self.max_chunks = max_chunks
        self.chunk_count = 0
        self.stream_error: str | None = None  # the error the provider reported inside the stream (#24603)
        self.accumulated_content = ""
        self.start_time = None
        self.usage: Dict[str, int] | None = None  # the token counts the provider's final chunk reported (#22123)
        self.done_reason: str | None = None  # why it ended, e.g. "length", when the provider says

    async def process_chunk(self, chunk_data: str) -> Tuple[bool, str | None]:
        """
        Process a single chunk. Returns (is_complete, content_to_add)
        Must be implemented by provider-specific processors
        """
        raise NotImplementedError

    def is_natural_completion(self, chunk_data: str, content_so_far: str) -> bool:
        """Check if chunk indicates natural completion"""
        return False

    def detect_error_condition(self, chunk_data: str) -> str | None:
        """Detect error conditions in chunk"""
        return None


class OllamaStreamProcessor(StreamProcessor):
    """Ollama-specific stream processor"""

    def __init__(self, max_chunks: int = ModelConfig.DEFAULT_MAX_CHUNKS):
        """Initialize Ollama stream processor."""
        super().__init__("ollama", max_chunks)
        self.expecting_done = False

    async def process_chunk(self, chunk_data: str) -> Tuple[bool, str | None]:
        """Process Ollama streaming chunk"""
        if not chunk_data.strip():
            return False, None

        try:
            # Parse JSON chunk
            chunk_json = json.loads(chunk_data.strip())

            # Check for error in chunk
            if "error" in chunk_json:
                error_msg = chunk_json.get("error", "Unknown error")
                logger.error("Ollama streaming error: %s", error_msg)
                return True, None  # Complete with error

            # The chunk that carries done=true can carry answer text too (#24603)
            content = chunk_json.get("message", {}).get("content", "") or chunk_json.get("response", "")

            # Check for completion signal
            if chunk_json.get("done", False):
                logger.info("🎯 Ollama stream completion signal received (done=true)")
                self.expecting_done = True
                self.usage = ollama_usage(chunk_json)  # the done chunk is the only one that carries the counts
                self.done_reason = chunk_json.get("done_reason")
                return True, content or None  # Natural completion

            return False, content or None

        except json.JSONDecodeError as e:
            logger.warning(f"Invalid JSON chunk from Ollama: {chunk_data[:100]}... Error: {e}")
            # Try to extract any plain text content
            if chunk_data.strip():
                return False, chunk_data.strip()
            return False, None

    def is_natural_completion(self, chunk_data: str, content_so_far: str) -> bool:
        """Check for natural completion indicators"""
        try:
            chunk_json = json.loads(chunk_data.strip())

            # Primary completion signal
            if chunk_json.get("done", False):
                return True

            # Secondary completion indicators
            if chunk_json.get("eval_count") and chunk_json.get("eval_duration"):
                return True  # Statistics usually indicate completion

            return False

        except json.JSONDecodeError:
            return False

    def detect_error_condition(self, chunk_data: str) -> str | None:
        """Detect Ollama error conditions"""
        try:
            chunk_json = json.loads(chunk_data.strip())
            return ollama_error_of(chunk_json)
        except json.JSONDecodeError:
            return None


class OpenAIStreamProcessor(StreamProcessor):
    """OpenAI-specific stream processor"""

    def __init__(self, max_chunks: int = ModelConfig.DEFAULT_MAX_CHUNKS):
        """Initialize OpenAI stream processor."""
        super().__init__("openai", max_chunks)

    async def process_chunk(self, chunk_data: str) -> Tuple[bool, str | None]:
        """Process OpenAI streaming chunk"""
        if not chunk_data.strip():
            return False, None

        # OpenAI uses SSE format
        if chunk_data.startswith("data: "):
            data_content = chunk_data[6:].strip()

            # Check for completion signal
            if data_content == "[DONE]":
                logger.info("🎯 OpenAI stream completion signal received ([DONE])")
                return True, None

            try:
                chunk_json = json.loads(data_content)

                # Extract content from delta
                choices = chunk_json.get("choices", [])
                if choices:
                    delta = choices[0].get("delta", {})
                    content = delta.get("content", "")

                    # Check for finish_reason
                    if choices[0].get("finish_reason"):
                        logger.info(f"🎯 OpenAI completion: {choices[0]['finish_reason']}")
                        return True, content if content else None

                    return False, content if content else None

            except json.JSONDecodeError:
                logger.warning("Invalid JSON in OpenAI chunk: %s", data_content)

        return False, None


def _check_stream_limits(
    current_buffer_size: int,
    max_buffer_size: int,
    total_chunk_count: int = 0,
    max_total_chunks: int | None = None,
) -> StreamCompletionSignal | None:
    """Issue #665: Extracted from _process_stream_loop to reduce function length.

    Check if stream has exceeded the total-chunk or buffer limits; ``total_chunk_count`` already
    includes the current chunk (``>``). The ``max_chunks`` content cap is not here: it is checked
    where a content chunk arrives (``_iter_stream_content``), so a ``done`` chunk that follows exactly
    ``max_chunks`` content chunks is still read and its usage kept (#23416).

    Returns:
        StreamCompletionSignal if limit exceeded, None otherwise.
    """
    if max_total_chunks is not None and total_chunk_count > max_total_chunks:
        logger.warning("⚠️ Reached maximum total chunk limit (%s), thinking included", max_total_chunks)
        return StreamCompletionSignal.MAX_CHUNKS_REACHED

    if current_buffer_size > max_buffer_size:
        logger.warning(
            "⚠️ Response exceeds buffer limit (%d bytes), truncating stream",
            max_buffer_size,
        )
        return StreamCompletionSignal.MAX_CHUNKS_REACHED

    return None


def _decode_chunk(chunk_bytes: bytes, chunk_count: int) -> str | None:
    """Issue #665: Extracted from _process_stream_loop to reduce function length.

    Decode chunk bytes to string with error handling.

    Returns:
        Decoded string or None if decode fails or empty.
    """
    try:
        chunk_data = chunk_bytes.decode("utf-8")
    except UnicodeDecodeError as e:
        logger.warning("Unicode decode error in chunk %s: %s", chunk_count, e)
        return None

    if not chunk_data.strip():
        return None

    return chunk_data


def _determine_completion_signal(
    processor: StreamProcessor,
    chunk_data: str,
    content_parts: List[str],
    chunk_count: int,
) -> StreamCompletionSignal:
    """Issue #665: Extracted from _process_stream_loop to reduce function length."""
    accumulated_content = "".join(content_parts)
    if processor.is_natural_completion(chunk_data, accumulated_content):
        logger.info("✅ Stream completed naturally after %d chunks", chunk_count)
        return StreamCompletionSignal.DONE_CHUNK_RECEIVED
    logger.info("✅ Stream completed (provider signal) after %d chunks", chunk_count)
    return StreamCompletionSignal.PROVIDER_SPECIFIC


def _check_error_condition(processor: StreamProcessor, chunk_data: str) -> StreamCompletionSignal | None:
    """Issue #665: Extracted from _process_stream_loop to reduce function length."""
    error = processor.detect_error_condition(chunk_data)
    if error:
        processor.stream_error = str(error)
        logger.error("❌ Stream error detected: %s", error)
        return StreamCompletionSignal.ERROR_CONDITION
    return None


@dataclass
class _LoopState:
    """What a stream loop learned besides its text: how it ended, how many chunks, the first-token time."""

    total_chunks: int = 0  # every chunk, thinking-only included: what ``max_total_chunks`` bounds
    content_chunks: int = 0  # content-bearing chunks: what ``max_chunks`` bounds (#23416)
    buffer_size: int = 0
    signal: StreamCompletionSignal | None = None
    ttft_seconds: float | None = None


async def _iter_stream_content(
    response,
    processor: StreamProcessor,
    state: _LoopState,
    max_chunks: int,
    max_buffer_size: int,
    stream_start: float | None,
    max_total_chunks: int | None,
) -> AsyncIterator[str]:
    """The ONE chunk loop (Issue #281, #551, #665): yields each content chunk until completion or a limit.

    ``state`` ends up holding the completion signal. Issue #14211: when ``stream_start`` (a
    ``streaming.mark_stream_start()`` reference) is given, the time to the first content chunk is captured.
    """
    content_parts: List[str] = []
    async for chunk_bytes in response.content:
        state.total_chunks += 1
        state.buffer_size += len(chunk_bytes)
        state.signal = _check_stream_limits(state.buffer_size, max_buffer_size, state.total_chunks, max_total_chunks)
        if state.signal:
            return
        chunk_data = _decode_chunk(chunk_bytes, state.total_chunks)
        if chunk_data is None:
            continue
        state.signal = _check_error_condition(processor, chunk_data)
        if state.signal:
            return
        is_complete, content_to_add = await processor.process_chunk(chunk_data)
        if content_to_add:
            if state.content_chunks >= max_chunks and not is_complete:  # the final chunk ends it anyway
                logger.warning("⚠️ Reached maximum chunk limit (%s)", max_chunks)
                state.signal = StreamCompletionSignal.MAX_CHUNKS_REACHED
                return
            state.content_chunks += 1
            if state.ttft_seconds is None and stream_start is not None:
                state.ttft_seconds = streaming.time_to_first_token(stream_start)
            content_parts.append(content_to_add)
            yield content_to_add
        if is_complete:
            state.signal = _determine_completion_signal(processor, chunk_data, content_parts, state.total_chunks)
            return
        if state.total_chunks % 10 == 0:  # brief yield to prevent blocking
            await asyncio.sleep(0)


async def _process_stream_loop(
    response,
    processor: StreamProcessor,
    max_chunks: int,
    max_buffer_size: int = 10 * 1024 * 1024,
    stream_start: float | None = None,
    max_total_chunks: int | None = None,
) -> Tuple[List[str], int, StreamCompletionSignal | None, float | None]:
    """Collect ``_iter_stream_content`` whole: the accumulate-then-return form of the one chunk loop."""
    state = _LoopState()
    content_parts = [
        text
        async for text in _iter_stream_content(
            response, processor, state, max_chunks, max_buffer_size, stream_start, max_total_chunks
        )
    ]
    return content_parts, state.total_chunks, state.signal, state.ttft_seconds


class StreamProcessorFactory:
    """Factory for creating provider-specific processors"""

    @staticmethod
    def create_processor(provider: str, max_chunks: int = ModelConfig.DEFAULT_MAX_CHUNKS) -> StreamProcessor:
        """Create appropriate processor for provider"""
        provider_lower = provider.lower()

        if provider_lower == "ollama":
            return OllamaStreamProcessor(max_chunks)
        elif provider_lower in _OPENAI_PROVIDERS:  # Issue #380
            return OpenAIStreamProcessor(max_chunks)
        else:
            # Generic processor for unknown providers
            return StreamProcessor(provider, max_chunks)


def _determine_stream_completion(
    completion_signal: StreamCompletionSignal,
) -> bool:
    """
    Determine if stream completed successfully based on signal.

    Issue #620.
    """
    return completion_signal in [
        StreamCompletionSignal.DONE_CHUNK_RECEIVED,
        StreamCompletionSignal.JSON_COMPLETION,
        StreamCompletionSignal.PROVIDER_SPECIFIC,
    ]


def _stopped_early(processor: StreamProcessor, completed: bool) -> Dict[str, str]:
    """What ``finish_sink`` also gets when the answer stopped before the model ended it (#24603); else nothing."""
    if processor.stream_error:
        return {"error": processor.stream_error, "done_reason": INCOMPLETE_FINISH_REASON}
    return {} if completed else {"done_reason": INCOMPLETE_FINISH_REASON}


def _log_stream_completion(
    chunk_count: int,
    content_length: int,
    completed_successfully: bool,
    completion_signal: StreamCompletionSignal,
    processing_time: float,
) -> None:
    """
    Log stream processing completion details.

    Issue #620.
    """
    logger.info(
        "Stream processing complete: " "chunks=%d, content_length=%d, success=%s, signal=%s, time=%.2fs",
        chunk_count,
        content_length,
        completed_successfully,
        completion_signal,
        processing_time,
    )


async def process_llm_stream(
    response,
    provider: str = "ollama",
    max_chunks: int = ModelConfig.DEFAULT_MAX_CHUNKS,
    max_buffer_size: int = 10 * 1024 * 1024,  # 10MB default
    usage_sink: Dict[str, int] | None = None,
    max_total_chunks: int | None = None,
    finish_sink: Dict[str, str] | None = None,
) -> Tuple[str, bool, float | None]:
    """
    Process LLM streaming response using completion signals instead of timeouts.

    Issue #551: Added max_buffer_size parameter to prevent memory exhaustion.
    Issue #14211: also captures time-to-first-token via ``llm_shared.streaming``.

    Args:
        response: HTTP response object with streaming content
        provider: LLM provider name
        max_chunks: Maximum content-bearing chunks (thinking-only chunks do not count, #23416)
        max_buffer_size: Maximum buffer size in bytes (default 10MB)
        usage_sink: When given, filled with the token counts the final chunk reported (#22123)
        max_total_chunks: Bound on all chunks incl. thinking-only ones; None = unbounded (#23416)
        finish_sink: When given, filled with the final chunk's ``done_reason``

    Returns:
        Tuple of (accumulated_content, completed_successfully, time_to_first_token_seconds)
    """
    processor = StreamProcessorFactory.create_processor(provider, max_chunks)
    processor.start_time = asyncio.get_running_loop().time()
    stream_start = streaming.mark_stream_start()

    logger.info(
        "Starting %s stream processing (max_chunks: %s, max_buffer: %d MB)",
        provider,
        max_chunks,
        max_buffer_size // (1024 * 1024),
    )

    ttft_seconds: float | None = None
    try:
        content_parts, chunk_count, completion_signal, ttft_seconds = await _process_stream_loop(
            response, processor, max_chunks, max_buffer_size, stream_start, max_total_chunks
        )
    except Exception as e:
        completion_signal = StreamCompletionSignal.ERROR_CONDITION
        logger.error("Stream processing error: %s", e)
        content_parts = []
        chunk_count = 0

    accumulated_content = "".join(content_parts)
    processing_time = asyncio.get_running_loop().time() - processor.start_time
    completed_successfully = _determine_stream_completion(completion_signal)
    if usage_sink is not None and processor.usage:
        usage_sink.update(processor.usage)
    if finish_sink is not None and processor.done_reason:
        finish_sink["done_reason"] = processor.done_reason

    _log_stream_completion(
        chunk_count,
        len(accumulated_content),
        completed_successfully,
        completion_signal,
        processing_time,
    )
    if finish_sink is not None:
        finish_sink.update(_stopped_early(processor, completed_successfully))
    return accumulated_content, completed_successfully, ttft_seconds


async def iter_llm_stream(
    response,
    provider: str = "ollama",
    max_chunks: int = ModelConfig.DEFAULT_MAX_CHUNKS,
    max_buffer_size: int = 10 * 1024 * 1024,
    usage_sink: Dict[str, int] | None = None,
    max_total_chunks: int | None = None,
) -> AsyncIterator[str]:
    """Yield an LLM stream's text chunks as they arrive: ``process_llm_stream``'s incremental form (#23416).

    Same processor, same chunk loop, same caps as ``process_llm_stream`` (``max_chunks`` counts content chunks,
    ``max_total_chunks`` all of them). ``usage_sink`` is filled from the final chunk when the stream ends or
    is closed early. Raises ``RuntimeError`` when the stream is cut before any answer text, so no empty reply
    is taken for an answer, and after the yielded text when the provider reported an error (#24603).
    """
    processor = StreamProcessorFactory.create_processor(provider, max_chunks)
    state = _LoopState()
    stream_start = streaming.mark_stream_start()
    try:
        async for text in _iter_stream_content(
            response, processor, state, max_chunks, max_buffer_size, stream_start, max_total_chunks
        ):
            yield text
    finally:  # an early close (client gone) still records the usage seen so far
        if usage_sink is not None and processor.usage:
            usage_sink.update(processor.usage)
    if not _determine_stream_completion(state.signal):
        logger.warning("%s stream did not complete properly (signal=%s)", provider, state.signal)
        if not state.content_chunks:
            raise RuntimeError(NO_ANSWER_CONTENT)
        if processor.stream_error:
            raise RuntimeError(f"{PARTIAL_ANSWER_ERROR}: {processor.stream_error}")


async def process_stream_with_cancellation(
    response, cancellation_token, provider: str = "ollama", max_chunks: int = ModelConfig.DEFAULT_MAX_CHUNKS
) -> StreamProcessingResult:
    """
    Process stream with cancellation support.
    Combines natural completion detection with cancellation tokens.
    """

    start_time = asyncio.get_running_loop().time()

    try:
        # Check cancellation before starting
        if hasattr(cancellation_token, "raise_if_cancelled"):
            cancellation_token.raise_if_cancelled()

        # Process stream
        content, success, ttft_seconds = await process_llm_stream(response, provider, max_chunks)

        # Check cancellation after completion
        if hasattr(cancellation_token, "raise_if_cancelled"):
            cancellation_token.raise_if_cancelled()

        processing_time = asyncio.get_running_loop().time() - start_time

        return StreamProcessingResult(
            content=content,
            completed_successfully=success,
            completion_signal=(
                StreamCompletionSignal.DONE_CHUNK_RECEIVED if success else StreamCompletionSignal.ERROR_CONDITION
            ),
            total_chunks=0,  # Will be filled by processor
            processing_time=processing_time,
            # Issue #14211: carried through so a future caller can record TTFT
            # without re-deriving it from raw chunk timing.
            metadata={"provider": provider, "max_chunks": max_chunks, "time_to_first_token_seconds": ttft_seconds},
        )

    except Exception as e:
        processing_time = asyncio.get_running_loop().time() - start_time

        return StreamProcessingResult(
            content="",
            completed_successfully=False,
            completion_signal=StreamCompletionSignal.ERROR_CONDITION,
            total_chunks=0,
            processing_time=processing_time,
            metadata={"provider": provider, "error": "Internal server error"},
            error_message=str(e),
        )
