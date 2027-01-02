# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where a request that names no provider goes while the provider switch is set (#23730).

Left as they were: a request naming a provider, a conversation pinned to one, and a run carrying its own
provider credentials. Every other request goes to the switched provider or fails. It reaches a different
provider only through a fallback chain an operator configured for the switched one, and never when the
setting cannot be read.

A call tied to one provider (``TiedProvider``) is held to it while the switch is set or cannot be read.

The main turn of the chat workflow posts straight to its Ollama endpoint, so it cannot use another provider: it is
refused while the switch points elsewhere or cannot be read (``ollama_turn_model``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from autobot_shared.llm_provider_names import (
    ProviderRefusal,
    ProviderRefused,
    raised_refusal,
    shown_name,
    shown_refusal,
)
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_hosted_models import HOSTED_PROVIDER_DEFAULT_MODELS, hosted_default_model
from llm_shared.fallback_chain import get_fallback_chain_manager
from llm_shared.models import LLMRequest
from llm_shared.provider_degradation import AllCredentialsNeedReauthError
from llm_shared.provider_ownership import ProviderOwnership
from llm_shared.run_credentials import get_run_credentials
from services.llm_fallback_chain import resolve_attempt_provider
from services.llm_provider_switch import (
    SWITCH_UNREADABLE,
    ProviderSwitch,
    SwitchStore,
    SwitchStoreUnavailable,
    shared_switch_store,
)

logger = get_logger(__name__)


def switched_unavailable(switched: str) -> str:
    return (
        f"The language model provider was switched to {switched}, which is not available, and no configured "
        "fallback could take the request. Nothing was sent to another provider; try again later or clear the switch."
    )


def _not_a_fallback(switched: str, wanted: str) -> str:
    return (
        f"The language model provider was switched to {switched}, which could not answer, and no fallback from "
        f"it to {wanted} is configured, so nothing was sent to {wanted}."
    )


def _tied_unavailable(tied: str) -> str:
    return (
        f"The language model provider is switched, or the setting cannot be read, and this task runs on a model "
        f"only {tied} serves, which could not answer. Nothing was sent to another provider."
    )


class TiedProvider(str):
    """A provider name that is also a limit: the call's model exists only there.

    The registry may answer a named provider with another one. While a switch is set, or cannot be read, a tied
    call is held to its provider or fails; with no switch it behaves as any named provider does.
    """


OLLAMA_ONLY = TiedProvider("ollama")


@dataclass(frozen=True)
class DefaultRoute:
    """The provider and model one request starts with, and what it may fall back to."""

    provider_name: str | None
    model_name: str | None
    switched: str | None = None  # set when the switch applies
    allowed: frozenset[str] = frozenset()  # the switched provider and its configured fallbacks
    failure: str | None = None  # why this request cannot be served
    held_message: str | None = None  # set for a tied call that is being held: what to say when it cannot be

    async def resolve(self, registry: Any, provider_name: str | None, conversation_id: str | None) -> tuple:
        """``resolve_attempt_provider`` for one attempt, held to what this route allows."""
        if self.failure:
            return None, self.failure
        if self.switched is None:
            return await resolve_attempt_provider(registry, provider_name, conversation_id)
        wanted = provider_name or self.provider_name
        if wanted not in self.allowed:
            return None, self.held_message or _not_a_fallback(self.switched, str(wanted))
        provider, failure = await resolve_attempt_provider(registry, wanted, None)
        if provider is None or provider.provider_name != wanted:
            return None, failure or self.held_message or switched_unavailable(self.switched)
        return provider, None

    def view(self, registry: Any) -> Any:
        """*registry* held to this route, for callers that select through the registry themselves."""
        return registry if self.switched is None else _RouteRegistry(registry, self)


class _RouteRegistry:
    """A registry whose selection answers only with the provider asked for, among those the route allows."""

    def __init__(self, registry: Any, route: DefaultRoute) -> None:
        self._registry = registry
        self._route = route

    async def get_provider_for_request(self, provider_name: str | None = None, **kwargs: Any) -> Any:
        wanted = provider_name or self._route.provider_name
        if wanted not in self._route.allowed:
            return None
        provider = await self._registry.get_provider_for_request(provider_name=wanted, **kwargs)
        return provider if provider is not None and provider.provider_name == wanted else None

    async def operator_candidates(
        self, provider_name: str | None = None, conversation_id: str | None = None, model_name: str | None = None
    ) -> list:
        """The candidates for the same arguments, held to the route as selection is."""
        wanted = provider_name or self._route.provider_name
        if wanted not in self._route.allowed:
            return []
        return await self._registry.operator_candidates(wanted, conversation_id, model_name)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._registry, name)


def _chosen_elsewhere(registry: Any, conversation_id: str | None) -> bool:
    """A conversation pinned to a provider, or a run carrying its own credentials, does not follow the switch."""
    run = get_run_credentials()
    if run is not None and run.provider_credentials:
        return True
    pinned = getattr(registry, "get_conversation_provider_name", None)
    return bool(conversation_id and pinned is not None and pinned(conversation_id))


