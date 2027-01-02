# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Ollama response parsing and building, split out of ``ollama.py`` (#23502).

``OllamaRequestExecutor`` inherits these, so ``executor.extract_content`` and the rest keep their
call and patch path.
"""

import uuid

from autobot_shared.category_defaults import CategoryDefaults
from autobot_shared.logging_manager import get_logger

from ..models import LLMResponse, ToolCall
from ..usage import ollama_usage

logger = get_logger(__name__)


class OllamaResponseMixin:
    """Turns an Ollama reply into content, tool calls and an ``LLMResponse``."""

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
            finish_reason=response.get("done_reason") or "stop",  # "length": cut by num_predict
            metadata=response.get("stats", {}),
            usage=response.get("usage") or ollama_usage(response) or {},  # #22123: a non-streamed body's own counts
            fallback_used=fallback_used,
            tool_calls=tool_calls,
            error=error or response.get("error"),  # an error inside the stream, after some text (#24603)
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
                "role": CategoryDefaults.ROLE_ASSISTANT,
                "content": f"Streaming error occurred: {str(error)}",
            },
            "model": model,
            "error": str(error),
        }
