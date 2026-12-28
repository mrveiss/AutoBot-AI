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

Every request goes out through a client that holds its own project, location and credentials (#23875):
``vertexai.init`` and ``vertexai.generative_models`` are not used, because they keep these for the whole process.

Streaming: fully supported for both Gemini and Claude on Vertex.
Cost tracking: uses the ``vertexai`` pricing source (GH#9009).
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from typing import Any, AsyncIterator, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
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

_API_HOST = "aiplatform.googleapis.com"
_MULTI_REGIONS = frozenset({"us", "eu"})  # served on their own hosts, not on "<region>-aiplatform..."
_RESOURCE_LOCATION = re.compile(r"projects/[^/]+/locations/([A-Za-z0-9-]+)/")

# Candidate.FinishReason values of the SDK that end an answer normally (the SDK is imported on use only).
_FINISH_STOP = 1
_FINISH_MAX_TOKENS = 2

# Models routed through AnthropicVertex instead of the Google SDK.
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


def _gemini_endpoint(model_path: str) -> str:
    """The host that serves *model_path*, a full ``projects/.../locations/...`` resource name."""
    match = _RESOURCE_LOCATION.match(model_path)
    if match is None:  # the location becomes part of a host name that gets the credentials
        raise ValueError("Vertex AI: the model or location does not form a valid resource name")
    location = match.group(1).lower()
    if location == "global":
        return _API_HOST
    if location in _MULTI_REGIONS:
        return f"aiplatform.{location}.rep.googleapis.com"
    return f"{location}-{_API_HOST}"


def _enum_name(value: Any) -> str:
    """The name of an SDK enum value; its number when the installed SDK does not know it, "none" when absent."""
    return "none" if value is None else str(getattr(value, "name", value))


def _block_reason(response: Any) -> Any:
    """Why the prompt was refused; falsy when it was not."""
    return getattr(response.prompt_feedback, "block_reason", None)


def _gemini_text(response: Any) -> str:
    """The text of a Gemini answer or stream chunk; ValueError naming the reasons when it holds none."""
    candidates = response.candidates
    parts = candidates[0].content.parts if len(candidates) == 1 else []
    if len(parts) == 1 and "text" in parts[0]:
        return parts[0].text
    finish = _enum_name(candidates[0].finish_reason if candidates else None)
    raise ValueError(
        f"Vertex AI: the response has no single text part "
        f"(finish_reason={finish}, block_reason={_enum_name(_block_reason(response))})"
    )


def _gemini_chunk_text(chunk: Any) -> str:
    """Like ``_gemini_text``, but "" for a chunk that only reports usage or closes the stream normally."""
    candidates = chunk.candidates
    if not candidates and not _block_reason(chunk):
        return ""
    if len(candidates) == 1 and not candidates[0].content.parts:
        if candidates[0].finish_reason in (_FINISH_STOP, _FINISH_MAX_TOKENS):
            return ""
    return _gemini_text(chunk)


class VertexAIProvider(BaseProvider):
    """
    Google Cloud Vertex AI provider.

    Routes Gemini models through the ``google-cloud-aiplatform`` SDK's
    ``PredictionServiceAsyncClient`` and Claude models through the ``anthropic``
    SDK's ``AnthropicVertex`` client.  Both SDKs are imported on first use.

    Requires:
      - ``pip install google-cloud-aiplatform`` (for Gemini)
      - ``pip install anthropic[vertex]`` (for Claude on Vertex)
    """

    provider_name = ProviderType.VERTEX_AI.value

    def __init__(self, settings: Dict[str, Any] | None = None) -> None:
        super().__init__(settings)
        self._refuse_a_run_built_provider()
        self._project: str | None = None
        self._location: str | None = None
        self._credentials = None  # google.auth credentials object
        self._default_credentials = None  # ADC, loaded for this object when the vault holds no value
        self._anthropic_vertex_client = None
        self._credentials_source = ""  # the vaulted JSON the credentials were built from; "" is ADC
        self._lock = threading.Lock()  # guards credentials, their source and the Claude client (#23464)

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
        self._default_credentials = None
        self._anthropic_vertex_client = None  # it holds the old credentials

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

    def _require_project(self) -> str:
        project = self._resolve_project()
        if not project:
            raise ValueError(
                "Vertex AI needs a Google Cloud project. "
                "Set project in the provider settings or the VERTEX_AI_PROJECT env var."
            )
        return project

    def _gemini_credentials(self) -> Any:
        """This object's current credentials for a Gemini call (thread-safe; blocks, so call it off the loop).

        Read for every request, so a changed vault value applies to the next one. Without a vaulted value it is ADC,
        loaded once per object and again after a vaulted value was removed.
        """
        with self._lock:
            self._sync_credentials()
            self._require_configured()
            if self._credentials is not None:
                return self._credentials
            if self._default_credentials is None:
                import google.auth  # type: ignore[import]

                self._default_credentials = google.auth.default(scopes=_CLOUD_SCOPES)[0]
            return self._default_credentials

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
            self._anthropic_vertex_client = AsyncAnthropicVertex(
                project_id=self._require_project(), region=self._resolve_location(), credentials=self._credentials
            )
            return self._anthropic_vertex_client

    # ------------------------------------------------------------------
    # Gemini completion helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_gemini_contents(messages: list) -> tuple[str, list]:
        """Split messages into system instruction + Gemini contents list."""
        system_parts: list[str] = []
        contents: list[Dict[str, Any]] = []

        for msg in messages:
            role = msg.get("role", "user")
            text = msg.get("content", "")
            if role == "system":
                system_parts.append(text)
            else:
                gemini_role = "model" if role == "assistant" else "user"
                contents.append({"role": gemini_role, "parts": [{"text": text}]})

        return "\n".join(system_parts), contents

    @staticmethod
    def _gemini_sdk() -> Any:
        """The lazily imported Gemini client class; a clean ImportError without the SDK."""
        try:
            from google.cloud.aiplatform_v1 import PredictionServiceAsyncClient  # type: ignore[import]
        except ImportError as exc:
            raise ImportError(
                "google-cloud-aiplatform not installed. Run: pip install google-cloud-aiplatform"
            ) from exc
        return PredictionServiceAsyncClient

    def _gemini_model_path(self, model_name: str) -> str:
        """The full resource name of *model_name* in this object's project and location."""
        if model_name.startswith("projects/"):
            return model_name
        if "/" not in model_name:
            model_name = f"publishers/google/models/{model_name}"
        elif model_name.startswith("models/"):
            model_name = f"publishers/google/{model_name}"
        return f"projects/{self._require_project()}/locations/{self._resolve_location()}/{model_name}"

    def _gemini_request(self, request: LLMRequest, model_name: str) -> Dict[str, Any]:
        """The one Gemini request body, streaming or not."""
        system_instruction, contents = self._build_gemini_contents(request.messages)
        body: Dict[str, Any] = {
            "model": self._gemini_model_path(model_name),
            "contents": contents,
            "generation_config": {
                "max_output_tokens": request.max_tokens or 8192,
                "temperature": request.temperature,
            },
        }
        if system_instruction:
            body["system_instruction"] = {"parts": [{"text": system_instruction}]}
        return body

    async def _prepare_gemini_call(self, client_cls: Any, request: LLMRequest, model_name: str) -> tuple:
        """The ``(client, body)`` of one Gemini call; the client is that call's own, so the caller closes it.

        The client is built here and not in the thread: its channel belongs to the running event loop.
        """
        credentials = await asyncio.to_thread(self._gemini_credentials)
        body = self._gemini_request(request, model_name)
        options = {"api_endpoint": _gemini_endpoint(body["model"])}
        return client_cls(credentials=credentials, client_options=options), body

    async def _gemini_chat_completion(self, request: LLMRequest) -> LLMResponse:
        """Non-streaming Gemini completion."""
        model_name = request.model_name or self._get_setting("default_model", _DEFAULT_MODEL)
        client_cls = self._gemini_sdk()  # outside the try: a missing SDK raises
        start = time.time()
        try:
            client, body = await self._prepare_gemini_call(client_cls, request, model_name)
            async with client:
                response = await client.generate_content(request=body)

            content = _gemini_text(response)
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
        """Streaming Gemini completion."""
        model_name = request.model_name or self._get_setting("default_model", _DEFAULT_MODEL)
        client, body = await self._prepare_gemini_call(self._gemini_sdk(), request, model_name)
        answered = False
        async with client:
            async for chunk in await client.stream_generate_content(request=body):
                text = _gemini_chunk_text(chunk)
                if text:
                    answered = True
                    yield text
        if not answered:
            raise ValueError("Vertex AI: the stream ended without any text")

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
        """Return True when the Google SDK can be imported and a project is configured."""
        try:
            self._gemini_sdk()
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