def _configured_hops(fallbacks: Any, switched: str, model: str | None) -> list[tuple[str, str]]:
    """``(provider, model)`` pairs the operator's chains lead to from the switched provider."""
    hops: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    current_model, current = model or switched, switched
    while (hop := fallbacks.get_next_hop(current_model, current)) is not None and hop.operator_configured:
        current_model, current = hop.model, hop.provider or current
        if (current, current_model) in seen:
            break
        seen.add((current, current_model))
        if current != switched:
            hops.append((current, current_model))
    return hops


async def _available(registry: Any, name: str) -> bool:
    try:
        provider = await registry.get_provider_for_request(provider_name=name)
    except AllCredentialsNeedReauthError:
        return False
    return provider is not None and provider.provider_name == name


def _default_model(registry: Any, name: str) -> str | None:
    """The model provider *name* uses when a request names none, resolved as the provider resolves it."""
    provider = getattr(registry, "get_provider_by_name", lambda _name: None)(name)
    if provider is None:
        return None
    resolve = getattr(provider, "_model_for", None)  # Ollama
    if resolve is not None:
        return resolve(LLMRequest(messages=[]))
    own = getattr(provider, "_default_model_name", None)  # the OpenAI-compatible providers
    if own is not None:
        return own() or None
    configured = getattr(provider, "_get_setting", lambda _key, default: default)("default_model", "")
    if configured:
        return configured
    return hosted_default_model(name) if name in HOSTED_PROVIDER_DEFAULT_MODELS else None


def _model_of_default_chain(registry: Any, fallbacks: Any, switched: str) -> str | None:
    """The switched provider's default model, when an operator's chain is written for it."""
    default = _default_model(registry, switched)
    hop = fallbacks.get_next_hop(default, switched) if default else None
    return default if hop is not None and hop.operator_configured else None


async def _switched_route(registry: Any, fallbacks: Any, switch: ProviderSwitch, named: str | None) -> DefaultRoute:
    """The switched provider, or the first available configured fallback when it is down."""
    # Named only when a chain is keyed on it, so that a rate-limited attempt finds that chain too.
    model = named or switch.model or _model_of_default_chain(registry, fallbacks, switch.provider)
    hops = _configured_hops(fallbacks, switch.provider, model)
    allowed = frozenset([switch.provider, *(name for name, _ in hops)])
    for name, hop_model in [(switch.provider, model), *hops]:
        if await _available(registry, name):
            return DefaultRoute(name, hop_model, switch.provider, allowed)
    logger.error("Switched provider %s is unavailable and has no usable fallback", switch.provider)
    return DefaultRoute(switch.provider, model, switch.provider, allowed, switched_unavailable(switch.provider))


async def _held_route(store: SwitchStore, unswitched: DefaultRoute) -> DefaultRoute:
    """A tied call: as it was with no switch, else held to its provider. An unreadable setting counts as set."""
    try:
        if await store.load() is None:
            return unswitched
    except SwitchStoreUnavailable:
        logger.warning("The provider switch cannot be read; holding a tied call to %s", unswitched.provider_name)
    tied = str(unswitched.provider_name)
    return DefaultRoute(tied, unswitched.model_name, tied, frozenset([tied]), held_message=_tied_unavailable(tied))


async def _named_route(
    registry: Any, fallbacks: Any, unswitched: DefaultRoute, conversation_id: str | None
) -> DefaultRoute:
    """A request that chose a provider: as asked, unless that one is not registered and an operator wrote a
    fallback chain from it. With no usable hop it stays as asked, and selection refuses it with the reason."""
    if not isinstance(registry, ProviderOwnership):
        return unswitched
    pinned = registry.get_conversation_provider_name(conversation_id) if conversation_id else None
    chosen = registry.current_name(unswitched.provider_name or pinned)
    if not chosen or registry.can_reach(chosen) or registry.held_reason(chosen):
        return unswitched
    model = unswitched.model_name or _model_of_default_chain(registry, fallbacks, chosen)
    for name, hop_model in _configured_hops(fallbacks, chosen, model):
        if await _available(registry, name):
            logger.warning("Provider %s is not registered; using the operator's fallback %s", shown_name(chosen), name)
            return DefaultRoute(name, hop_model)
    return unswitched


async def default_route(
    store: SwitchStore,
    registry: Any,
    fallbacks: Any,
    *,
    provider_name: str | None,
    model_name: str | None,
    conversation_id: str | None = None,
    routed_model: str | None = None,
) -> DefaultRoute:
    """The route of one request. *model_name* is what the caller named; *routed_model* what was picked for it."""
    unswitched = DefaultRoute(provider_name, model_name or routed_model)
    if isinstance(provider_name, TiedProvider):
        return await _held_route(store, unswitched)
    if provider_name or _chosen_elsewhere(registry, conversation_id):
        return await _named_route(registry, fallbacks, unswitched, conversation_id)
    try:
        switch = await store.load()
    except SwitchStoreUnavailable as exc:
        return DefaultRoute(None, unswitched.model_name, failure=str(exc))
    if switch is None:
        return unswitched
    return await _switched_route(registry, fallbacks, switch, model_name)


