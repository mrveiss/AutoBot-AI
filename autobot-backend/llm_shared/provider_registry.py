# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Provider registry for the multi-provider LLM layer (#1806).

The ProviderRegistry is the single source of truth for which providers are
available at runtime.  It supports:

  - Registration of BaseProvider instances by name
  - Ordered fallback chains (primary → secondary → … )
  - Per-conversation provider override (keyed by conversation_id)
  - Async health check with caching to avoid hammering providers
  - Lazy initialisation of the default provider set from autobot_shared.ssot_config

Usage:

    from llm_shared import get_provider_registry
from autobot_shared.logging_manager import get_logger

    registry = get_provider_registry()
    provider = await registry.get_provider_for_request(
        provider_name="openai",          # optional preference
        conversation_id="conv-abc123",   # optional per-conv override
    )
    response = await provider.chat_completion(request)
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from typing import Any, Dict, List, Optional

from autobot_shared.credential_gated_registry import (
    CredentialGatedRegistry,
    gated_registry_singleton,
)
from autobot_shared.llm_provider_candidates import (
    build_candidate_selection,
    describe_exclusions,
    describe_exhaustion,
)
from autobot_shared.llm_provider_names import former_provider_name
from autobot_shared.logging_manager import get_logger
from autobot_shared.plugin_attribution import registering_for_host
from llm_shared.model_param_registry import apply_model_defaults, apply_prompt_prefix
from llm_shared.models import LLMRequest
from prepared_facts import ProviderRuntimeFact

from .allowed_providers import only_allowed
from .base_provider import BaseProvider
from .npu_pipeline_dispatch import NpuPipelineDispatch
from .provider_degradation import AllCredentialsNeedReauthError, get_degradation_store
from .provider_ownership import ProviderOwnership

logger = get_logger(__name__)

# Per-run credential primitives live in the lightweight run_credentials module
# (GH#9037); re-exported here for backward compatibility.
from .run_credentials import (  # noqa: E402,F401
    RunCredentialContext,
    get_run_credentials,
    set_run_credentials,
)

# Cache health results for 30 s to avoid a health check on every request.
_HEALTH_CACHE_TTL = 30.0

# Provider name used for the NPU worker pool.
_NPU_POOL_PROVIDER_NAME = "npu_pool"


