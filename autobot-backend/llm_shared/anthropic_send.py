# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Claude adapter's sender: one prompt through the registered Anthropic provider (#24527)."""

from autobot_shared.category_defaults import CategoryDefaults
from autobot_shared.spend_recording import report_spend
from llm_shared.models import LLMRequest
from llm_shared.provider_registry import get_provider_registry
from llm_shared.providers.anthropic import ADAPTER_SUBMITTED, AnthropicProvider
from services.llm_default_route import switch_allows
from utils.degradation_cache import NoSenderError, SendFailedError

#: The endpoint this sender's spend is recorded under.
SPEND_SITE = "claude_adapter_send"


async def send_to_anthropic(content: str) -> str:
    """Return the provider's real answer to *content*; raise when there is none."""
    if not await switch_allows(AnthropicProvider.provider_name):  # #23730: nothing goes past a switch
        raise NoSenderError("The language model provider was switched away from Anthropic, or cannot be read")
    provider = await get_provider_registry().get_provider(AnthropicProvider.provider_name)
    if provider is None:
        raise NoSenderError("No Anthropic provider is available")
    message = {"role": CategoryDefaults.ROLE_USER, "content": content}
    request = LLMRequest(messages=[message], metadata={ADAPTER_SUBMITTED: True})
    response = await provider.chat_completion(request)
    await report_spend(response, site=SPEND_SITE, metadata=request.metadata)  # the only record of this call
    if response.error:
        raise SendFailedError("The Anthropic provider did not answer; its log has the reason")
    return response.content
