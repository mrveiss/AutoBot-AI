# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which package each registered model provider belongs to (#23844).

A provider registered inside a package's code is that package's. It is given to nobody while the package is not
enabled, and leaves the registry when the package is unloaded. A request that names such a provider is refused,
with the reason: it is never answered by another one.
"""

from __future__ import annotations

from typing import Any, Dict, List

from autobot_shared.plugin_attribution import current_plugin, record_reversal
from autobot_shared.plugin_sdk.hooks import is_package_running, refresh_plugin_activity
from autobot_shared.status_enums import LLMProvider


def _base_names() -> frozenset[str]:
    """Names the base knows, registered or not: no package may take one (#23844)."""
    from llm_shared.ephemeral_providers import ephemeral_provider_classes

    return frozenset(ephemeral_provider_classes()) | {p.value for p in LLMProvider} | {"npu_pool"}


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

    def held_names(self) -> frozenset[str]:
        return frozenset(n for n in [*self._owners, *self._departed] if self.held_reason(n))

    def usable_providers(self) -> Dict[str, Any]:
        """The registered providers that may be given out."""
        held = self.held_names()
        return {name: provider for name, provider in self._providers.items() if name not in held}

    def refusal_for(self, chosen: str | None) -> str | None:
        """What to tell whoever chose *chosen* when it is held."""
        why = self.held_reason(chosen)
        if why is None:
            return None
        return (
            f"No language model provider is available: {chosen} is provided by {why}, "
            "and no other provider is used in its place"
        )

    def _offered(self, candidates: List[str], chosen: str | None) -> List[str]:
        """*candidates* without the held ones; none at all when the chosen provider is held."""
        if self.held_reason(chosen):
            return []
        held = self.held_names()
        return [name for name in candidates if name not in held]

    async def _refresh_ownership(self) -> None:
        """Bring package status up to date, only where a package provides anything."""
        if self._owners:
            await refresh_plugin_activity()


def held_names(registry: Any) -> frozenset[str]:
    """:meth:`ProviderOwnership.held_names` of *registry*, empty for one that records no owners."""
    return registry.held_names() if isinstance(registry, ProviderOwnership) else frozenset()
