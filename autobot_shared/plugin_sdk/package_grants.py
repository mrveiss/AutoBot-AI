# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a package is granted when it loads (#17459).

A package under a trusted built-in root is granted what it declares. Every other package is granted what an
administrator approved, as far as it still declares it: what an update adds waits for an administrator again.
The host says where approvals are recorded (``capabilities.set_grant_source``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path

from .base import PluginManifest
from .capabilities import CapabilityChecker, PluginCapability
from .credential_binding import CredentialUnavailableError, is_under_trusted_root


async def grant_on_load(manifest: PluginManifest, plugin_dir: Path | None, trusted_roots: Iterable[Path]) -> None:
    """Make *manifest*'s package subject to its grants, before any of its code runs."""
    trusted = plugin_dir is not None and is_under_trusted_root(plugin_dir, trusted_roots)
    await CapabilityChecker().admit(manifest.name, manifest.capabilities, trusted=trusted)


def gated_resolver(plugin_name: str, resolver: Callable[[str], str] | None) -> Callable[[str], str] | None:
    """*resolver* for a package granted ``system:env``; for another, one that refuses every key.

    Not None for a refused package: with no resolver a :class:`CredentialSlot` reads the environment.
    """
    if resolver is None:
        return None
    if CapabilityChecker().permits(plugin_name, PluginCapability.SYSTEM_ENV, "receive the credential resolver"):
        return resolver

    def refused(key: str) -> str:
        raise CredentialUnavailableError(f"'{key}' is withheld: the package is not granted system:env")

    return refused
