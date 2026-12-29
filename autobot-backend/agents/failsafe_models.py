# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The failsafe agent's stand-in model (#19733)."""

import os

from autobot_shared.agent_model_tiers import AGENT_TIERS, TIER_MODELS
from autobot_shared.local_models import is_local_model
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import AgentConfigurationError
from llm_shared.types import LLMType

logger = get_logger(__name__)


def failsafe_answer(response) -> str:
    """The text of a response. ``llm.chat`` reports failure in ``error``, it doesn't raise."""
    if response.error:
        raise RuntimeError(response.error)
    return response.content


def failsafe_provider(model: str, configured: str) -> str:
    """Who is asked for *model*: Ollama, and only Ollama, for an Ollama model; else the configured provider.

    A deployment may render the failsafe's provider from the default LLM provider while its models stay Ollama
    tags (#23730). A numeric suffix is a hosted version, not a tag.
    """
    from services.llm_default_route import OLLAMA_ONLY

    tagged = ":" in model and not model.startswith("ft:") and not model.rsplit(":", 1)[1].isdigit()
    if configured == OLLAMA_ONLY or tagged or is_local_model(model) or model in TIER_MODELS.values():
        return OLLAMA_ONLY
    return configured


def failsafe_call(model: str, configured: str) -> dict:
    """The ``llm.chat`` arguments of one failsafe attempt.

    A configured provider that cannot be had is not named: the failsafe exists to get an answer when
    configuration has gone wrong, so it lets the default selection take the request (#23844). A held one (its
    package is not running) stays named and is refused: nothing else may take its prompts.
    """
    from llm_shared import get_provider_registry
    from services.llm_default_route import OLLAMA_ONLY

    provider = failsafe_provider(model, configured)
    if provider != OLLAMA_ONLY:
        registry = get_provider_registry()
        why = registry.refusal_for(provider)
        if why and not registry.held_reason(registry.current_name(provider)):
            logger.warning("Failsafe asks without naming a provider. %s", why)
            provider = None
    return {"provider_name": provider, "model_name": model, "llm_type": LLMType.TASK}


def failsafe_primary_model() -> str:
    """The first model to try. Unset, it comes from the tier table: the failsafe is what runs when
    configuration has gone wrong, so a missing setting mustn't stop it starting."""
    explicit = (os.environ.get("AUTOBOT_LLM_FAILSAFE_MODEL") or "").strip()
    return explicit or TIER_MODELS[AGENT_TIERS["llm_failsafe"]]


def failsafe_secondary_model(primary: str) -> str:
    """The stand-in model. The same model twice is no fallback: both tiers fail together.

    Unset, it comes from the tier table, so a host whose environment isn't rendered yet keeps its
    failsafe, and a host whose primary is set to that same model gets the other tier's. Only two
    settings naming one model are refused.
    """
    explicit = (os.environ.get("AUTOBOT_LLM_FAILSAFE_SECONDARY_MODEL") or "").strip()
    if explicit and explicit == primary:
        raise AgentConfigurationError(
            f"AUTOBOT_LLM_FAILSAFE_MODEL and AUTOBOT_LLM_FAILSAFE_SECONDARY_MODEL are both {primary}: "
            "the failsafe has nothing to fall back to. Set them to different models."
        )
    if explicit:
        return explicit
    default = TIER_MODELS[AGENT_TIERS["llm_failsafe_secondary"]]
    return default if default != primary else TIER_MODELS[AGENT_TIERS["llm_failsafe"]]