class ProviderRegistry(ProviderOwnership, NpuPipelineDispatch, CredentialGatedRegistry[BaseProvider]):
    """
    Manages the set of available LLM providers with fallback and per-conversation
    overrides.

    Built on ``CredentialGatedRegistry`` (#11664) — shared with the search and
    capability registries. This is a per-process singleton (obtained via
    ``get_provider_registry()``).
    """

    def __init__(self) -> None:
        super().__init__()  # sets self._providers (#11664)
        self._fallback_chain: List[str] = []
        self._conversation_overrides: Dict[str, str] = {}
        # {provider_name: (is_available: bool, checked_at: float)}
        self._health_cache: Dict[str, tuple[bool, float]] = {}
        self._health_lock = asyncio.Lock()
        self._initialized = False
        self._init_ownership()
        self._provider_facts: Dict[str, ProviderRuntimeFact] = {}
        # Optional PipelineDispatcher wired in by set_npu_pipeline_dispatcher() (MVA-1099).
        self._npu_pipeline_dispatcher: Optional[Any] = None
        self._npu_pipeline_enabled: bool = False

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def register(self, provider: BaseProvider) -> None:
        """
        Register a provider instance.

        If a provider with the same name already exists it is replaced and a
        warning is emitted.
        """
        name = provider.provider_name
        if not name:
            raise ValueError("Provider must set provider_name before registration.")
        owner = self._claim_provider(name)
        self._store_entry(name, provider)
        self._record_owner(name, owner)
        self._provider_facts[name] = ProviderRuntimeFact.build_at_startup(name, provider)
        logger.info("Registered provider: %s", name)

    def unregister(self, name: str) -> None:
        """Remove a provider from the registry."""
        self._release_owner(name)
        if name in self._providers:
            del self._providers[name]
            self._health_cache.pop(name, None)
            self._provider_facts.pop(name, None)
            logger.info("Unregistered provider: %s", name)

    def set_fallback_chain(self, chain: List[str]) -> None:
        """
        Define the ordered list of provider names to try when no explicit
        provider is requested.  Local providers should appear before cloud
        providers to honour the local-first philosophy.
        """
        self._fallback_chain = list(chain)
        logger.info("Provider fallback chain: %s", chain)

    # ------------------------------------------------------------------
    # Per-conversation overrides
    # ------------------------------------------------------------------

    def set_conversation_provider(self, conversation_id: str, provider_name: str) -> None:
        """Pin a specific provider for a given conversation."""
        self._conversation_overrides[conversation_id] = provider_name
        logger.debug("Conversation %s pinned to provider %s", conversation_id, provider_name)

    def clear_conversation_provider(self, conversation_id: str) -> None:
        """Remove the per-conversation provider override."""
        self._conversation_overrides.pop(conversation_id, None)

    def get_conversation_provider_name(self, conversation_id: str) -> str | None:
        """Return the provider name pinned to this conversation, or None."""
        return self._conversation_overrides.get(conversation_id)

    async def _resolve_org_provider(self, org_id: str | None) -> str | None:
        """Return the org's persisted provider preference, or None (Issue #4451).

        Safe to call even when the knowledge Redis DB is unavailable — errors
        are swallowed and ``None`` is returned so the existing fallback chain
        still applies.
        """
        if org_id is None:
            return None
        try:
            from services.knowledge.org_knowledge_config import (
                get_org_knowledge_config_service,
            )

            cfg = await get_org_knowledge_config_service().get(org_id)
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("Per-org provider lookup failed for %s: %s", org_id, exc)
            return None
        return cfg.llm_provider if cfg else None

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------

    async def _check_health_cached(self, name: str) -> bool:
        """Check provider availability with a 30-second in-process cache."""
        now = time.monotonic()
        cached = self._health_cache.get(name)
        if cached and (now - cached[1]) < _HEALTH_CACHE_TTL:
            return cached[0]
        provider = self._providers.get(name)
        if provider is None:
            return False
        try:
            available = await provider.is_available()
        except Exception as exc:
            logger.warning("Health check for %s raised: %s", name, exc)
            available = False
        if self._providers.get(name) is not provider:  # removed or replaced meanwhile: the answer is about neither
            return False
        # #11498: is_available() is a cheap ping that can pass while completions
        # consistently fail. If this provider's completion breaker is OPEN and
        # still cooling, treat it as unavailable so selection routes to the
        # fallback chain instead of repeatedly picking a fail-fasting provider.
        if available and self._completion_breaker_is_rejecting(name):
            available = False
        async with self._health_lock:
            self._health_cache[name] = (available, now)
        return available

    @staticmethod
    def _completion_breaker_is_rejecting(name: str) -> bool:
        """True when *name*'s ``{name}_service`` completion breaker is OPEN and
        cooling (#11498). Read-only lookup — never creates a breaker."""
        from autobot_shared.circuit_breaker import get_circuit_breaker_manager

        breaker = get_circuit_breaker_manager().circuit_breakers.get(f"{name}_service")
        return breaker is not None and breaker.is_rejecting

    async def health_check_all(self) -> Dict[str, bool]:
        """
        Run availability checks for every registered provider in parallel.

        Returns a dict of {provider_name: is_available}.
        """
        await self._refresh_ownership()
        names = list(self.usable_providers())
        results = await asyncio.gather(
            *[self._check_health_cached(n) for n in names],
            return_exceptions=False,
        )
        return dict(zip(names, results))

    # ------------------------------------------------------------------
    # Model parameter injection (#3257)
    # ------------------------------------------------------------------

    @staticmethod
    def enrich_request(request: LLMRequest, provider_name: str) -> LLMRequest:
        """
        Merge per-model api_kwargs and prompt_prefix from the YAML registry into *request*.

        YAML defaults are applied first; caller-supplied
        ``request.metadata["api_kwargs"]`` always wins.  When a ``prompt_prefix``
        is configured for the model, it is prepended to the first user turn in
        ``request.messages`` (separated by a newline).  The request object is
        mutated in-place and also returned for convenience.

        Args:
            request:       The LLMRequest to enrich.
            provider_name: The provider that will handle the request.

        Returns:
            The same (mutated) request.
        """
        model = request.model_name or ""
        caller_kwargs: Dict[str, Any] = request.metadata.get("api_kwargs") or {}
        merged = apply_model_defaults(model, provider_name, caller_kwargs)
        request.metadata["api_kwargs"] = merged
        apply_prompt_prefix(model, request.messages)
        return request

    # ------------------------------------------------------------------
    # Provider selection
    # ------------------------------------------------------------------

    def _create_ephemeral_provider(
        self,
        provider_name: str,
        runtime_credentials: Dict[str, Any],
    ) -> BaseProvider | None:
        """Create a temporary provider instance with runtime credentials (GH#9037).

        Args:
            provider_name: Name of the provider to instantiate.
            runtime_credentials: Settings dict with API keys, base URLs, etc.

        Returns:
            Ephemeral provider instance, or None if the type is unknown or the settings cannot build one.
        """
        from llm_shared.ephemeral_providers import ephemeral_provider_classes

        classes = ephemeral_provider_classes()  # one is still listed under the name it had before a rename
        provider_class = classes.get(provider_name) or classes.get(former_provider_name(provider_name))
        if provider_class is None:
            logger.warning("Unknown provider for ephemeral instantiation: %s", provider_name)
            return None

        try:
            # Instantiate provider with runtime credentials
            provider = provider_class(settings={**runtime_credentials, "scoped_credentials": True})
            logger.info(
                "Created ephemeral provider: %s (credentials from run context)",
                provider_name,
            )
            return provider
        except Exception as exc:
            logger.error("Failed to create ephemeral provider %s: %s", provider_name, exc)
            return None

    async def get_provider(self, name: str) -> BaseProvider | None:
        """The named provider if registered and available, else None.

        A run's own settings for *name* give a provider built from them, or None when they cannot build one.
        """
        name = self.current_name(name)
        run_ctx = get_run_credentials()  # runtime credential override (GH#9037)
        runtime_creds = run_ctx.get_credentials(name) if run_ctx else None
        if runtime_creds:
            ephemeral = self._create_ephemeral_provider(name, runtime_creds)
            if ephemeral:
                logger.debug("Using ephemeral provider %s with runtime credentials", name)
            return ephemeral or None  # never the operator's provider for a run that brought its own (#22652)

        await self._refresh_ownership()
        if why := self.held_reason(name):
            logger.warning("Provider %s belongs to %s", name, why)
            return None
        provider = self._providers.get(name)
        if provider is None:
            logger.debug("Provider not found: %s", name)
            return None
        if not await self._check_health_cached(name):
            logger.warning("Provider %s is unavailable", name)
            return None
        # Its package may have been disabled or unloaded, or the name registered anew, during the check above.
        return provider if self._providers.get(name) is provider and not self.held_reason(name) else None

    @staticmethod
    async def _screen_candidates(candidates: List[str], model_name: str | None) -> tuple[List[str], set[str], bool]:
        """Split *candidates* by degradation state: ``(selectable, degraded, all_degraded)``.

        A dead credential (``needs_reauth``, #15022) is never selectable --
        not even when every candidate is one; that raises
        ``AllCredentialsNeedReauthError``. Only TRANSIENT marks take part in
        the #11519 fall-through: when all remaining candidates are degraded
        they are tried anyway rather than returning None.
        """
        degradation = get_degradation_store()
        reauth = {n for n in candidates if await degradation.needs_reauth(n, model_name)}
        if candidates and reauth == set(candidates):
            logger.error("degradation: all %d candidates need re-auth: %s", len(candidates), sorted(reauth))
            raise AllCredentialsNeedReauthError(candidates)
        selectable = [n for n in candidates if n not in reauth]
        degraded = {n for n in selectable if await degradation.is_degraded(n, model_name)}
        all_degraded = bool(selectable) and degraded == set(selectable)
        if all_degraded:
            logger.warning("degradation: all %d candidates degraded — proceeding anyway", len(selectable))
        return selectable, degraded, all_degraded

    async def _candidate_selection(self, provider_name: str | None, conversation_id: str | None, org_id: str | None):
        """The candidates in priority order (rules in autobot_shared/llm_provider_candidates.py).

        Also says whether a refusal was logged, which leaves no candidates.
        """
        await self._refresh_ownership()
        provider_name = self.current_name(provider_name)
        pinned = self.current_name(self._conversation_overrides.get(conversation_id)) if conversation_id else None
        org_preference = self.current_name(await self._resolve_org_provider(org_id))  # Issue #4451
        selection = build_candidate_selection(
            explicit=provider_name,
            conversation_preference=pinned,
            org_preference=org_preference,
            chain=self._fallback_chain,
            registered=self._providers,
        )
        # A provider the request or conversation named is refused when it cannot be given; an organisation's
        # preference only when a package holds it (#17223 decides the rest).
        named = provider_name or pinned
        why = self.refusal_for(named or (org_preference if self.held_reason(org_preference) else None))
        if why:
            logger.error("%s", why)
        return replace(selection, candidates=[] if why else self._offered(selection.candidates)), bool(why)

    async def operator_candidates(
        self, provider_name: str | None = None, conversation_id: str | None = None, model_name: str | None = None
    ) -> List[BaseProvider]:
        """The operator's providers :meth:`get_provider_for_request` could give for the same arguments (#23874).

        Without those that need re-auth, and those a run brought its own settings for: neither is ever given.
        """
        selection, _ = await self._candidate_selection(provider_name, conversation_id, None)
        run_ctx = get_run_credentials()
        degradation = get_degradation_store()
        asked = [
            name
            for name in only_allowed(selection.candidates)
            if not (run_ctx and run_ctx.get_credentials(name)) and not await degradation.needs_reauth(name, model_name)
        ]
        # A package may have been disabled or unloaded during those awaits.
        return [provider for name in self._offered(asked) if (provider := self._providers.get(name)) is not None]

    async def get_provider_for_request(
        self,
        provider_name: str | None = None,
        conversation_id: str | None = None,
        request: LLMRequest | None = None,
        org_id: str | None = None,
    ) -> BaseProvider | None:
        """
        Return the best provider for a request, applying:

        1. Explicit ``provider_name`` argument (highest priority)
        2. Per-conversation override from ``conversation_id``
        3. Per-org persisted config via ``org_id`` (Issue #4451)
        4. Fallback chain order
        5. Any remaining registered provider

        When *request* is supplied, per-model api_kwargs from the YAML registry
        are merged into ``request.metadata["api_kwargs"]`` before returning
        (caller-supplied values always win).  See ``enrich_request()``.

        Returns None when every permitted provider is unreachable, or when the
        configured order permits none of the registered providers -- two different
        failures, distinguished in the log line rather than in the return value.

        Raises ``AllCredentialsNeedReauthError`` when every permitted candidate holds a
        known-dead credential (``needs_reauth``, #15022). That mark never expires, so
        retrying it is a guaranteed failed round-trip; callers can tell it apart from
        the capacity-style ``None``.
        """
        selection, refused = await self._candidate_selection(provider_name, conversation_id, org_id)
        candidates: List[str] = only_allowed(selection.candidates)  # private content: see allowed_providers
        if held_out := describe_exclusions(selection):
            logger.debug("%s", held_out)

        primary = candidates[0] if candidates else None
        model_name: str | None = request.model_name if request else None
        candidates, degraded_set, all_degraded = await self._screen_candidates(candidates, model_name)

        degraded_skipped: list[str] = []
        for name in candidates:
            if name in degraded_set and not all_degraded:
                logger.debug("degradation: skipping degraded provider %s", name)
                degraded_skipped.append(name)
                continue
            provider = await self.get_provider(name)
            if provider is not None:
                if request is not None:
                    self.enrich_request(request, name)
                    # Record the resolved provider so the fallback coordinator
                    # marks the provider actually used, not the (possibly
                    # absent) one on the request (#11519).
                    request.metadata["selected_provider"] = name
                    # Attach observability field so callers know what was skipped.
                    if degraded_skipped:
                        request.metadata["degraded_skipped"] = degraded_skipped
                if name != primary:
                    logger.debug(
                        "Fallback chain selected non-primary provider: %s (preferred: %s)",
                        name,
                        primary,
                    )
                # NPU pipeline hook (MVA-1099): when the chosen provider is the
                # NPU pool and the model is oversized for a single worker, route
                # through PipelineDispatcher instead.
                if name == _NPU_POOL_PROVIDER_NAME and await self._should_use_npu_pipeline(request):
                    logger.info(
                        "NPU pipeline dispatch activated for model_bytes=%s",
                        request.metadata.get("npu_model_bytes") if request else "n/a",
                    )
                    return self._npu_pipeline_dispatcher  # type: ignore[return-value]
                return provider

        if not refused:  # the refusal already said why
            logger.error("%s", describe_exhaustion(selection))
        return None

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def get_provider_by_name(self, name: str) -> BaseProvider | None:
        """Return the registered provider with the given name, or None (#5132).

        This is the public accessor for ``_providers``; callers should use this
        instead of accessing the private attribute directly.
        """
        return None if self.held_reason(name) else self._get_entry(name)

    def get_provider_facts(self) -> Dict[str, ProviderRuntimeFact]:
        """Return a snapshot of pre-computed provider capability facts (#7370)."""
        held = self.held_names()
        return {name: fact for name, fact in self._provider_facts.items() if name not in held}

    def list_providers(self) -> List[Dict[str, object]]:
        """Return a serialisable summary of registered providers."""
        return [
            {
                "name": name,
                "class": type(p).__name__,
            }
            for name, p in self.usable_providers().items()
        ]

    def get_stats(self) -> Dict[str, object]:
        """Aggregate stats across all registered providers."""
        return {
            "providers": {n: p.get_stats() for n, p in self.usable_providers().items()},
            "fallback_chain": list(self._fallback_chain),
        }