async def route_request(registry: Any, llm_request: Any, *, named_model: str | None) -> tuple[Any, str | None]:
    """For callers that hand an ``LLMRequest`` to the registry: ``(registry to select with, failure)``.

    While the switch applies the request takes the route's provider and model: *named_model* when the caller
    chose one, else the switch's model or the provider's default.
    """
    route = await default_route(
        shared_switch_store(),
        registry,
        get_fallback_chain_manager(),
        provider_name=None,
        model_name=named_model,
        conversation_id=(llm_request.metadata or {}).get("conversation_id"),
        routed_model=llm_request.model_name,
    )
    if route.switched is not None:
        llm_request.model_name = route.model_name
        llm_request.provider = None
    return route.view(registry), route.failure


async def switch_allows(provider_name: str) -> bool:
    """Whether a path that only serves the configured *provider_name* may still send elsewhere from it."""
    if _chosen_elsewhere(None, None):
        return True
    try:
        switch = await shared_switch_store().load()
    except SwitchStoreUnavailable:
        return False
    return switch is None or switch.provider == provider_name


class ProviderTurnRefused(RuntimeError):
    """This turn cannot be served under the current switch; the message is safe to show."""


async def _turn_switch() -> ProviderSwitch | None:
    """The switch as a turn reads it: one that cannot be read refuses the turn."""
    try:
        return await shared_switch_store().load()
    except SwitchStoreUnavailable as exc:
        raise ProviderTurnRefused(str(exc)) from exc


def _switched_refusal(switched: str, clause: str) -> ProviderTurnRefused:
    return ProviderTurnRefused(
        f"The language model provider was switched to {switched}, which {clause}. "
        "Nothing was sent to another provider; clear the switch to continue."
    )


async def refuse_delegation_while_switched() -> None:
    """Refuse a delegated task while any switch is set: its engines do not follow the switch (#23915)."""
    switch = await _turn_switch()
    if switch is None:
        return
    reason = "delegated tasks do not follow yet" if switch.provider == OLLAMA_ONLY else "chat cannot use yet"
    raise _switched_refusal(switch.provider, reason)


async def ollama_turn_model(chosen: str, *, named: bool) -> str:
    """The model of a turn that posts straight to Ollama; *named* says the caller chose *chosen*.

    A conversation pinned to a provider is not consulted: a workflow turn never used those pins.
    """
    if _chosen_elsewhere(None, None):
        return chosen
    switch = await _turn_switch()
    if switch is None:
        return chosen
    if switch.provider != OLLAMA_ONLY:
        raise _switched_refusal(switch.provider, "chat cannot use yet")
    return chosen if named or not switch.model else switch.model


def refused_turn(refusal: ProviderTurnRefused, stream_callback: Any) -> dict:
    """The graph state of a refused turn: its reason is the turn's error message."""
    message = {"type": "error", "content": str(refusal)}
    if stream_callback:
        stream_callback(message)
    return {"error": str(refusal), "workflow_messages": [message]}


def llm_failure_text(exc: BaseException) -> str:
    """What a failed model call of a turn tells the user: a refusal's own reason, else the generic line."""
    if isinstance(exc, ProviderTurnRefused):
        return str(exc)
    return raised_refusal(exc) or "LLM error: Request failed"


def user_error_text(error: str) -> str:
    """A provider refusal or the switch's own failure as written, else the generic retry message."""
    if shown := shown_refusal(error):
        return shown
    if error.startswith("The language model provider"):
        return error
    return "I encountered an error processing your message. Please try again."


def stream_failure(reason: str) -> RuntimeError:
    """What a stream raises for *reason*: typed when it is a provider refusal, so the person can be shown it."""
    return ProviderRefused(reason) if isinstance(reason, ProviderRefusal) else RuntimeError(reason)


class PinnedProviderChat:
    """``LLMService.chat`` for a model that belongs to one provider: it ties the call to it."""

    def __init__(self, provider_name: str) -> None:
        self._provider_name = TiedProvider(provider_name)

    async def chat(self, **kwargs: Any) -> Any:
        from services.llm_service import get_llm_service  # llm_service imports this module

        return await get_llm_service().chat(provider_name=self._provider_name, **kwargs)


async def active_provider(store: SwitchStore, registry: Any) -> dict:
    """What a default request is served by now, for the status route: the switch, else the selection."""
    try:
        switch = await store.load()
    except SwitchStoreUnavailable:
        logger.warning("The provider switch cannot be read; no active provider is reported", exc_info=True)
        return {"active_provider": "", "switched": False, "switch_error": SWITCH_UNREADABLE}
    if switch is not None:
        return {"active_provider": switch.provider, "switched": True, "switch_error": ""}
    try:
        provider = await registry.get_provider_for_request()
    except AllCredentialsNeedReauthError:
        provider = None
    name = provider.provider_name if provider is not None else ""
    return {"active_provider": name, "switched": False, "switch_error": ""}
