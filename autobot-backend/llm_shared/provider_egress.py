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
provider does not send to is never read here (#23874). A health check passes the same gate, and so does a model
listing that asks the provider: neither reaches a refused host. The switch reader is
:func:`autobot_shared.http_egress_guard.external_apis_disabled`, the only one.

The same two places hold the rule for images (:func:`assert_images_allowed`): a request that carries one goes to a
local model, or to the one provider the caller named with ``allowed_providers.only_external``, and only to a model
that reads images. It holds for every caller, whether or not the caller thought of it.
"""

from __future__ import annotations

import functools
import inspect
from typing import Any, AsyncIterator, Awaitable, Callable
from urllib.parse import urlsplit

from autobot_shared.egress_allowlist import is_internal_origin
from autobot_shared.http_egress_guard import EgressBlockedError, external_apis_disabled
from autobot_shared.logging_manager import get_logger
from autobot_shared.message_content import image_count, image_data, image_parts
from autobot_shared.ssot_reachable_host import is_unspecified_host
from autobot_shared.url_safety import PUBLIC, resolve_url_addresses_async, url_locality_async

from .allowed_providers import allowed_external
from .failover_policy import is_external_provider, is_local_provider

logger = get_logger(__name__)

#: On an error response's metadata: the request's image was refused, and the error text is written for the user.
IMAGE_REFUSED_KEY = "image_refused"


class ImageInputRefused(EgressBlockedError):
    """A request with an image was not sent: this provider may not get it, or its model cannot read it."""


class ImageAddressUnresolved(ImageInputRefused):
    """It was not sent because the provider's address could not be resolved, which counts as external."""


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
    """Public and not on the internal-origin allowlist (an SSOT service that resolves publicly is internal).

    The one definition for the switch and for images. The unspecified address (``0.0.0.0``, ``::``) is this machine.
    """
    if is_unspecified_host(urlsplit(endpoint).hostname or "") or await is_internal_origin(endpoint):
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


async def assert_provider_call_allowed(provider: Any) -> None:
    """:func:`assert_provider_egress_allowed` for a call *provider* is about to make, whatever the call is."""
    if external_apis_disabled():
        await assert_provider_egress_allowed(provider.provider_name, provider_base_url(provider))


async def _is_local(provider: Any) -> bool:
    """Whether what *provider* is sent stays on this machine or a private network; an unresolvable address does not."""
    if base_url := provider_base_url(provider):
        return not await _endpoint_is_external(str(base_url))
    return is_local_provider(provider.provider_name)


async def _not_chosen_for_images(provider: Any) -> ImageInputRefused:
    """The refusal for a provider that is neither local nor selected; it says when the address did not resolve."""
    name, base_url = provider.provider_name, provider_base_url(provider)
    if base_url and not await resolve_url_addresses_async(str(base_url)):
        return ImageAddressUnresolved(
            f"The image was not sent: the address of {name} could not be resolved, so it counts as an external "
            "service, and it was not selected for images. Check the address."
        )
    return ImageInputRefused(
        f"The image was not sent: {name} is an external service and was not selected for images. "
        "An image goes to a local model or to the selected provider only."
    )


def _assert_images_embedded(messages: Any) -> None:
    for part in image_parts(messages):
        try:
            image_data(part)
        except ValueError as exc:
            raise ImageInputRefused("The image was not sent: it must be embedded in the message.") from exc


async def assert_images_allowed(provider: Any, request: Any) -> None:
    """Raise :class:`ImageInputRefused` when *request* carries an image *provider* must not get or cannot read."""
    if not image_count(request.messages):
        return
    name = provider.provider_name
    _assert_images_embedded(request.messages)
    if allowed_external() != name and not await _is_local(provider):
        raise await _not_chosen_for_images(provider)
    if not provider.image_input:
        raise ImageInputRefused(f"The image was not sent: {name} takes text only. Select a model that reads images.")
    if not await provider.reads_images(request):
        raise ImageInputRefused(
            f"The image was not sent: the model {provider.model_sent_for(request)!r} of {name} is not known to read "
            "images. Select a model that does."
        )


async def assert_request_allowed(provider: Any, request: Any) -> None:
    """Every rule a completion passes before *provider* touches its SDK or HTTP client."""
    await assert_provider_egress_allowed(provider.provider_name, provider_base_url(provider))
    await assert_images_allowed(provider, request)


async def switch_refusal(
    registry: Any, provider_name: str | None = None, conversation_id: str | None = None, model_name: str | None = None
) -> str | None:
    """Why *registry* had no provider to give, when a reason is known: the chosen provider is not registered or
    belongs to a package that is not enabled (#23844), or the switch refuses one this request could use.

    For a caller left without a provider, with the arguments it asked for one: "none available" would send the user
    looking at keys and networks. A registered provider that the request could not have used is not a reason.
    """
    if (why := _chosen_refusal(registry, provider_name, conversation_id)) is not None:
        return why
    if not external_apis_disabled():
        return None
    refused = []
    for provider in await registry.operator_candidates(provider_name, conversation_id, model_name):
        try:
            await assert_provider_call_allowed(provider)
        except EgressBlockedError:
            refused.append(provider.provider_name)
    if not refused:
        return None
    return (
        "No language model provider is available: AUTOBOT_DISABLE_EXTERNAL_APIS is on, "
        f"so these external providers are not used: {', '.join(sorted(refused))}"
    )


def _chosen_refusal(registry: Any, provider_name: str | None, conversation_id: str | None) -> str | None:
    chosen = provider_name
    if not chosen and conversation_id:
        pinned = getattr(registry, "get_conversation_provider_name", None)
        chosen = pinned(conversation_id) if pinned is not None else None
    refusal_for = getattr(registry, "refusal_for", None)
    why = refusal_for(chosen) if refusal_for is not None else None
    return why if isinstance(why, str) else None


def guard_health_check(check: Callable[..., Awaitable[bool]]) -> Callable[..., Awaitable[bool]]:
    """Wrap a provider's ``is_available``: a provider the switch refuses is not available, and is not asked."""
    if getattr(check, "_egress_guarded", False):
        return check

    @functools.wraps(check)
    async def guarded(self: Any) -> bool:
        try:
            await assert_provider_call_allowed(self)
        except EgressBlockedError as exc:
            logger.info("Health check skipped: %s", exc)
            return False
        return await check(self)

    guarded._egress_guarded = True  # type: ignore[attr-defined]
    return guarded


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
        await assert_request_allowed(self, request)
        inner = stream(self, request)
        try:
            async for chunk in inner:
                yield chunk
        finally:
            await inner.aclose()

    guarded._egress_guarded = True  # type: ignore[attr-defined]
    return guarded
