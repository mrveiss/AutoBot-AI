# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The operator's prefix-caching and speculation settings as ``vllm.LLM(...)`` keyword arguments (#22809).

Both settings were stored and echoed by the optimization API and read by no engine call (#18301, #14214). This is
the one place that turns them into engine arguments. Precedence: a provider config entry of the same name, then the
operator's saved ``optimization.local`` settings (what the optimization API stores), then the SSOT value.
"""

from __future__ import annotations

from typing import Any, Dict

from autobot_shared.env_utils import blank_to_none, truthy
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from config.manager import get_config_manager

logger = get_logger(__name__)

#: Drafted tokens per step when ``AUTOBOT_SPECULATION_NUM_TOKENS`` is blank (the optimization API's own default).
DEFAULT_SPECULATION_NUM_TOKENS = 5


def _flag(value: Any) -> bool:
    return value if isinstance(value, bool) else truthy(None if value is None else str(value))


def _saved_local() -> Dict[str, Any]:
    """The optimization API's saved ``optimization.local`` settings (empty when none were saved).

    Read from the config manager the optimization API writes through (``api/llm_optimization.py``), not the SSOT
    ``config``, which carries env-backed values only and has no ``get``.
    """
    saved = get_config_manager().get("optimization", {}) or {}
    local = saved.get("local", {}) if isinstance(saved, dict) else {}
    return local if isinstance(local, dict) else {}


def _setting(provider_config: Dict[str, Any], name: str, fallback: Any) -> Any:
    """*name* from the provider entry, else the saved optimization settings, else *fallback*."""
    if name in provider_config:
        return provider_config[name]
    return _saved_local().get(name, fallback)


def prefix_caching_enabled(provider_config: Dict[str, Any]) -> bool:
    """``enable_prefix_caching``: provider entry, else the saved ``vllm_prefix_caching``, else the env value (on)."""
    if "enable_prefix_caching" in provider_config:
        return _flag(provider_config["enable_prefix_caching"])
    saved = _saved_local().get("vllm_prefix_caching")
    if saved is not None:
        return _flag(saved)
    return _flag(blank_to_none(config.misc.vllm_prefix_caching) or True)


def _num_tokens(tokens: Any) -> int:
    """The drafted-token count; a non-digit value falls back to the default, loudly."""
    text = str(tokens).strip()
    if text.isascii() and text.isdigit() and int(text) > 0:
        return int(text)
    if text:
        logger.warning(
            "speculation_num_tokens %r is not a positive number; using %d", tokens, DEFAULT_SPECULATION_NUM_TOKENS
        )
    return DEFAULT_SPECULATION_NUM_TOKENS


def speculative_config(provider_config: Dict[str, Any]) -> Dict[str, Any] | None:
    """The engine's ``speculative_config`` when speculation is on, else None.

    A draft model drafts the tokens; with none named, ``speculation_use_ngram`` selects prompt-lookup drafting.
    Enabled with neither, there is nothing to draft with: None, so the engine runs plain.
    """
    misc = config.misc
    if not _flag(_setting(provider_config, "speculation_enabled", misc.speculation_enabled)):
        return None
    tokens = _setting(provider_config, "speculation_num_tokens", None) or misc.speculation_num_tokens
    num_tokens = _num_tokens(tokens)
    draft = blank_to_none(_setting(provider_config, "speculation_draft_model", misc.speculation_draft_model))
    if draft:
        return {"model": draft, "num_speculative_tokens": num_tokens}
    if _flag(_setting(provider_config, "speculation_use_ngram", misc.speculation_use_ngram)):
        return {"method": "ngram", "num_speculative_tokens": num_tokens}
    return None


def optimization_engine_args(provider_config: Dict[str, Any]) -> Dict[str, Any]:
    """Keyword arguments for ``LLM(...)``: prefix caching always, ``speculative_config`` only when speculation is on."""
    args: Dict[str, Any] = {"enable_prefix_caching": prefix_caching_enabled(provider_config)}
    if (speculation := speculative_config(provider_config)) is not None:
        args["speculative_config"] = speculation
    return args
