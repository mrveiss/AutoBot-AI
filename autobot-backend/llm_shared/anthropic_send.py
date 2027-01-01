# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Claude adapter's sender: one prompt through the registered Anthropic provider (#24527)."""

from autobot_shared.category_defaults import CategoryDefaults
from llm_shared.models import LLMRequest
from llm_shared.provider_registry import get_provider_registry
from llm_shared.providers.anthropic import ADAPTER_SUBMITTED, AnthropicProvider
from utils.degradation_cache import NoSenderError, SendFailedError


async def send_to_anthropic(content: str) -> str:
    """Return the provider's real answer to *content*; raise when there is none."""
    provider = await get_provider_registry().get_provider(AnthropicProvider.provider_name)
    if provider is None:
        raise NoSenderError("No Anthropic provider is available")
    message = {"role": CategoryDefaults.ROLE_USER, "content": content}
    request = LLMRequest(messages=[message], metadata={ADAPTER_SUBMITTED: True})
    response = await provider.chat_completion(request)
    if response.error:
        raise SendFailedError("The Anthropic provider did not answer; its log has the reason")
    return response.content
