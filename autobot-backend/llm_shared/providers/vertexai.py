# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Google Cloud Vertex AI provider for the multi-provider LLM layer (GH#9009).

Supports Gemini models (2.5 Pro/Flash, 2.0 Flash, 1.5 Pro/Flash) and Claude
models (3.x/4.x) routed through the Vertex AI endpoint.

Auth (in priority order):
  1. The service-account JSON in the secrets vault under ``VERTEX_AI_SERVICE_ACCOUNT_JSON``, resolved on use
     (#23464); config and env are only a migration source via the human-approved env-keys import
  2. Application Default Credentials (ADC) — used only when the vault holds no value (an invalid one is refused
     as not configured); set ``GOOGLE_APPLICATION_CREDENTIALS`` or run ``gcloud auth application-default login``

Config keys (all optional with sensible defaults):
  - ``project``               — GCP project ID (falls back to ``VERTEX_AI_PROJECT``)
  - ``location``              — Region, e.g. ``us-central1`` (falls back to ``VERTEX_AI_LOCATION``)
  - ``default_model``         — Model used when request carries none

Streaming: fully supported for both Gemini and Claude on Vertex.
Cost tracking: uses the ``vertexai`` pricing source (GH#9009).
"""

from __future__ import annotations

import asyncio
import base64
import logging
import threading
import time
from typing import Any, AsyncIterator, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.message_content import content_text, flat_parts, image_data, is_image_part
from autobot_shared.ssot_claude_models import CLAUDE_VERTEX_IDS
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import (
    GOOGLE_GEMINI15_FLASH,
    GOOGLE_GEMINI15_PRO,
    GOOGLE_GEMINI20_FLASH,
    GOOGLE_GEMINI25_FLASH,
    GOOGLE_GEMINI25_PRO,
)
from autobot_shared.ssot_hosted_models import hosted_default_model
from llm_shared.models import LLMRequest, LLMResponse, ToolCall
from llm_shared.types import ProviderType
from services.provider_key_vault import resolve_provider_key
from services.provider_service_account import service_account_info
from services.vault_bound_key import SCOPED_CREDENTIALS_KEY

from ..base_provider import BaseProvider
from .anthropic import _route_sampling_kwargs
from .anthropic_format import split_system_and_chat
from .cache_utils import sorted_for_cache

logger = get_logger(__name__)

_DEFAULT_LOCATION = "us-central1"
_SA_JSON_NAME = "VERTEX_AI_SERVICE_ACCOUNT_JSON"  # vault name, #23464  # pragma: allowlist secret  # nosec B105
_CLOUD_SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
_NOT_CONFIGURED_MSG = "Vertex AI: vault value %s is not a service-account JSON object; not configured"
_DEFAULT_MODEL = hosted_default_model("vertexai")  # #15501

# Models routed through AnthropicVertex instead of the vertexai SDK.
_CLAUDE_MODEL_PREFIXES = ("claude-",)

_VERTEX_GEMINI_MODELS = [
    GOOGLE_GEMINI25_PRO,
    GOOGLE_GEMINI25_FLASH,
    GOOGLE_GEMINI20_FLASH,
    GOOGLE_GEMINI15_PRO,
    GOOGLE_GEMINI15_FLASH,
]

_VERTEX_CLAUDE_MODELS = list(CLAUDE_VERTEX_IDS.values())  # #22309: declared once in ssot_claude_models

VERTEX_MODELS = _VERTEX_GEMINI_MODELS + _VERTEX_CLAUDE_MODELS


def _is_claude_model(model: str) -> bool:
    return any(model.startswith(p) for p in _CLAUDE_MODEL_PREFIXES)


class VertexAIProvider(BaseProvider):
    """
    Google Cloud Vertex AI provider.

    Routes Gemini models through the ``google-cloud-aiplatform`` (``vertexai``)
    SDK and Claude models through the ``anthropic`` SDK's ``AnthropicVertex``
    client.  Both clients are lazily initialized on first use.

    Requires:
      - ``pip install google-cloud-aiplatform`` (for Gemini)
      - ``pip install anthropic[vertex]`` (for Claude on Vertex)
    """

    provider_name = ProviderType.VERTEX_AI.value
    image_input = True  # as an inline part (Gemini) or an image block (Claude)

    def __init__(self, settings: Dict[str, Any] | None = None) -> None:
        super().__init__(settings)
        self._refuse_a_run_built_provider()
        self._project: str | None = None
        self._location: str | None = None
        self._credentials = None  # google.auth credentials object
        self._vertexai_initialized = False
        self._anthropic_vertex_client = None
        self._sdk_holds_credentials = False  # the SDK initializer keeps the last credentials it was given
        self._credentials_source = ""  # the vaulted JSON the credentials were built from; "" is ADC
        self._lock = threading.Lock()  # guards credentials, their source and the two SDK clients (#23464)

    # ------------------------------------------------------------------
    # Config resolution
    # ------------------------------------------------------------------

    def _resolve_project(self) -> str:
        if self._project:
            return self._project
        self._project = self._get_setting("project") or config.vertex_ai_project or ""
        return self._project

    def _resolve_location(self) -> str:
        if self._location:
            return self._location
        self._location = self._get_setting("location") or config.vertex_ai_location or _DEFAULT_LOCATION
        return self._location

    def endpoint_identity(self) -> str:
        """Vertex has no base URL: the location and project pick the endpoint (#23834)."""
        return f"{self._resolve_location()} {self._resolve_project()}"

    def _sync_credentials(self) -> None:
        """Rebuild credentials when the vaulted JSON changed; call with ``self._lock`` held (#23464).

        The key is resolved on every call, so a rotation handled by this worker applies at once; other
        workers keep their hydrated value until restart (#22628). The credentials and the value they came from
        are published together, so no reader sees one without the other. A value that cannot be built into
        credentials publishes None (not configured): a failed rotation never keeps serving the old key.
        ``VaultKeyUnavailableError`` propagates on purpose: callers run this via ``to_thread`` and surface it.
        """
        sa_json = resolve_provider_key(_SA_JSON_NAME, "")
        if sa_json == self._credentials_source:
            return
        credentials = self._build_credentials(sa_json)
        self._credentials, self._credentials_source = credentials, sa_json
        self._vertexai_initialized = False  # the SDK and the Claude client hold the old credentials
        self._anthropic_vertex_client = None

    def _refuse_a_run_built_provider(self) -> None:
        """A run's settings carry no Google credentials, and the server's are not lent to it (#22652)."""
        if self.settings.get(SCOPED_CREDENTIALS_KEY):
            raise ValueError("Vertex AI cannot be used with a run's own settings: it takes no credentials from them")

    def _require_configured(self) -> None:
        """Refuse to serve when the vaulted value is set but unusable; call with ``self._lock`` held (#23464).

        A rotated-out or invalid key must stop working: never fall back to old or ambient credentials for it.
        """
        if self._credentials is None and self._credentials_source:
            raise ValueError(
                f"Vertex AI is not configured: vault value {_SA_JSON_NAME} is not a usable service account"
            )

    @staticmethod
    def _build_credentials(sa_json: str):
        """Credentials from *sa_json*, or None when unset or unusable (name-only log, never raises)."""
        if not sa_json:
            return None  # ADC path
        info = service_account_info(sa_json)
        if info is None:
            log_once(logger, logging.ERROR, f"invalid:{_SA_JSON_NAME}", _NOT_CONFIGURED_MSG, _SA_JSON_NAME)
            return None
        from google.oauth2 import service_account  # type: ignore[import]

        try:
            return service_account.Credentials.from_service_account_info(info, scopes=_CLOUD_SCOPES)
        except Exception as exc:  # the message may quote credential fields: report the type only
            logger.error("Vertex AI: vault value %s rejected (%s); not configured", _SA_JSON_NAME, type(exc).__name__)
            return None

    # ------------------------------------------------------------------
    # Client initialization
    # ------------------------------------------------------------------

    def _ensure_vertexai(self) -> None:
        """Initialize the vertexai SDK; re-initialize when the vaulted credentials changed (thread-safe)."""
        try:
            import vertexai  # type: ignore[import]
        except ImportError as exc:
            raise ImportError(
                "google-cloud-aiplatform not installed. Run: pip install google-cloud-aiplatform"
            ) from exc

        with self._lock:
            self._sync_credentials()
            self._require_configured()
            if self._vertexai_initialized:
                return
            kwargs = self._vertexai_init_kwargs()
            vertexai.init(**kwargs)
            self._sdk_holds_credentials = "credentials" in kwargs
            self._vertexai_initialized = True
            logger.debug(
                "Vertex AI SDK initialized (project=%s, location=%s)", kwargs.get("project"), kwargs.get("location")
            )

    def _vertexai_init_kwargs(self) -> Dict[str, Any]:
        """The ``vertexai.init`` arguments for the current credentials; call with ``self._lock`` held."""
        pairs = (("project", self._resolve_project()), ("location", self._resolve_location()))
        kwargs: Dict[str, Any] = {k: v for k, v in pairs if v}
        if self._credentials is not None:
            kwargs["credentials"] = self._credentials
        elif self._sdk_holds_credentials:
            # The SDK keeps its previous credentials when none are passed: replace them with fresh ADC.
            import google.auth  # type: ignore[import]

            kwargs["credentials"] = google.auth.default(scopes=_CLOUD_SCOPES)[0]
        return kwargs

    def _ensure_anthropic_vertex_client(self):
        """The AnthropicVertex client for Claude calls, rebuilt when the vaulted credentials changed."""
        try:
            from anthropic import AsyncAnthropicVertex  # type: ignore[import]
        except ImportError as exc:
            raise ImportError("anthropic[vertex] not installed. Run: pip install 'anthropic[vertex]'") from exc

        with self._lock:
            self._sync_credentials()
            self._require_configured()
            if self._anthropic_vertex_client is not None:
                return self._anthropic_vertex_client
            project = self._resolve_project()
            if not project:
                raise ValueError(
                    "VERTEX_AI_PROJECT must be set to use Claude on Vertex AI. "
                    "Set vertex_ai_project in provider settings or VERTEX_AI_PROJECT env var."
                )
            self._anthropic_vertex_client = AsyncAnthropicVertex(
                project_id=project, region=self._resolve_location(), credentials=self._credentials
            )
            return self._anthropic_vertex_client

    # ------------------------------------------------------------------
    # Gemini completion helpers
    # ------------------------------------------------------------------

    def _build_gemini_contents(self, messages: list) -> tuple[str, list]:
        """Split messages into system instruction + Gemini contents list."""
        from vertexai.generative_models import Content, Part  # type: ignore[import]

        system_parts: list[str] = []
        contents: list[Content] = []

        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "system":
                system_parts.append(content_text(content))
            else:
                gemini_role = "model" if role == "assistant" else "user"
                contents.append(Content(role=gemini_role, parts=self._gemini_parts(Part, content)))

        return "\n".join(system_parts), contents

    @staticmethod
    def _gemini_parts(part_cls: Any, content: Any) -> list:
        """One message's Gemini parts: its text, and each image as inline data, also one inside a tool result."""
        if not isinstance(content, list):
            return [part_cls.from_text(content)]
        parts = []
        for part in flat_parts(content):
            if is_image_part(part):
                media_type, data = image_data(part)
                parts.append(part_cls.from_data(data=base64.b64decode(data), mime_type=media_type))
            else:
                parts.append(part_cls.from_text(content_text([part])))
        return parts

    @staticmethod
    def _gemini_sdk() -> tuple[Any, Any]:
        """The lazily imported ``(GenerationConfig, GenerativeModel)``; raises ImportError without the SDK."""
        from vertexai.generative_models import GenerationConfig, GenerativeModel  # type: ignore[import]

        return GenerationConfig, GenerativeModel

    async def _prepare_gemini_call(self, sdk: tuple[Any, Any], request: LLMRequest, model_name: str) -> tuple:
        """The ``(model, contents, generation_config)`` of one Gemini call, streaming or not."""
        generation_config_cls, model_cls = sdk
        await asyncio.to_thread(self._ensure_vertexai)
        system_instruction, contents = self._build_gemini_contents(request.messages)

        gen_config = generation_config_cls(
            max_output_tokens=request.max_tokens or 8192,
            temperature=request.temperature,
        )

        model_kwargs: Dict[str, Any] = {}
        if system_instruction:
            model_kwargs["system_instruction"] = system_instruction

        return model_cls(model_name, **model_kwargs), contents, gen_config

    async def _gemini_chat_completion(self, request: LLMRequest) -> LLMResponse:
        """Non-streaming Gemini completion via vertexai SDK."""
        model_name = request.model_name or self._get_setting("default_model", _DEFAULT_MODEL)
        sdk = self._gemini_sdk()  # outside the try: a missing SDK raises
        start = time.time()
        try:
            model, contents, gen_config = await self._prepare_gemini_call(sdk, request, model_name)
            response = await model.generate_content_async(
                contents,
                generation_config=gen_config,
            )

            content = response.text
            usage_meta = response.usage_metadata
            prompt_tokens = getattr(usage_meta, "prompt_token_count", 0) or 0
            output_tokens = getattr(usage_meta, "candidates_token_count", 0) or 0
            total_tokens = prompt_tokens + output_tokens

            return LLMResponse(
                content=content,
                model=model_name,
                provider=self.provider_name,
                processing_time=time.time() - start,
                request_id=request.request_id,
                usage={
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": output_tokens,
                    "total_tokens": total_tokens,
                },
                provider_metadata=self._build_provider_metadata(
                    model_api_name=model_name,
                    api_kwargs_applied=sorted_for_cache({"model": model_name}),
                    total_tokens=total_tokens,
                ),
            )
        except Exception as exc:
            self._total_errors += 1
            logger.error("VertexAI Gemini chat_completion error: %s", exc)
            return LLMResponse(
                content="",
                model=model_name,
                provider=self.provider_name,
                processing_time=time.time() - start,
                request_id=request.request_id,
                error=str(exc),
            )

    async def _gemini_stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
        """Streaming Gemini completion via vertexai SDK."""
        model_name = request.model_name or self._get_setting("default_model", _DEFAULT_MODEL)
        model, contents, gen_config = await self._prepare_gemini_call(self._gemini_sdk(), request, model_name)
        async for chunk in await model.generate_content_async(
            contents,
            generation_config=gen_config,
            stream=True,
        ):
            if chunk.text:
                yield chunk.text

    # ------------------------------------------------------------------
    # Claude-on-Vertex completion helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_claude_blocks(blocks: Any) -> tuple[str, List[ToolCall]]:
        """Concatenate the text blocks and collect the tool_use blocks of a Claude response."""
        content = ""
        tool_calls: List[ToolCall] = []
        for block in blocks:
            block_type = getattr(block, "type", None)
            if block_type == "text":
                content += getattr(block, "text", "")
            elif block_type == "tool_use":
                tool_calls.append(
                    ToolCall(
                        id=block.id,
                        name=block.name,
                        arguments=block.input if isinstance(block.input, dict) else {},
                    )
                )
        return content, tool_calls

    @staticmethod
    def _claude_call_kwargs(request: LLMRequest, model_name: str) -> Dict[str, Any]:
        """The one Claude-on-Vertex request body, for create() and stream() alike (#23416: no second builder)."""
        system_content, chat_messages = split_system_and_chat(request.messages)
        kwargs: Dict[str, Any] = {
            "model": model_name,
            "max_tokens": request.max_tokens or 4096,
            "messages": chat_messages,
            "temperature": request.temperature,
        }
        if system_content:
            kwargs["system"] = system_content
        api_kwargs: Dict[str, Any] = request.metadata.get("api_kwargs") or {}
        for key, value in api_kwargs.items():
            if key not in {"preserve_reasoning", "extra_headers", "betas"}:
                kwargs[key] = value
        # #15016: anthropic>=1.0 dropped temperature/top_p/top_k from messages.create()/stream(); extra_body instead.
        return sorted_for_cache(_route_sampling_kwargs(kwargs))

    async def _claude_chat_completion(self, request: LLMRequest) -> LLMResponse:
        """Non-streaming Claude-on-Vertex completion via AnthropicVertex."""
        model_name = request.model_name or self._get_setting("default_model", _DEFAULT_MODEL)
        start = time.time()
        try:
            client = await asyncio.to_thread(self._ensure_anthropic_vertex_client)
            call_kwargs = self._claude_call_kwargs(request, model_name)
            response = await client.messages.create(**call_kwargs)

            content, tool_calls = self._parse_claude_blocks(response.content)

            total_tokens = response.usage.input_tokens + response.usage.output_tokens
            finish_reason = "tool_calls" if tool_calls else response.stop_reason

            return LLMResponse(
                content=content,
                model=response.model,
                provider=self.provider_name,
                processing_time=time.time() - start,
                request_id=request.request_id,
                finish_reason=finish_reason,
                usage={
                    "prompt_tokens": response.usage.input_tokens,
                    "completion_tokens": response.usage.output_tokens,
                    "total_tokens": total_tokens,
                },
                tool_calls=tool_calls or None,
                provider_metadata=self._build_provider_metadata(
                    model_api_name=response.model,
                    api_kwargs_applied=call_kwargs,
                    total_tokens=total_tokens,
                ),
            )
        except Exception as exc:
            self._total_errors += 1
            logger.error("VertexAI Claude chat_completion error: %s", exc)
            return LLMResponse(
                content="",
                model=model_name,
                provider=self.provider_name,
                processing_time=time.time() - start,
                request_id=request.request_id,
                error=str(exc),
            )

    async def _claude_stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
        """Streaming Claude-on-Vertex completion via AnthropicVertex."""
        model_name = request.model_name or self._get_setting("default_model", _DEFAULT_MODEL)
        client = await asyncio.to_thread(self._ensure_anthropic_vertex_client)
        async with client.messages.stream(**self._claude_call_kwargs(request, model_name)) as stream:
            async for text in stream.text_stream:
                yield text

    # ------------------------------------------------------------------
    # BaseProvider interface
    # ------------------------------------------------------------------

    async def _chat_completion_impl(self, request: LLMRequest) -> LLMResponse:
        self._total_requests += 1
        model = request.model_name or self._get_setting("default_model", _DEFAULT_MODEL)
        if _is_claude_model(model):
            return await self._claude_chat_completion(request)
        return await self._gemini_chat_completion(request)

    async def stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
        self._total_requests += 1
        model = request.model_name or self._get_setting("default_model", _DEFAULT_MODEL)
        try:
            if _is_claude_model(model):
                async for chunk in self._claude_stream_completion(request):
                    yield chunk
            else:
                async for chunk in self._gemini_stream_completion(request):
                    yield chunk
        except Exception as exc:
            self._total_errors += 1
            logger.error("VertexAI stream_completion error: %s", exc)
            raise

    async def is_available(self) -> bool:
        """Return True when the vertexai SDK can be imported and a project is configured."""
        try:
            import vertexai  # type: ignore[import]  # noqa: F401
        except ImportError:
            return False
        project = self._resolve_project()
        if not project:
            logger.debug("VERTEX_AI_PROJECT not set — VertexAI provider unavailable")
            return False
        return True

    async def list_models(self) -> List[str]:
        return list(VERTEX_MODELS)


__all__ = [
    "VertexAIProvider",
    "VERTEX_MODELS",
    "_VERTEX_GEMINI_MODELS",
    "_VERTEX_CLAUDE_MODELS",
]
