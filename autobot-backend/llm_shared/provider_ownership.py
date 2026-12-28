# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which model providers may be given out, and what to say when the chosen one may not (#23844).

A provider registered inside a package's code is that package's. It is given to nobody while the package is not
enabled, and leaves the registry when the package is unloaded. A request that names such a provider, or one that is
not registered and that the run brought no settings for, is refused with the reason: it is never answered by
another one. Only an operator's own fallback chain may take it elsewhere (``services/llm_default_route.py``).
"""

from __future__ import annotations

from typing import Any, Dict, List

from autobot_shared.llm_provider_names import ProviderRefusal, current_provider_name, former_provider_name, shown_name
from autobot_shared.plugin_attribution import current_plugin, record_reversal, require_capability
from autobot_shared.plugin_sdk.hooks import is_package_running, refresh_plugin_activity
from autobot_shared.status_enums import LLMProvider

from .run_credentials import get_run_credentials

#: Provider name to the setting that registers it, for the refusal text: names of settings, never their values.
_REGISTERED_BY = {
    "ollama": "OLLAMA_URL",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "groq": "GROQ_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "huggingface": "HF_TOKEN",
    "custom_openai": "CUSTOM_OPENAI_BASE_URL",
    "openrouter": "OPENROUTER_API_KEY",
    "nous": "NOUS_API_KEY",
    "vllm": "VLLM_MODEL",
    "vertexai": "VERTEX_AI_PROJECT",
    "bedrock": "AWS_ACCESS_KEY_ID",
}


#: Names settings accept, or once did, that no provider registers under, and what to do about each.
_NOT_PROVIDERS = {
    "local": "names a kind of provider, not one: choose ollama or vllm",
    "custom": "has no provider of its own: an OpenAI-compatible endpoint is custom_openai (CUSTOM_OPENAI_BASE_URL, "
    "read at start)",
    "azure": "has no language model provider in this system",
    "transformers": "has no registered provider in this system",
}
_OLD_NAMES = frozenset({"lmstudio"})


def _base_names() -> frozenset[str]:
    """Names the base knows, registered or not: no package may take one (#23844)."""
    from llm_shared.ephemeral_providers import ephemeral_provider_classes

    return frozenset(ephemeral_provider_classes()) | {p.value for p in LLMProvider} | {"npu_pool"}


def names_a_provider(registry: Any, name: str) -> bool:
    """Whether *name* is a provider's, known to the base or to *registry*, rather than part of a model's name."""
    if name in _base_names() or name in _OLD_NAMES:
        return True
    return isinstance(registry, ProviderOwnership) and (name in registry._providers or name in registry._departed)


class ProviderOwnership:
    """The owner half of ``ProviderRegistry``, which supplies ``_providers``, the caches and ``unregister``."""

    _providers: Dict[str, Any]

    def _init_ownership(self) -> None:
        self._owners: Dict[str, str] = {}
        #: Names a package's provider had before it left, so asking for one is still refused and not passed on.
        self._departed: Dict[str, str] = {}

    def _claim_provider(self, name: str) -> str | None:
        """The package registering *name*, or None for the base.

        Raises:
            PermissionError: a package registers a name that is not its own: the base's, or another package's.
        """
        owner = current_plugin()
        if owner is None:
            return None
        require_capability("llm:call", f"register the provider {name}")
        previous = self._owners.get(name) or self._departed.get(name)
        taken = name in self._providers or name in self._departed
        if (taken and previous != owner) or (previous is None and name in _base_names()):
            raise PermissionError(f"plugin '{owner}' cannot register the provider '{name}', which is not its own")
        return owner

    def _record_owner(self, name: str, owner: str | None) -> None:
        self._departed.pop(name, None)
        if owner is None:
            self._owners.pop(name, None)
            return
        self._owners[name] = owner
        record_reversal(owner, self._remove_package_providers)

    def _release_owner(self, name: str) -> None:
        """Before *name* is removed. A package may remove only its own.

        Raises:
            PermissionError: a package removes a provider it does not own.
        """
        caller = current_plugin()
        if caller is not None and name in self._providers and self._owners.get(name) != caller:
            raise PermissionError(f"plugin '{caller}' cannot remove the provider '{name}', which is not its own")
        if owner := self._owners.pop(name, None):
            self._departed[name] = owner

    def _remove_package_providers(self, owner: str) -> None:
        for name in [n for n, holder in self._owners.items() if holder == owner]:
            self.unregister(name)  # type: ignore[attr-defined]

    def held_reason(self, name: str | None) -> str | None:
        """Why the provider *name* is given to nobody, or None when it may be."""
        if not name:
            return None
        owner = self._owners.get(name)
        if owner is not None:
            return None if is_package_running(owner) else f"package '{owner}', which is not enabled"
        departed = self._departed.get(name)
        return f"package '{departed}', which is not loaded" if departed else None

    def current_name(self, name: str | None) -> str | None:
        """*name* as registered today, unless the run brought its settings under an older name of it."""
        current = current_provider_name(name)
        run = get_run_credentials()
        for used in (name, current, former_provider_name(current)) if run else ():
            if used and run.get_credentials(used):
                return used
        return current

    def can_reach(self, name: str) -> bool:
        """Whether *name* is registered, or the run brought its own settings for it."""
        run = get_run_credentials()
        return name in self._providers or bool(run and run.get_credentials(name))

    def held_names(self) -> frozenset[str]:
        return frozenset(n for n in [*self._owners, *self._departed] if self.held_reason(n))

    def usable_providers(self) -> Dict[str, Any]:
        """The registered providers that may be given out."""
        held = self.held_names()
        return {name: provider for name, provider in self._providers.items() if name not in held}

    def refusal_for(self, chosen: str | None) -> ProviderRefusal | None:
        """What to tell whoever chose *chosen* when it is held, not registered, or not buildable for this run.

        A provider that is registered but down is not refused here: selection moves on from it (#23846).
        """
        name = self.current_name(chosen)
        if not name:
            return None
        if why := self.held_reason(name):
            problem = f"{shown_name(name)} is provided by {why}"
        else:
            problem = self._unobtainable(name)
        if problem is None:
            return None
        return ProviderRefusal(
            f"No language model provider is available: {problem}, and no other provider is used in its place"
        )

    def _unobtainable(self, name: str) -> str | None:
        """Why *name* cannot be had: the run's own settings cannot build it, or it is not registered."""
        run = get_run_credentials()
        if run and (settings := run.get_credentials(name)):
            if self._create_ephemeral_provider(name, settings) is not None:  # type: ignore[attr-defined]
                return None
            built = f"{shown_name(name)} cannot be built from the provider credentials this run brought"
            return f"{built} (provider_credentials)"
        if name in self._providers:
            return None
        if setting := _REGISTERED_BY.get(name):
            return (
                f"{name} is not registered ({setting} registers it; providers are registered at start, "
                "so restart after setting it)"
            )
        label = shown_name(name)
        label = f"'{label}'" if label == name else label
        if reason := _NOT_PROVIDERS.get(name):
            return f"{label} {reason}"
        usable = ", ".join(sorted(shown_name(n) for n in self.usable_providers())) or "none"
        return (
            f"{label} is not a registered provider; change the setting that chose it "
            f"(for the default, AUTOBOT_LLM_PROVIDER) to one of: {usable}"
        )

    def _offered(self, candidates: List[str]) -> List[str]:
        """*candidates* without the held ones."""
        held = self.held_names()
        return [name for name in candidates if name not in held]

    async def _refresh_ownership(self) -> None:
        """Bring package status up to date, only where a package provides anything."""
        if self._owners:
            await refresh_plugin_activity()


def usable_providers(registry: Any) -> Dict[str, Any]:
    """:meth:`ProviderOwnership.usable_providers` of *registry*, or all of them for one that records no owners."""
    return registry.usable_providers() if isinstance(registry, ProviderOwnership) else dict(registry._providers)
