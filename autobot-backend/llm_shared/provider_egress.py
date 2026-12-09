# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Privacy-switch gate for the provider layer (#19822).

Every provider subclasses :class:`~llm_shared.base_provider.BaseProvider`, whose ``chat_completion`` and
(through ``__init_subclass__``) ``stream_completion`` call :func:`assert_provider_egress_allowed` once, before any
provider SDK or HTTP client is touched. With ``AUTOBOT_DISABLE_EXTERNAL_APIS`` on, a cloud provider is refused
there; a local provider (Ollama, vLLM) and a provider whose configured ``base_url`` is private or loopback keep
working. The switch reader is :func:`autobot_shared.http_egress_guard.external_apis_disabled`, the only one.
"""

from __future__ import annotations

import functools
import inspect
from typing import Any, AsyncIterator, Callable, Mapping

from autobot_shared.http_egress_guard import EgressBlockedError, external_apis_disabled
from autobot_shared.url_safety import PUBLIC, url_locality_async

from .failover_policy import is_external_provider


async def assert_provider_egress_allowed(provider_name: str, settings: Mapping[str, Any]) -> None:
    """Raise :class:`EgressBlockedError` if the switch is on and this provider would reach an external host.

    A configured ``base_url`` decides by where it points (public, or unresolvable, is external); with none,
    a known hosted provider type is external and a local or unknown one is not.
    """
    if not external_apis_disabled():
        return
    endpoint = settings.get("base_url")
    if endpoint:
        external = await url_locality_async(str(endpoint)) == PUBLIC
    else:
        external = is_external_provider(provider_name)
    if external:
        raise EgressBlockedError(
            f"Refusing provider {provider_name!r}: it reaches an external API and "
            "AUTOBOT_DISABLE_EXTERNAL_APIS is on."
        )


def guard_stream(stream: Callable[..., AsyncIterator[str]]) -> Callable[..., AsyncIterator[str]]:
    """Wrap a provider's ``stream_completion`` async generator with the gate; idempotent."""
    if getattr(stream, "_egress_guarded", False) or not inspect.isasyncgenfunction(stream):
        return stream

    @functools.wraps(stream)
    async def guarded(self: Any, request: Any) -> AsyncIterator[str]:
        await assert_provider_egress_allowed(self.provider_name, self.settings)
        async for chunk in stream(self, request):
            yield chunk

    guarded._egress_guarded = True  # type: ignore[attr-defined]
    return guarded
