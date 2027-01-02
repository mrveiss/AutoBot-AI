# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Model fallback chain manager — auto-route to backup models on quota/rate limit.

GH#8998: When a primary model returns 429 or quota exceeded, automatically
try fallback models in sequence before failing.

Design:
  - Fallback chains are configurable per provider
  - Chains can span multiple providers (e.g., Claude → OpenAI → Ollama)
  - Exhausted chains fall back to the existing retry-with-backoff logic
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Callable, Dict, List, NamedTuple, Optional

from autobot_shared.llm_provider_names import current_provider_name
from autobot_shared.llm_provider_order import ORDER_ENV_VAR, provider_is_permitted
from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton
from autobot_shared.ssot_claude_models import (
    CLAUDE_FABLE,
    CLAUDE_HAIKU,
    CLAUDE_OPUS,
    CLAUDE_SONNET,
    legacy_claude_model,
    resolve_claude_model,
)
from autobot_shared.ssot_constants import (
    ANTHROPIC_CLAUDE3_OPUS_DATED,
    ANTHROPIC_CLAUDE_OPUS4_6,
    ANTHROPIC_CLAUDE_SONNET4,
    ANTHROPIC_CLAUDE_SONNET4_6,
)

logger = get_logger(__name__)


#: 4.x / 3.x IDs the Anthropic provider still lists. Each keeps a default chain (a listed model never loses its
#: fallback): an Opus-tier ID falls to the current Sonnet then Haiku, a Sonnet-tier ID to the current Haiku.
_LISTED_LEGACY_OPUS = (ANTHROPIC_CLAUDE_OPUS4_6, ANTHROPIC_CLAUDE3_OPUS_DATED)
_LISTED_LEGACY_SONNET = (ANTHROPIC_CLAUDE_SONNET4_6, ANTHROPIC_CLAUDE_SONNET4)


ENV_CHAIN_PREFIX = "AUTOBOT_FALLBACK_CHAIN_"
#: JSON object ``{"<model name verbatim>": "<fallback spec>"}``; for names an env var name cannot spell (#20273).
ENV_CHAINS_JSON = "AUTOBOT_FALLBACK_CHAINS"


