# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Privacy-switch gate for the provider layer (#19822).

Every provider subclasses :class:`~llm_shared.base_provider.BaseProvider`, whose ``chat_completion`` and
(through ``__init_subclass__``) ``stream_completion`` call :func:`assert_provider_egress_allowed` once, before any
provider SDK or HTTP client is touched. With ``AUTOBOT_DISABLE_EXTERNAL_APIS`` on, a cloud provider is refused
there; a local provider (Ollama, vLLM) and a provider that calls a private or loopback address keep working. The
address judged is the one the provider's resolver returns, which is the one it calls; a ``base_url`` setting that a
provider does not send to is never read here (#23874). The switch reader is
:func:`autobot_shared.http_egress_guard.external_apis_disabled`, the only one.
"""

from __future__ import annotations

import functools
import inspect
from typing import Any, AsyncIterator, Callable

from autobot_shared.egress_allowlist import is_internal_origin
from autobot_shared.http_egress_guard import EgressBlockedError, external_apis_disabled
from autobot_shared.url_safety import PUBLIC, url_locality_async

from .failover_policy import is_external_provider


def provider_base_url(provider: Any) -> str | None:
    """The address *provider* will call, from its own resolver; None for its SDK's own or when it cannot be told.

    Ollama exposes ``resolved_base_url``; the other providers resolve through ``_resolve_base_url``, the same
    method their send path uses. A provider that raises ``ValueError`` has no usable URL, and it fails on its
    own before any request goes out.
    """
    for name in ("resolved_base_url", "_resolve_base_url"):
        resolver = getattr(provider, name, None)
        if callable(resolver):
            try:
                return resolver() or None
            except ValueError:
                break
    return None


async def _endpoint_is_external(endpoint: str) -> bool:
    """Public and not on the internal-origin allowlist (an SSOT service that resolves publicly is internal)."""
    if await is_internal_origin(endpoint):
        return False
    return await url_locality_async(endpoint) == PUBLIC


async def assert_provider_egress_allowed(provider_name: str, base_url: str | None) -> None:
    """Raise :class:`EgressBlockedError` if the switch is on and this provider would reach an external host.

    *base_url* is :func:`provider_base_url`'s answer and decides by where it points (public, or unresolvable,
    is external); with none, a known hosted provider type is external and a local or unknown one is not.
    """
    if not external_apis_disabled():
        return
    if base_url:
        external = await _endpoint_is_external(str(base_url))
    else:
        external = is_external_provider(provider_name)
    if external:
        raise EgressBlockedError(
            f"Refusing provider {provider_name!r}: it reaches an external API and "
            "AUTOBOT_DISABLE_EXTERNAL_APIS is on."
        )


def guard_stream(stream: Callable[..., AsyncIterator[str]]) -> Callable[..., AsyncIterator[str]]:
    """Wrap a provider's ``stream_completion`` async generator with the gate; idempotent.

    Anything but an async generator function cannot be gated before its first chunk, so it is refused
    at class creation (``TypeError``) rather than returned unwrapped.
    """
    if getattr(stream, "_egress_guarded", False):
        return stream
    if not inspect.isasyncgenfunction(stream):
        raise TypeError(
            f"{getattr(stream, '__qualname__', stream)} must be an async generator function "
            "so the AUTOBOT_DISABLE_EXTERNAL_APIS gate can wrap it (#19822)"
        )

    @functools.wraps(stream)
    async def guarded(self: Any, request: Any) -> AsyncIterator[str]:
        await assert_provider_egress_allowed(self.provider_name, provider_base_url(self))
        inner = stream(self, request)
        try:
            async for chunk in inner:
                yield chunk
        finally:
            await inner.aclose()

    guarded._egress_guarded = True  # type: ignore[attr-defined]
    return guarded
