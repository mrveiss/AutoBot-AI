# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Ollama Provider - Handler for Ollama LLM requests with streaming support.

Extracted from llm_interface.py as part of Issue #381 god class refactoring.
Issue #551: Added proper async cancellation handling and timeout fixes.
"""

import asyncio
import os
import time
import traceback
import uuid
from contextlib import asynccontextmanager
from typing import AsyncGenerator, AsyncIterator

import aiohttp

from autobot_shared.chat_model_context import chat_context_options, chat_keep_alive_field
from autobot_shared.http_client import get_http_client
from autobot_shared.logging_manager import get_logger
from autobot_shared.ollama_urls import ollama_chat_url
from autobot_shared.ssot_config import get_ollama_url

from ..models import LLMRequest, LLMResponse, LLMSettings, ToolCall
from ..streaming import StreamingManager
from ..usage import ollama_usage
from .message_formatting import openai_function_tool_schemas
from .ollama_tools import model_supports_tools as _model_supports_tools

logger = get_logger(__name__)

_CALLER_FRAMES = 4


def _caller_chain() -> str:
    """The nearest awaiting frames outside ``llm_shared``: who started this request (#22254)."""
    frames = [f for f in traceback.extract_stack() if f"{os.sep}llm_shared{os.sep}" not in f.filename]
    return " <- ".join(
        f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in reversed(frames[-_CALLER_FRAMES:])
    )


def _apply_chat_fields(data: dict, request: LLMRequest, model: str) -> None:
    """The chat turn's num_gpu (#22257), top-level ``think`` (#22258) and ``keep_alive`` (#22809).

    The same for every chat caller.
    """
    if "num_gpu" in request.metadata:
        data["options"]["num_gpu"] = request.metadata["num_gpu"]
    if "think" in request.metadata:  # Ollama's top-level thinking switch, not an option
        data["think"] = request.metadata["think"]
    data.update(chat_keep_alive_field(model))


class OllamaRequestExecutor:
    """
    Ollama LLM Provider with streaming support and circuit breaker protection.

    Handles all Ollama-specific request formatting, streaming, and response parsing.
    """

    def __init__(
        self,
        settings: LLMSettings,
        streaming_manager: StreamingManager,
    ):
        """
        Initialize Ollama provider.

        Args:
            settings: LLM configuration settings
            streaming_manager: Manager for streaming state
        """
        self.settings = settings
        self.streaming_manager = streaming_manager
        self._http_client = get_http_client()
        self.ollama_host: str | None = None

    @asynccontextmanager
    async def _get_session(self) -> AsyncGenerator[aiohttp.ClientSession, None]:
        """Get HTTP session using singleton HTTPClient.

        Issue #12119: delegates to ``tracked_session()`` so hot LLM streaming
        requests count as in-flight and a concurrent pool resize cannot close
        the shared session mid-stream.
        """
        async with self._http_client.tracked_session() as session:
            yield session

    def get_host_from_env(self) -> str:
        """
        Get Ollama host URL from SSOT config (same path as individual agents).

        Returns:
            Ollama host URL
        """
        host_url = get_ollama_url()
        logger.debug("[REQUEST] Using Ollama URL from config: %s", host_url)
        return host_url

    def _request_options(self, request: LLMRequest, model: str) -> dict:
        """Sampling and window options: the chat model's ``num_ctx`` / ``num_gpu`` (#21878), a caller's own wins."""
        options = {
            "seed": 42,
            "temperature": request.temperature,  # Ollama /api/chat reads it from options only
            "top_k": self.settings.top_k,
            "top_p": self.settings.top_p if request.top_p is None else request.top_p,  # a supplied one wins (#23428)
            "repeat_penalty": self.settings.repeat_penalty,
            "num_ctx": self.settings.num_ctx,
        }
        options.update(chat_context_options(model))
        if "num_ctx" in request.metadata:
            options["num_ctx"] = request.metadata["num_ctx"]
        if request.max_tokens_explicit and request.max_tokens:  # a caller's own cap only (#23416)
            options["num_predict"] = request.max_tokens
        return options

    def build_request_data(self, request: LLMRequest, model: str, use_streaming: bool) -> dict:
        """
        Build Ollama API request data dictionary.

        Args:
            request: LLM request object
            model: Model name to use
            use_streaming: Whether to enable streaming

        Returns:
            Request data dictionary
        """
        # A streamed reply cannot carry tool_call chunks (stream_response drops them), so a stream sends no tools
        tools_will_be_sent = bool(request.tools) and _model_supports_tools(model) and not use_streaming
        data: dict = {
            "model": model,
            "messages": request.messages,
            "stream": use_streaming,
            # Ollama rejects format=json when tools are active (#7911)
            "format": "json" if (request.structured_output and not tools_will_be_sent) else "",
            "options": self._request_options(request, model),
        }
        _apply_chat_fields(data, request, model)
        if tools_will_be_sent:
            data["tools"] = openai_function_tool_schemas(request.tools or [])
            if request.tool_choice:
                data["tool_choice"] = request.tool_choice
        return data

    def extract_content(self, response: dict) -> str:
        """
        Safely extract content from Ollama response.

        Args:
            response: Response dictionary from Ollama

        Returns:
            Extracted content string
        """
        if "message" in response and isinstance(response["message"], dict):
            return response["message"].get("content", "")
        elif "response" in response:  # Alternative Ollama format
            return response.get("response", "")
        else:
            logger.warning("Unexpected response structure: %s", response)
            return str(response)

    def extract_tool_calls(self, response: dict) -> list[ToolCall]:
        """
        Extract tool calls from Ollama response message.

        Args:
            response: Response dictionary from Ollama

        Returns:
            List of ToolCall objects, empty if none present
        """
        msg = response.get("message", {})
        raw_calls = msg.get("tool_calls") if isinstance(msg, dict) else None
        if not raw_calls:
            return []
        result = []
        for tc in raw_calls:
            fn = tc.get("function", {}) if isinstance(tc, dict) else {}
            result.append(
                ToolCall(
                    id=tc.get("id") or str(uuid.uuid4()),
                    name=fn.get("name", ""),
                    arguments=fn.get("arguments", {}),
                )
            )
        return result

    def build_response(
        self,
        content: str,
        response: dict,
        model: str,
        processing_time: float,
        request_id: str,
        fallback_used: bool = False,
        tool_calls: list[ToolCall] | None = None,
        error: str | None = None,
    ) -> LLMResponse:
        """
        Build LLMResponse from extracted content.

        Args:
            content: Extracted content string
            response: Original response dictionary
            model: Model name
            processing_time: Time taken to process
            request_id: Request identifier
            fallback_used: Whether fallback was used
            tool_calls: Optional list of ToolCall objects
            error: Failure the caller must see instead of the content (#23416)

        Returns:
            LLMResponse object
        """
        return LLMResponse(
            content=content,
            model=response.get("model", model),
            provider="ollama",
            processing_time=processing_time,
            request_id=request_id,
            metadata=response.get("stats", {}),
            usage=response.get("usage") or ollama_usage(response) or {},  # #22123: a non-streamed body's own counts
            fallback_used=fallback_used,
            tool_calls=tool_calls,
            error=error,
            # Issue #14211: populated by _process_stream_response for streamed
            # replies so the TTFT Prometheus histogram receives real samples.
            time_to_first_token_seconds=response.get("time_to_first_token_seconds"),
        )

    def build_error_response(self, model: str, error: Exception) -> dict:
        """
        Build error response dict for streaming failures.

        Args:
            model: Model name
            error: Exception that occurred

        Returns:
            Error response dictionary
        """
        return {
            "message": {
                "role": "assistant",
                "content": f"Streaming error occurred: {str(error)}",
            },
            "model": model,
            "error": str(error),
        }

    def _build_span_attributes(self, model: str, use_streaming: bool, request: LLMRequest) -> dict:
        """
        Build span attributes for OpenTelemetry tracing. Issue #620.

        Args:
            model: Model name
            use_streaming: Whether streaming is enabled
            request: LLM request object

        Returns:
            Dict of span attributes
        """
        return {
            "llm.provider": "ollama",
            "llm.model": model,
            "llm.streaming": use_streaming,
            "llm.request_id": request.request_id,
            "llm.temperature": request.temperature,
            "llm.prompt_messages": len(request.messages),
        }

    async def _execute_request(
        self,
        url: str,
        headers: dict,
        data: dict,
        request_id: str,
        model: str,
        use_streaming: bool,
    ) -> dict:
        """
        Execute LLM request and validate response type. Issue #620.

        Args:
            url: API URL
            headers: Request headers
            data: Request data
            request_id: Request identifier
            model: Model name
            use_streaming: Whether streaming is enabled

        Returns:
            Response dictionary
        """
        if use_streaming:
            response = await self.stream_response(url, headers, data, request_id, model)
            self.streaming_manager.record_success(model)
        else:
            response = await self.non_streaming_request(url, headers, data, request_id)

        if not isinstance(response, dict):
            logger.error(f"Streaming response is not a dict: {type(response)} - {response}")
            response = {"message": {"content": str(response)}, "model": model}

        return response

    def _handle_streaming_error(
        self,
        span,
        model: str,
        start_time: float,
        request_id: str,
        error: Exception,
    ) -> LLMResponse:
        """
        Handle streaming failure and build error response. Issue #620.

        Args:
            span: OpenTelemetry span
            model: Model name
            start_time: Request start time
            request_id: Request identifier
            error: Exception that occurred

        Returns:
            LLMResponse with error information
        """
        self.streaming_manager.record_failure(model)
        logger.error("Streaming REQUIRED but failed for %s: %s", model, error)
        processing_time = time.time() - start_time

        response = self.build_error_response(model, error)
        content = self.extract_content(response)

        return self.build_response(
            content,
            response,
            model,
            processing_time,
            request_id,
            fallback_used=True,
            error=str(error),  # callers read ``.error`` first; the text is not an answer (#23416)
        )

    def _create_streaming_timeout(self) -> aiohttp.ClientTimeout:
        """
        Issue #665: Extracted from stream_response to reduce function length.

        Create timeout configuration for streaming requests.
        Issue #551: sock_read=None allows streaming to complete naturally.

        Returns:
            aiohttp.ClientTimeout configured for streaming
        """
        return aiohttp.ClientTimeout(
            total=None,  # No total timeout for streaming
            connect=5.0,  # Quick connection timeout
            sock_read=None,  # CRITICAL: Let streaming complete naturally
            sock_connect=5.0,
        )

    async def _process_stream_response(self, response: aiohttp.ClientResponse, request_id: str) -> dict:
        """
        Issue #665: Extracted from stream_response to reduce function length.

        Process the streaming response and return accumulated content.

        Args:
            response: aiohttp response object
            request_id: Request identifier

        Returns:
            Response dictionary with accumulated content
        """
        from utils.async_stream_processor import NO_ANSWER_CONTENT, process_llm_stream

        usage: dict = {}  # the final chunk's token counts (#22123)
        accumulated_content, completed_successfully, ttft_seconds = await process_llm_stream(
            response,
            provider="ollama",
            max_chunks=self.settings.max_chunks,
            max_total_chunks=self.settings.max_total_chunks,
            max_buffer_size=10 * 1024 * 1024,  # 10MB protection
            usage_sink=usage,
        )

        if not completed_successfully:
            logger.warning(f"[{request_id}] Stream did not complete properly")
            if not accumulated_content:
                # A thinking model cut by a chunk cap before any answer token must fail, never store "" (#23416)
                logger.error("[%s] Stream ended with no answer content (chunk cap or provider error)", request_id)
                raise RuntimeError(NO_ANSWER_CONTENT)

        logger.info(f"[{request_id}] Stream processing completed: " f"{len(accumulated_content)} chars")

        # NOTE: Streaming mode accumulates only text content. tool_calls chunks
        # from Ollama's streaming protocol are not captured here — use non-streaming
        # mode when tool_calls extraction is required. Tracked in GH#7911.
        return {
            "message": {"role": "assistant", "content": accumulated_content},
            "done": True,
            "completed_successfully": completed_successfully,
            "usage": usage,
            # Issue #14211: feeds the autobot_llm_time_to_first_token_seconds histogram.
            "time_to_first_token_seconds": ttft_seconds,
        }

    @asynccontextmanager
    async def _open_stream(self, url: str, headers: dict, data: dict) -> AsyncGenerator[aiohttp.ClientResponse, None]:
        """POST ``data`` and hold the streamed 200 response open; any other status raises (the one stream open)."""
        async with self._get_session() as session:
            timeout = self._create_streaming_timeout()
            async with session.post(url, headers=headers, json=data, timeout=timeout) as response:
                if response.status != 200:
                    raise aiohttp.ClientError(f"HTTP {response.status}: {await response.text()}")
                yield response

    async def stream_text(self, request: LLMRequest, model: str) -> AsyncIterator[str]:
        """A chat turn's text chunks as they arrive (#23416): ``build_request_data`` + ``iter_llm_stream``.

        The one streaming request path: the payload ``chat_completion`` sends (num_ctx, think, keep_alive,
        num_gpu) and the chunk loop and caps ``stream_response`` uses. ``request.usage_sink`` receives the final
        chunk's token counts and the ``model`` that answered.
        """
        from utils.async_stream_processor import iter_llm_stream

        data = self.build_request_data(request, model, use_streaming=True)
        if request.usage_sink is not None:
            request.usage_sink["model"] = model
        url = ollama_chat_url(self.ollama_host or self.get_host_from_env())
        async with self._open_stream(url, {"Content-Type": "application/json"}, data) as response:
            async for text in iter_llm_stream(
                response,
                provider="ollama",
                max_chunks=self.settings.max_chunks,
                max_total_chunks=self.settings.max_total_chunks,
                usage_sink=request.usage_sink,
            ):
                yield text

    async def stream_response(
        self,
        url: str,
        headers: dict,
        data: dict,
        request_id: str,
        model: str,
    ) -> dict:
        """
        Stream Ollama response with comprehensive timeout protection.

        Issue #551: Fixed from archived llm_interface_fixed.py
        Issue #665: Refactored to use helper methods for reduced complexity.

        Args:
            url: Ollama API URL
            headers: Request headers
            data: Request data
            request_id: Request identifier
            model: Model name

        Returns:
            Response dictionary with accumulated content
        """
        start_time = time.time()
        caller = _caller_chain()
        logger.info("[%s] Starting protected streaming for model %s (started by %s)", request_id, model, caller)

        try:
            async with self._open_stream(url, headers, data) as response:
                return await self._process_stream_response(response, request_id)
        except asyncio.CancelledError:
            duration = time.time() - start_time
            task = asyncio.current_task()
            logger.info(
                "[%s] Stream cancelled after %.2fs: task=%s started by %s (the cancelling side is the task's "
                "owner, not necessarily a user)",
                request_id,
                duration,
                task.get_name() if task else "?",
                caller,
            )
            raise
        except Exception as e:
            duration = time.time() - start_time
            logger.error("[%s] Stream error after %.2fs: %s", request_id, duration, e)
            raise

    async def non_streaming_request(
        self,
        url: str,
        headers: dict,
        data: dict,
        request_id: str,
    ) -> dict:
        """
        Non-streaming Ollama request as fallback.

        Args:
            url: Ollama API URL
            headers: Request headers
            data: Request data
            request_id: Request identifier

        Returns:
            Response dictionary
        """
        data_copy = data.copy()
        data_copy["stream"] = False

        logger.info("[%s] Using non-streaming request", request_id)

        async with self._get_session() as session:
            timeout = aiohttp.ClientTimeout(total=30.0)
            async with session.post(url, headers=headers, json=data_copy, timeout=timeout) as response:
                if response.status != 200:
                    raise aiohttp.ClientError(f"HTTP {response.status}: {await response.text()}")

                result = await response.json()
                return result

    def _prepare_chat_request(self, request: LLMRequest) -> tuple:
        """
        Prepare chat completion request parameters. Issue #620.

        Args:
            request: LLM request object

        Returns:
            Tuple of (url, headers, model, use_streaming, data, span_attrs)
        """
        url = ollama_chat_url(self.ollama_host or self.get_host_from_env())  # the provider's base_url wins (#23416)
        headers = {"Content-Type": "application/json"}

        model = request.model_name
        if not model:  # resolved by OllamaProvider._model_for, the one resolver (#23502)
            raise ValueError("OllamaRequestExecutor needs a resolved model_name on the request")
        use_streaming = self.streaming_manager.should_use_streaming(model)
        # Streaming discards tool_call chunks; force non-streaming when tools active
        if request.tools and _model_supports_tools(model):
            use_streaming = False
        data = self.build_request_data(request, model, use_streaming)
        span_attrs = self._build_span_attributes(model, use_streaming, request)

        return url, headers, model, use_streaming, data, span_attrs

    # GH#11488: the "ollama_service" breaker decorator moved to the BaseProvider._guarded_completion seam
    # (sole production caller is ollama_provider.py) — decorating here too double-counted every failure.
    #
    # Issue #14211: observer notification (notify_response/notify_error) also moved out of this delegate for
    # the same reason — BaseProvider.chat_completion (the sole production caller, via ollama_provider.py)
    # already notifies once per attempt. Notifying again here double-counted every LLM provider metric
    # (requests_total, tokens_total, in-flight gauge, ...) for every Ollama call.
    async def chat_completion(self, request: LLMRequest) -> LLMResponse:
        """
        Enhanced Ollama chat completion with improved streaming.

        Issue #620: Refactored to use helper methods for reduced complexity.

        Args:
            request: LLM request object

        Returns:
            LLMResponse object
        """
        (
            url,
            headers,
            model,
            use_streaming,
            data,
            _span_attrs,
        ) = self._prepare_chat_request(request)

        start_time = time.time()
        try:
            response = await self._execute_request(url, headers, data, request.request_id, model, use_streaming)
            processing_time = time.time() - start_time
            content = self.extract_content(response)
            tool_calls = self.extract_tool_calls(response)
            return self.build_response(
                content, response, model, processing_time, request.request_id, tool_calls=tool_calls
            )

        except Exception as e:
            if use_streaming:
                return self._handle_streaming_error(None, model, start_time, request.request_id, e)
            raise e


__all__ = [
    "OllamaRequestExecutor",
]