def _json_chain_specs() -> Dict[str, str]:
    """The ``{model: spec}`` pairs of ``AUTOBOT_FALLBACK_CHAINS``; empty (and logged) when unset or malformed."""
    raw = os.environ.get(ENV_CHAINS_JSON, "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        logger.error("%s is not valid JSON, ignored: %s", ENV_CHAINS_JSON, exc)
        return {}
    if not isinstance(parsed, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()):
        logger.error('%s must be a JSON object of {"model": "fallback,spec"} strings, ignored', ENV_CHAINS_JSON)
        return {}
    _warn_collapsed_names(parsed)
    return parsed


def _warn_collapsed_names(parsed: Dict[str, str]) -> None:
    """Warn for each lower-cased name that two or more keys of *parsed* share; the later key wins."""
    seen: Dict[str, str] = {}
    for key in parsed:
        lowered = key.lower()
        if lowered in seen:
            logger.warning(
                "%s: keys %r and %r are the same model name (%r); the later one wins",
                ENV_CHAINS_JSON,
                seen[lowered],
                key,
                lowered,
            )
        seen[lowered] = key


def _canonical_model(name: str, env_key: str, provider: Optional[str] = None) -> str:
    """*name* as the current model ID: a legacy short name (see ``LEGACY_CLAUDE_KEYS``) or a tier alias is mapped.

    Only for a Claude context: a hop that names another provider (``ollama:opus``) keeps its own model name.

    A legacy name is still honoured so an update keeps an operator's configured chain, with a
    deprecation warning naming the variable to change (#20884).
    """
    if provider and provider.lower() != "anthropic":
        return name
    current = legacy_claude_model(name)
    if current is None:
        return resolve_claude_model(name)
    logger.warning(
        "%s: model name %r is deprecated and was mapped to %r; update the variable to the new name",
        env_key,
        name,
        current,
    )
    return current


class FallbackHop(NamedTuple):
    """The next model of a chain, and whether the operator wrote the chain it came from (#19753)."""

    model: str
    provider: Optional[str]
    operator_configured: bool


@dataclass
class FallbackChain:
    """Defines a fallback chain for a primary model."""

    primary_model: str
    fallback_models: List[str]
    primary_provider: Optional[str] = None
    fallback_providers: Optional[List[str]] = None
    #: True only for a chain read from ``AUTOBOT_FALLBACK_CHAIN_*``: the operator's consent to its hops.
    operator_configured: bool = False

    def get_next_fallback(self, current_model: str) -> Optional[tuple[str, Optional[str]]]:
        """
        Get the next fallback model after the current one.

        Args:
            current_model: The model that just failed.

        Returns:
            Tuple of (next_model, next_provider) or None if chain exhausted.
        """
        if current_model.lower() == self.primary_model.lower():
            # Primary failed, try first fallback
            if self.fallback_models:
                next_model = self.fallback_models[0]
                next_provider = self.fallback_providers[0] if self.fallback_providers else None
                return next_model, next_provider
            return None

        # Check if we're in the fallback chain
        try:
            idx = self.fallback_models.index(current_model)
            if idx < len(self.fallback_models) - 1:
                # There's a next fallback
                next_model = self.fallback_models[idx + 1]
                next_provider = (
                    self.fallback_providers[idx + 1]
                    if self.fallback_providers and idx + 1 < len(self.fallback_providers)
                    else None
                )
                return next_model, next_provider
        except ValueError:
            # Current model not in chain
            pass

        return None


class FallbackChainManager:
    """
    Manages fallback chains for LLM models.

    Fallback chains allow graceful degradation when a primary model hits
    rate limits or quota caps.
    """

    #: Set by :meth:`skip_unregistered`. None: nothing is known about what is registered, so no hop is skipped for
    #: that here; the provider order still applies, and the registry refuses a hop it cannot give.
    _reachable: Optional[Callable[[str], bool]] = None

    def __init__(self) -> None:
        self._chains: Dict[str, FallbackChain] = {}
        self._load_default_chains()
        self._load_env_chains()

    def _load_default_chains(self) -> None:
        """Load default fallback chains for common models."""
        self._load_anthropic_default_chains()

        # OpenAI GPT fallback chain
        self.register_chain(
            FallbackChain(
                primary_model="gpt-4",
                fallback_models=["gpt-4o", "gpt-4o-mini"],
                primary_provider="openai",
                fallback_providers=["openai", "openai"],
            )
        )

        self.register_chain(
            FallbackChain(
                primary_model="gpt-4o",
                fallback_models=["gpt-4o-mini"],
                primary_provider="openai",
                fallback_providers=["openai"],
            )
        )

        # Cross-provider fallback: expensive cloud → cheaper cloud → local
        self.register_chain(
            FallbackChain(
                primary_model=f"{CLAUDE_OPUS}-cross",
                fallback_models=["gpt-4o", "ollama/llama3"],
                primary_provider="anthropic",
                fallback_providers=["openai", "ollama"],
            )
        )

        logger.info("Loaded %d default fallback chains", len(self._chains))

    def _load_anthropic_default_chains(self) -> None:
        """Default chains for every Claude model the provider lists: current tiers and still-listed older IDs."""
        # Anthropic Claude fallback chain
        self.register_chain(
            FallbackChain(
                primary_model=CLAUDE_FABLE,
                fallback_models=[CLAUDE_OPUS, CLAUDE_SONNET, CLAUDE_HAIKU],
                primary_provider="anthropic",
                fallback_providers=["anthropic", "anthropic", "anthropic"],
            )
        )

        self.register_chain(
            FallbackChain(
                primary_model=CLAUDE_OPUS,
                fallback_models=[CLAUDE_SONNET, CLAUDE_HAIKU],
                primary_provider="anthropic",
                fallback_providers=["anthropic", "anthropic"],
            )
        )

        self.register_chain(
            FallbackChain(
                primary_model=CLAUDE_SONNET,
                fallback_models=[CLAUDE_HAIKU],
                primary_provider="anthropic",
                fallback_providers=["anthropic"],
            )
        )

        for legacy in _LISTED_LEGACY_OPUS:
            self.register_chain(
                FallbackChain(
                    primary_model=legacy,
                    fallback_models=[CLAUDE_SONNET, CLAUDE_HAIKU],
                    primary_provider="anthropic",
                    fallback_providers=["anthropic", "anthropic"],
                )
            )
        for legacy in _LISTED_LEGACY_SONNET:
            self.register_chain(
                FallbackChain(
                    primary_model=legacy,
                    fallback_models=[CLAUDE_HAIKU],
                    primary_provider="anthropic",
                    fallback_providers=["anthropic"],
                )
            )

    def _load_env_chains(self) -> None:
        """
        Load fallback chains from environment variables.

        Env format:
          AUTOBOT_FALLBACK_CHAIN_<PRIMARY_MODEL>=fallback1,fallback2,fallback3

        Provider can be specified with provider:model format:
          AUTOBOT_FALLBACK_CHAIN_OPUS=anthropic:sonnet,openai:gpt-4o

        A model name an env var name cannot spell (a ``.`` or ``:``) goes in the JSON object
        ``AUTOBOT_FALLBACK_CHAINS`` instead, keyed by the name verbatim (#20273).

        A Claude tier alias (opus / sonnet / haiku / fable), as the primary key or a fallback,
        is resolved to its pinned ID from ``autobot_shared.ssot_claude_models`` (#20884).
        """
        for key, value in os.environ.items():
            if key.startswith(ENV_CHAIN_PREFIX):
                name = key[len(ENV_CHAIN_PREFIX) :].lower().replace("_", "-")
                self._register_env_chain(name, value, key)
        for name, value in _json_chain_specs().items():
            self._register_env_chain(name, value, ENV_CHAINS_JSON)

    def _register_env_chain(self, primary_name: str, spec: str, source: str) -> None:
        """Register the operator chain *spec* (``[provider:]model,...``) for *primary_name*, read from *source*."""
        fallback_spec = spec.strip()
        if not fallback_spec:
            return
        primary_model_key = _canonical_model(primary_name, source)
        fallback_models = []
        fallback_providers = []
        for part in fallback_spec.split(","):
            part = part.strip()
            if ":" in part:
                provider, model = part.split(":", 1)
                provider = current_provider_name(provider.strip())
                fallback_providers.append(provider)
                fallback_models.append(_canonical_model(model.strip(), source, provider))
            else:
                fallback_providers.append(None)  # type: ignore[arg-type]
                fallback_models.append(_canonical_model(part, source))
        self.register_chain(
            FallbackChain(
                primary_model=primary_model_key,
                fallback_models=fallback_models,
                fallback_providers=fallback_providers if any(fallback_providers) else None,
                operator_configured=True,
            )
        )
        logger.info("Loaded env fallback chain for %s: %s", primary_model_key, " → ".join(fallback_models))

    def register_chain(self, chain: FallbackChain) -> None:
        """Register a fallback chain."""
        self._chains[chain.primary_model.lower()] = chain

    def get_chain(self, model: str) -> Optional[FallbackChain]:
        """Get fallback chain for a model."""
        return self._chains.get(model.lower())

    def skip_unregistered(self, reachable: Callable[[str], bool]) -> None:
        """Skip a shipped chain's hop to a provider *reachable* says no to; an operator's hops are kept (#23844)."""
        self._reachable = reachable

    def _may_hop(self, chain: FallbackChain, provider: str) -> bool:
        if not provider_is_permitted(provider):
            return False
        return chain.operator_configured or self._reachable is None or self._reachable(provider)

    def _first_permitted(self, chain: FallbackChain, current: str) -> Optional[FallbackHop]:
        """Advance through *chain* from *current* to the first permitted hop.

        A cross-provider hop is part of the generation path, so a provider the
        configured order holds out of the fallback chain must not be reachable
        through one either (#15500) -- otherwise the order shuts the front door
        and a model hop lets the provider back in, which is exactly what
        #15494's ``full_provider`` mode forbids. A hop naming no provider
        inherits the request's own and is left alone.

        ``seen`` is a cycle guard, not bookkeeping: chains are keyed by model
        and looked up by position, so a chain listing a model twice would hand
        back the same successor forever.
        """
        seen: set[str] = set()
        model = current
        while True:
            hop = chain.get_next_fallback(model)
            if hop is None:
                return None
            model, provider = hop
            if model in seen:
                return None
            seen.add(model)
            if provider is None or self._may_hop(chain, provider):
                return FallbackHop(model, provider, chain.operator_configured)
            why = "not registered, or held out of the chain by " + ORDER_ENV_VAR
            logger.debug("Fallback hop %s via %s skipped: %s", model, provider, why)

    def get_next_fallback(
        self, current_model: str, current_provider: Optional[str] = None
    ) -> Optional[tuple[str, Optional[str]]]:
        """
        Get the next fallback model for the given current model.

        Args:
            current_model: The model that just failed with rate limit.
            current_provider: The provider of the current model (optional).

        Returns:
            Tuple of (next_model, next_provider) or None if no fallback available.
        """
        hop = self.get_next_hop(current_model, current_provider)
        return None if hop is None else (hop.model, hop.provider)

    def get_next_hop(self, current_model: str, current_provider: Optional[str] = None) -> Optional[FallbackHop]:
        """Like :meth:`get_next_fallback`, plus whether the operator wrote the chain the hop came from (#19753)."""
        # Try exact match first
        chain = self.get_chain(current_model)
        if chain:
            return self._first_permitted(chain, current_model)

        # Try provider:model format
        if current_provider:
            qualified_name = f"{current_provider}:{current_model}"
            chain = self.get_chain(qualified_name)
            if chain:
                return self._first_permitted(chain, qualified_name)

        # Mid-chain hop (#11687): chains are keyed by PRIMARY model only, so a
        # fallback model that itself rate-limits resolves no chain and
        # multi-hop fallback dies after the first hop. Find the chain that
        # lists current_model as a fallback and continue from there —
        # FallbackChain.get_next_fallback already handles mid-chain positions.
        needle = current_model.lower()
        for chain in self._chains.values():
            for fb_model in chain.fallback_models:
                if fb_model.lower() == needle:
                    return self._first_permitted(chain, fb_model)

        return None

    def operator_chains(self) -> List[FallbackChain]:
        """The chains an operator wrote (``AUTOBOT_FALLBACK_CHAIN_*``), without the built-in defaults."""
        return [chain for chain in self._chains.values() if chain.operator_configured]

    def list_chains(self) -> Dict[str, List[str]]:
        """List all registered fallback chains."""
        return {primary: chain.fallback_models for primary, chain in self._chains.items()}


# Global singleton instance
get_fallback_chain_manager = lazy_singleton(FallbackChainManager)


__all__ = ["FallbackChain", "FallbackChainManager", "FallbackHop", "get_fallback_chain_manager"]
