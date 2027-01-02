# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
AWS Bedrock provider for the multi-provider LLM layer (GH#9010).

Supports Claude, Llama, Mistral, Amazon Titan, and Amazon Nova models via
AWS Bedrock's managed inference. Credentials are read (in priority order) from
``SecretsService`` (encrypted, audited), then ``settings``/environment variables
(plain-text fallback, logged as a warning), then an IAM role instance profile.

Streaming is supported via ``invoke_model_with_response_stream``. Cross-region
inference profiles can be used for higher availability.

Cost tracking uses Bedrock on-demand pricing (per-token, varies by model).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any, AsyncIterator, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.message_content import content_text, flat_parts, image_data, is_image_part
from autobot_shared.security.redaction import redact_provider_error
from autobot_shared.ssot_claude_models import CLAUDE_BEDROCK_IDS, strip_bedrock_profile_prefix
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import ModelConfig
from autobot_shared.ssot_hosted_models import hosted_default_model
from llm_shared.models import LLMRequest, LLMResponse, ToolCall
from llm_shared.types import ProviderType

from ..base_provider import BaseProvider
from ..provider_egress import assert_provider_call_allowed
from .anthropic_format import split_system_and_chat
from .bedrock_credentials import (
    build_boto3_client,
    load_credentials_from_vault,
    scrub_credentials,
    validate_credential_pair,
)
from .bedrock_discovery import default_is_missing, discover_model_ids
from .message_formatting import anthropic_tool_schemas

logger = get_logger(__name__)

_IMAGE_FAMILIES = ("anthropic.claude", "amazon.nova")


def _nova_block(part: Any) -> Dict[str, Any]:
    """One content part as a Nova block: an image as base64 bytes, anything else as its text."""
    if not is_image_part(part):
        return {"text": content_text([part])}
    media_type, data = image_data(part)
    return {"image": {"format": media_type.split("/")[1], "source": {"bytes": data}}}


def _close_body_of(invocation: asyncio.Future) -> None:
    """Close the body a streaming call returned, in a thread: closing waits for a read that is under way."""
    if not invocation.cancelled() and invocation.exception() is None:
        if close := getattr(invocation.result().get("body"), "close", None):
            invocation.get_loop().run_in_executor(None, close)


class BedrockProvider(BaseProvider):
    """
    AWS Bedrock provider implementation.

    Supports Claude, Llama, Mistral, Amazon Titan, and Amazon Nova models via
    AWS Bedrock's managed inference. Requires ``boto3`` (``pip install boto3``).

    AWS credentials are read from SecretsService, settings, environment, or IAM
    role -- see the module docstring for priority order.
    """

    provider_name = ProviderType.BEDROCK.value
    image_input = True  # Claude and Nova bodies; the other families are sent one text prompt

    async def reads_images(self, request: LLMRequest) -> bool:
        """Only the families whose body carries an image, and only a model of them that reads one."""
        model = self.model_sent_for(request)
        family_id = strip_bedrock_profile_prefix(CLAUDE_BEDROCK_IDS.get(model, model))
        return family_id.startswith(_IMAGE_FAMILIES) and await super().reads_images(request)

    def __init__(self, settings: Dict[str, Any] | None = None) -> None:
        super().__init__(settings)
        self._client = None
        self._runtime_client = None
        self._region: str | None = None

    #: Kept as an attribute so ``BedrockProvider._load_credentials_from_vault.__globals__``
    #: still points at the module that actually calls ``get_secrets_service`` -- which is
    #: how ``bedrock_test.py`` injects its vault stand-in.
    _load_credentials_from_vault = staticmethod(load_credentials_from_vault)

    def _resolve_credentials(self) -> tuple[str | None, str | None, str | None]:
        """
        Resolve AWS credentials: SecretsService, then settings/environment,
        then the boto3 default chain (IAM role).

        Returns:
            Tuple of (access_key_id, secret_access_key, region).
            Any value can be None to use boto3's default credential chain.

        Raises:
            ValueError: If the resolved access-key/secret-key pair is malformed --
                see validate_credential_pair(). Raised here rather than only at
                client construction so every caller of this method gets the same
                guarantee: a returned pair is either well-formed or both-absent.
        """
        access_key, secret_key, region = self._load_credentials_from_vault()

        if not (access_key and secret_key):
            access_key = self._get_setting("aws_access_key_id") or os.getenv("AWS_ACCESS_KEY_ID")
            secret_key = self._get_setting("aws_secret_access_key") or os.getenv("AWS_SECRET_ACCESS_KEY")
            if access_key and secret_key:
                logger.warning(
                    "Bedrock: using plain-text AWS credentials from settings/environment, "
                    "not SecretsService. Run migrate_bedrock_credentials.py to store them securely."
                )

        region = region or self._get_setting("region") or os.getenv("AWS_DEFAULT_REGION", "us-east-1")
        validate_credential_pair(access_key, secret_key)
        return access_key, secret_key, region

    def _ensure_runtime_client(self, credentials: tuple[str | None, str | None, str | None] | None = None):
        """Lazily initialize the bedrock-runtime client.

        *credentials* lets a caller that has already resolved a pair thread it
        through, so a single operation never resolves twice and therefore cannot
        straddle a change of credential source between the two reads (#15071).
        Omitted, the pair is resolved here as before.
        """
        if self._runtime_client is not None:
            return self._runtime_client

        if credentials is None:
            credentials = self._resolve_credentials()
        self._runtime_client = build_boto3_client("bedrock-runtime", credentials)
        self._region = credentials[2]
        logger.info("Initialized Bedrock runtime client")
        return self._runtime_client

    async def _resolve_model_id(self, model_name: str) -> str:
        """Resolve *model_name* to the ID Bedrock is invoked with.

        Accepts a model ID or inference-profile ID (anything with a ``.``, or an ARN) as discovery
        returns it, and the current Claude names ``CLAUDE_BEDROCK_IDS`` declares. Any other bare name,
        e.g. a short alias persisted from the retired hardcoded table, is rejected: invoking it as a
        guessed model would be a silent wrong-model call (#22896).

        Raises:
            ValueError: naming the IDs the account can invoke.
        """
        if "." in model_name:
            return model_name
        declared = CLAUDE_BEDROCK_IDS.get(model_name)
        if declared:
            return declared
        known = await self.list_models()
        raise ValueError(
            f"Unknown Bedrock model {model_name!r}: use a model or inference-profile ID. "
            f"Available to this account: {', '.join(known) or 'discovery failed or returned no models'}"
        )

    def _build_request_body(self, model_id: str, request: LLMRequest) -> Dict[str, Any]:
        """
        Build the request body for Bedrock's InvokeModel API.

        Different model families have different request formats.
        """
        # Determine model family from ID prefix; a profile ID's geo segment is not part of the family
        family_id = strip_bedrock_profile_prefix(model_id)
        if family_id.startswith("anthropic.claude"):
            return self._build_claude_request(request)
        elif family_id.startswith("meta.llama"):
            return self._build_llama_request(request)
        elif family_id.startswith("mistral."):
            return self._build_mistral_request(request)
        elif family_id.startswith("amazon.titan"):
            return self._build_titan_request(request)
        elif family_id.startswith("amazon.nova"):
            return self._build_nova_request(request)
        else:
            raise ValueError(f"Unsupported Bedrock model family: {model_id}")

    def _build_claude_request(self, request: LLMRequest) -> Dict[str, Any]:
        """Build request body for Claude models on Bedrock."""
        system_content, chat_messages = split_system_and_chat(request.messages)

        body: Dict[str, Any] = {
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": request.max_tokens or 4096,
            "messages": chat_messages,
            "temperature": request.temperature if request.temperature is not None else 1.0,
        }

        if system_content:
            body["system"] = system_content

        # Tool use support for Claude
        if request.tools:
            body["tools"] = anthropic_tool_schemas(request.tools)
            if request.tool_choice:
                body["tool_choice"] = {"type": request.tool_choice}

        return body

    def _build_llama_request(self, request: LLMRequest) -> Dict[str, Any]:
        """Build request body for Llama models on Bedrock."""
        # Llama uses a prompt-based format
        prompt = ""
        for msg in request.messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "system":
                prompt += f"<|begin_of_text|><|start_header_id|>system<|end_header_id|>\n\n{content}<|eot_id|>"
            elif role == "user":
                prompt += f"<|start_header_id|>user<|end_header_id|>\n\n{content}<|eot_id|>"
            elif role == "assistant":
                prompt += f"<|start_header_id|>assistant<|end_header_id|>\n\n{content}<|eot_id|>"

        prompt += "<|start_header_id|>assistant<|end_header_id|>\n\n"

        return {
            "prompt": prompt,
            "max_gen_len": request.max_tokens or ModelConfig.DEFAULT_MAX_TOKENS,
            "temperature": request.temperature if request.temperature is not None else config.llm_temperature,
            "top_p": config.llm_top_p,
        }

    def _build_mistral_request(self, request: LLMRequest) -> Dict[str, Any]:
        """Build request body for Mistral models on Bedrock."""
        # Mistral uses a prompt format similar to Llama
        prompt = ""
        for msg in request.messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "system":
                prompt += f"<s>[INST] {content} [/INST]</s>"
            elif role == "user":
                prompt += f"<s>[INST] {content} [/INST]"
            elif role == "assistant":
                prompt += f" {content}</s>"

        return {
            "prompt": prompt,
            "max_tokens": request.max_tokens or ModelConfig.DEFAULT_MAX_TOKENS,
            "temperature": request.temperature if request.temperature is not None else config.llm_temperature,
            "top_p": config.llm_top_p,
        }

    def _build_titan_request(self, request: LLMRequest) -> Dict[str, Any]:
        """Build request body for Amazon Titan models."""
        # Titan uses a simple text completion format
        prompt = ""
        for msg in request.messages:
            content = msg.get("content", "")
            prompt += content + "\n"

        return {
            "inputText": prompt.strip(),
            "textGenerationConfig": {
                "maxTokenCount": request.max_tokens or 4096,
                "temperature": request.temperature if request.temperature is not None else config.llm_temperature,
                "topP": config.llm_top_p,
            },
        }

    def _build_nova_request(self, request: LLMRequest) -> Dict[str, Any]:
        """Build request body for Amazon Nova models."""
        # Nova uses a messages-based format similar to Claude
        chat_messages, system_messages = [], []
        for msg in request.messages:
            content = msg.get("content", "")
            if msg.get("role") == "system":
                system_messages.append({"text": content_text(content)})
            else:
                blocks = map(_nova_block, flat_parts(content)) if isinstance(content, list) else ({"text": content},)
                chat_messages.append({"role": msg.get("role", "user"), "content": [*blocks]})

        body: Dict[str, Any] = {
            "messages": chat_messages,
            "inferenceConfig": {
                "max_new_tokens": request.max_tokens or 4096,
                "temperature": request.temperature if request.temperature is not None else config.llm_temperature,
            },
        }

        if system_messages:
            body["system"] = system_messages

        return body

    def _parse_response(self, model_id: str, response_body: Dict[str, Any], start_time: float) -> LLMResponse:
        """Parse Bedrock response into LLMResponse format."""
        family_id = strip_bedrock_profile_prefix(model_id)
        if family_id.startswith("anthropic.claude"):
            return self._parse_claude_response(model_id, response_body, start_time)
        elif family_id.startswith("meta.llama"):
            return self._parse_llama_response(model_id, response_body, start_time)
        elif family_id.startswith("mistral."):
            return self._parse_mistral_response(model_id, response_body, start_time)
        elif family_id.startswith("amazon.titan"):
            return self._parse_titan_response(model_id, response_body, start_time)
        elif family_id.startswith("amazon.nova"):
            return self._parse_nova_response(model_id, response_body, start_time)
        else:
            raise ValueError(f"Unsupported model family: {model_id}")

    def _parse_claude_response(self, model_id: str, body: Dict[str, Any], start_time: float) -> LLMResponse:
        """Parse Claude response from Bedrock."""
        content = ""
        tool_calls = []

        for block in body.get("content", []):
            if block.get("type") == "text":
                content += block.get("text", "")
            elif block.get("type") == "tool_use":
                tool_calls.append(
                    ToolCall(
                        id=block.get("id", ""),
                        name=block.get("name", ""),
                        arguments=block.get("input", {}),
                    )
                )

        usage = body.get("usage", {})
        total_tokens = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)

        return LLMResponse(
            content=content,
            model=model_id,
            provider=self.provider_name,
            processing_time=time.time() - start_time,
            request_id="",
            finish_reason="tool_calls" if tool_calls else body.get("stop_reason", ""),
            usage={
                "prompt_tokens": usage.get("input_tokens", 0),
                "completion_tokens": usage.get("output_tokens", 0),
                "total_tokens": total_tokens,
            },
            tool_calls=tool_calls or None,
            provider_metadata=self._build_provider_metadata(
                model_api_name=model_id,
                api_kwargs_applied={},
                total_tokens=total_tokens,
            ),
        )

    def _parse_llama_response(self, model_id: str, body: Dict[str, Any], start_time: float) -> LLMResponse:
        """Parse Llama response from Bedrock."""
        content = body.get("generation", "")
        prompt_token_count = body.get("prompt_token_count", 0)
        generation_token_count = body.get("generation_token_count", 0)
        total_tokens = prompt_token_count + generation_token_count

        return LLMResponse(
            content=content,
            model=model_id,
            provider=self.provider_name,
            processing_time=time.time() - start_time,
            request_id="",
            finish_reason=body.get("stop_reason", ""),
            usage={
                "prompt_tokens": prompt_token_count,
                "completion_tokens": generation_token_count,
                "total_tokens": total_tokens,
            },
            provider_metadata=self._build_provider_metadata(
                model_api_name=model_id,
                api_kwargs_applied={},
                total_tokens=total_tokens,
            ),
        )

    def _parse_mistral_response(self, model_id: str, body: Dict[str, Any], start_time: float) -> LLMResponse:
        """Parse Mistral response from Bedrock."""
        outputs = body.get("outputs", [])
        content = outputs[0].get("text", "") if outputs else ""

        return LLMResponse(
            content=content,
            model=model_id,
            provider=self.provider_name,
            processing_time=time.time() - start_time,
            request_id="",
            finish_reason="stop",
            usage={
                "prompt_tokens": 0,  # Mistral doesn't return token counts
                "completion_tokens": 0,
                "total_tokens": 0,
            },
            provider_metadata=self._build_provider_metadata(
                model_api_name=model_id,
                api_kwargs_applied={},
            ),
        )

    def _parse_titan_response(self, model_id: str, body: Dict[str, Any], start_time: float) -> LLMResponse:
        """Parse Titan response from Bedrock."""
        results = body.get("results", [])
        content = results[0].get("outputText", "") if results else ""
        token_count = body.get("inputTextTokenCount", 0) + results[0].get("tokenCount", 0) if results else 0

        return LLMResponse(
            content=content,
            model=model_id,
            provider=self.provider_name,
            processing_time=time.time() - start_time,
            request_id="",
            finish_reason=results[0].get("completionReason", "FINISH") if results else "FINISH",
            usage={
                "prompt_tokens": body.get("inputTextTokenCount", 0),
                "completion_tokens": results[0].get("tokenCount", 0) if results else 0,
                "total_tokens": token_count,
            },
            provider_metadata=self._build_provider_metadata(
                model_api_name=model_id,
                api_kwargs_applied={},
                total_tokens=token_count,
            ),
        )

    def _parse_nova_response(self, model_id: str, body: Dict[str, Any], start_time: float) -> LLMResponse:
        """Parse Nova response from Bedrock."""
        output = body.get("output", {})
        message = output.get("message", {})
        content_blocks = message.get("content", [])
        content = ""
        for block in content_blocks:
            if block.get("text"):
                content += block.get("text", "")

        usage = body.get("usage", {})
        total_tokens = usage.get("inputTokens", 0) + usage.get("outputTokens", 0)

        return LLMResponse(
            content=content,
            model=model_id,
            provider=self.provider_name,
            processing_time=time.time() - start_time,
            request_id="",
            finish_reason=body.get("stopReason", ""),
            usage={
                "prompt_tokens": usage.get("inputTokens", 0),
                "completion_tokens": usage.get("outputTokens", 0),
                "total_tokens": total_tokens,
            },
            provider_metadata=self._build_provider_metadata(
                model_api_name=model_id,
                api_kwargs_applied={},
                total_tokens=total_tokens,
            ),
        )

    @staticmethod
    def _invoke(client: Any, **call: Any) -> Dict[str, Any]:
        """The model's whole answer. The SDK blocks for the call and for the body, so this runs in a thread."""
        return json.loads(client.invoke_model(**call)["body"].read())

    async def _chat_completion_impl(self, request: LLMRequest) -> LLMResponse:
        """Execute a non-streaming chat completion via Bedrock."""
        self._total_requests += 1
        start = time.time()
        model_name = request.model_name or self._get_setting("default_model", hosted_default_model("bedrock"))
        model_id = model_name

        try:
            model_id = await self._resolve_model_id(model_name)
            client = self._ensure_runtime_client()
            request_body = self._build_request_body(model_id, request)

            response_body = await asyncio.to_thread(
                self._invoke,
                client,
                modelId=model_id,
                body=json.dumps(request_body),
                contentType="application/json",
                accept="application/json",
            )
            return self._parse_response(model_id, response_body, start)

        except Exception as exc:
            self._total_errors += 1
            # #15324: a boto3 ClientError message names the caller's ARN, which
            # carries the AWS account number. It was logged raw and returned to
            # the caller verbatim.
            safe = redact_provider_error(exc)
            logger.error("Bedrock chat_completion error for model %s: %s", model_id, safe)
            return self._error_response(model_id, safe, start)

    def _error_response(self, model_id: str, safe_error: str, start: float) -> LLMResponse:
        """The ``LLMResponse`` a failed completion returns; *safe_error* is already redacted."""
        return LLMResponse(
            content="",
            model=model_id,
            provider=self.provider_name,
            processing_time=time.time() - start,
            request_id="",
            error=safe_error,
        )

    @staticmethod
    def _stream_chunk_text(family_id: str, chunk_data: Dict[str, Any]) -> str:
        """The text carried by one streamed chunk; Claude and Nova use different shapes."""
        if family_id.startswith("anthropic.claude"):
            delta = chunk_data.get("delta", {})
            if chunk_data.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                return delta.get("text", "")
        elif family_id.startswith("amazon.nova"):
            delta = (chunk_data.get("contentBlockDelta") or {}).get("delta")
            if delta and delta.get("text"):
                return delta.get("text", "")
        return ""

    async def stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
        """Yield text chunks of ``invoke_model_with_response_stream``; only Claude and Nova models stream."""
        self._total_requests += 1
        model_name = request.model_name or self._get_setting("default_model", hosted_default_model("bedrock"))
        model_id, invocation = model_name, None

        try:
            model_id = await self._resolve_model_id(model_name)
            family_id = strip_bedrock_profile_prefix(model_id)
            client = self._ensure_runtime_client()
            request_body = self._build_request_body(model_id, request)

            invocation = asyncio.create_task(
                asyncio.to_thread(
                    client.invoke_model_with_response_stream,
                    modelId=model_id,
                    body=json.dumps(request_body),
                    contentType="application/json",
                    accept="application/json",
                )
            )
            await asyncio.wait([invocation])  # leaves the call running when the reader goes: a late body is closed too
            events = iter(invocation.result().get("body") or ())
            while (event := await asyncio.to_thread(next, events, None)) is not None:  # each event is a blocking read
                chunk = event.get("chunk")
                if chunk and (text := self._stream_chunk_text(family_id, json.loads(chunk["bytes"].decode()))):
                    yield text

        except Exception as exc:
            self._total_errors += 1
            safe = redact_provider_error(exc)
            logger.error("Bedrock stream_completion error for model %s: %s", model_id, safe)
            # `from None`, not `from exc`: a chained __cause__ would print the raw message this redaction
            # suppresses. The redacted text keeps the error class, service and region.
            raise RuntimeError(safe) from None
        finally:  # also when the reader is gone, or left before the response came
            if invocation:
                invocation.add_done_callback(_close_body_of)

    async def is_available(self) -> bool:
        """Return True if Bedrock credentials are configured and the service is reachable."""
        credentials: tuple[str | None, str | None, str | None] = (None, None, None)
        try:
            # Resolved once and threaded through both clients. Resolving per
            # client re-reads mutable state, so the two reads can straddle a
            # settings reload or a vault rotation and build a client from a
            # mismatched key pair -- which does not raise, it fails opaquely at
            # call time and surfaces here only as False (#15071).
            credentials = self._resolve_credentials()
            self._ensure_runtime_client(credentials)
            # Simple health check - list foundation models (no cost)
            await asyncio.to_thread(build_boto3_client("bedrock", credentials).list_foundation_models, maxResults=1)
            return True
        except Exception as exc:
            logger.debug("Bedrock availability check failed: %s", scrub_credentials(str(exc), credentials))
            return False

    async def list_models(self) -> List[str]:
        """Return the model and inference-profile IDs this account can invoke (#22896).

        Discovered from the Bedrock control plane on each call; the caller caches (the model manager
        service holds the result for its TTL). Not configured or unreachable returns ``[]``.
        """
        credentials: tuple[str | None, str | None, str | None] = (None, None, None)
        try:
            await assert_provider_call_allowed(self)
            credentials = self._resolve_credentials()
            client = build_boto3_client("bedrock", credentials)
            ids = await asyncio.to_thread(discover_model_ids, client)
        except Exception as exc:
            logger.warning("Bedrock model discovery failed: %s", scrub_credentials(str(exc), credentials))
            return []
        default = self._get_setting("default_model", hosted_default_model("bedrock"))
        if default_is_missing(default, ids):
            logger.warning("Bedrock default model %s is not available to this account; none is substituted", default)
        return ids


__all__ = ["BedrockProvider"]
