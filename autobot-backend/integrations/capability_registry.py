# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
IntegrationCapability Registry for messaging and voice integrations (#11524).

Maps capability names to registered implementations. Consumers resolve by
capability, never by concrete class — eliminating vendor-branching.

Built on ``autobot_shared.credential_gated_registry.CredentialGatedRegistry``
(#11664), shared with ``agent_loop.search.registry.SearchProviderRegistry`` and
``llm_shared.provider_registry.ProviderRegistry``:

- Providers declare which capabilities they satisfy at registration time.
- Absent-capability queries return an empty list (never raise).
- Thread-safe singleton populated lazily on first use via
  ``get_capability_registry()``.

Usage::

    from integrations.capability_registry import MESSAGING, get_capability_registry

    registry = get_capability_registry()
    impls = registry.resolve(MESSAGING)
    if impls:
        await impls[0].send_message(channel_id, text)
"""

from __future__ import annotations

import importlib
import logging
from enum import Enum
from typing import Any

from autobot_shared.credential_gated_registry import (
    CredentialGatedRegistry,
    gated_registry_singleton,
)

logger = logging.getLogger(__name__)


class IntegrationCapability(str, Enum):
    """Well-known capability names (#11664).

    ``str`` mixin keeps members interchangeable with the plain strings they
    replace (equality, hashing, dict keys).
    """

    MESSAGING = "messaging"
    TTS = "tts"
    STT = "stt"

    __str__ = str.__str__  # render as the bare value in logs / f-strings


# Backward-compatible module constants — use these instead of bare strings.
MESSAGING = IntegrationCapability.MESSAGING
TTS = IntegrationCapability.TTS
STT = IntegrationCapability.STT


class CapabilityRegistry(CredentialGatedRegistry[list[Any]]):
    """Registry mapping capability names → ordered list of implementations.

    Registration order is preserved; first-registered is first-resolved.
    """

    def register(self, capability: str, impl: Any) -> None:
        """Register *impl* under *capability*.

        Args:
            capability: IntegrationCapability name constant (e.g. ``MESSAGING``).
            impl:       Any object satisfying the corresponding Protocol.
        """
        bucket = self._providers.setdefault(capability, [])
        bucket.append(impl)
        logger.debug(
            "Registered %s as capability=%s (total=%d)",
            type(impl).__name__,
            capability,
            len(bucket),
        )

    def resolve(self, capability: str) -> list[Any]:
        """Return all registered implementations for *capability*.

        Returns an empty list (never raises) when capability is absent.

        Args:
            capability: IntegrationCapability name to look up.
        """
        return list(self._get_entry(capability) or [])

    def capabilities(self) -> list[str]:
        """Return registered capability names in insertion order."""
        return self._entry_names()


#: The vault name behind each messaging provider's bot token (#22628).
_MESSAGING_TOKEN_ENV = {"slack": "SLACK_BOT_TOKEN", "discord": "DISCORD_BOT_TOKEN"}


def _register_messaging_if_token(
    registry: CapabilityRegistry,
    provider: str,
    token: str,
    integration_cls,
    adapter_cls,
) -> None:
    """Register one messaging adapter when its bot token is configured.

    The integration re-resolves its token from the vault on every call (#22628), so a rotation applies
    without a restart; *token* only gates registration and is the fallback behind the vault.
    """
    if not token:
        logger.debug("%s bot token not set — messaging capability not registered", provider)
        return
    try:
        from integrations.vault_bound_config import VaultBoundIntegrationConfig

        cfg = VaultBoundIntegrationConfig.for_token(
            _MESSAGING_TOKEN_ENV[provider], token, name=provider, provider=provider
        )
        registry.register(MESSAGING, adapter_cls(integration_cls(cfg)))
        logger.debug("Registered %s adapter for capability=%s", provider, MESSAGING)
    except Exception as exc:
        logger.warning("Failed to register %s messaging capability: %s", provider, exc)


def _populate_default_providers(registry: CapabilityRegistry) -> None:
    """Credential-gate integration registrations from the vault seam (#11524, #15276).

    Mirrors ``agent_loop.search.registry``: import lazily, skip silently when
    credentials are absent. Slack/Discord bot tokens now route through
    ``resolve_provider_key`` (vault first; env as a logged fallback) -- the third
    ``CredentialGatedRegistry`` sibling named in
    ``autobot_shared/credential_gated_registry.py``'s own docstring, and the
    only one of the three never migrated to the seam until now.
    """
    try:
        from autobot_shared.ssot_config import config as _cfg
    except Exception as exc:  # ssot_config unavailable in test environments
        logger.debug("ssot_config unavailable — skipping default capability registrations: %s", exc)
        return

    _register_speech_output(registry)  # first: it has no stand-in, and needs no integration below
    from integrations.communication_integration import DiscordIntegration, SlackIntegration
    from integrations.messaging_adapters import DiscordMessagingAdapter, SlackMessagingAdapter
    from services.provider_key_vault import registration_refusal, resolve_provider_key

    # A vault refusal (#18094) skips that one integration with the reason logged.
    with registration_refusal("Slack messaging integration"):
        slack_token = resolve_provider_key("SLACK_BOT_TOKEN", getattr(_cfg, "slack_bot_token", "") or "")
        _register_messaging_if_token(registry, "slack", slack_token, SlackIntegration, SlackMessagingAdapter)
    with registration_refusal("Discord messaging integration"):
        discord_token = resolve_provider_key("DISCORD_BOT_TOKEN", getattr(_cfg, "discord_bot_token", "") or "")
        _register_messaging_if_token(registry, "discord", discord_token, DiscordIntegration, DiscordMessagingAdapter)

    _register_stt_if_available(registry)


#: Every speech-output provider: its module and class.
_SPEECH_OUTPUT_PROVIDERS = (
    ("voice_processing.synthesis.local_worker", "LocalWorkerSynthesis"),
    ("voice_processing.synthesis.offline", "OfflineSpeechSynthesis"),
    ("voice_processing.synthesis.openai_compatible", "OpenAICompatibleSynthesis"),
)


def _register_speech_output(registry: CapabilityRegistry) -> None:
    """Register the speech-output providers; which one speaks is the administrator's choice (#23066)."""
    for module, name in _SPEECH_OUTPUT_PROVIDERS:
        try:
            registry.register(TTS, getattr(importlib.import_module(module), name)())
            logger.debug("Registered %s for capability=%s", name, TTS)
        except Exception as exc:
            logger.warning("Failed to register TTS capability %s: %s", name, exc)


def _register_stt_if_available(registry: CapabilityRegistry) -> None:
    """Register one STT adapter per available language in the SpeechProvider registry (#11617).

    Imports lazily so voice-processing heavy deps are not pulled in at module
    load time.  Skips silently when no provider is configured.

    Enumerates the speech registry's languages (via its public ``languages()``
    accessor) and registers a ``SpeechProviderSTTAdapter`` for each language, so
    every configured language is reachable via the STT capability.
    """
    try:
        from integrations.stt_adapter import SpeechProviderSTTAdapter
        from voice_processing.providers import get_speech_provider_registry
    except Exception as exc:
        logger.debug("voice_processing unavailable — STT capability not registered: %s", exc)
        return

    try:
        speech_registry = get_speech_provider_registry()
        languages = list(speech_registry.languages())
        if not languages:
            logger.debug("No STT providers registered in speech registry — STT capability skipped")
            return
        for lang in languages:
            _register_stt_language(registry, lang, SpeechProviderSTTAdapter)
    except Exception as exc:
        logger.warning("Failed to register STT capability: %s", exc)


def _register_stt_language(registry: CapabilityRegistry, lang: str, adapter_cls) -> None:
    """Register one STT adapter for *lang*. No provider is bound: the speech registry chooses at each call."""
    try:
        registry.register(STT, adapter_cls(lang))
        logger.debug("Registered SpeechProviderSTTAdapter (lang=%s) for capability=%s", lang, STT)
    except Exception as exc:
        logger.warning("Failed to register STT capability for language '%s': %s", lang, exc)


# Process-wide registry accessor: populates lazily on first use; population
# failures are logged, never raised (see gated_registry_singleton, #11664).
get_capability_registry = gated_registry_singleton(
    CapabilityRegistry,
    _populate_default_providers,
    log=logger,
)