def _populate_default_providers(registry: ProviderRegistry) -> None:
    """
    Register provider instances based on available configuration.

    Providers are registered only when they are enabled and (for cloud
    providers) when an API key is found.  Missing optional dependencies are
    handled gracefully so the application always starts.

    The chain the registry stores is ``AUTOBOT_LLM_PROVIDER_ORDER`` applied to
    the registration order, not the registration order itself (#15500): the
    order a provider is built in must not decide which one serves a request.

    The registrations themselves live in ``llm_shared.providers.bootstrap``,
    which also records why that module sits under ``providers/`` and why its
    import placements are the way they are. Imported here at call time, as
    every provider import in this function always was, so a provider module
    that cannot import fails the population rather than the module load.
    """
    from autobot_shared.llm_provider_order import apply_configured_order
    from llm_shared.providers.bootstrap import register_default_providers

    with registering_for_host():  # the base's providers, whichever code asked for the registry first
        registry.set_fallback_chain(apply_configured_order(register_default_providers(registry)))


# ---------------------------------------------------------------------------
# Singleton accessor
# ---------------------------------------------------------------------------


# Process-level ProviderRegistry singleton: the first caller triggers lazy
# initialisation of default providers from the SSOT config. Population
# failures are logged, never raised (see gated_registry_singleton, #11664).
def _skip_unregistered_hops(registry: ProviderRegistry) -> None:
    """The shipped fallback chains skip what the process's registry cannot reach (#23844)."""
    from llm_shared.fallback_chain import get_fallback_chain_manager

    get_fallback_chain_manager().skip_unregistered(registry.can_reach)


get_provider_registry = gated_registry_singleton(
    ProviderRegistry,
    _populate_default_providers,
    log=logger,
    post_populate=_skip_unregistered_hops,
)


__all__ = [
    "ProviderRegistry",
    "get_provider_registry",
    "RunCredentialContext",
    "set_run_credentials",
    "get_run_credentials",
]
