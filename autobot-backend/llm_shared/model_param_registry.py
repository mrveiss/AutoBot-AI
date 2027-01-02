# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
YAML-driven per-model parameter registry (#3257).

Loads ``config/llm_models.yaml`` (``models:`` section) once at startup and
exposes a thin API for resolving per-model api_kwargs that are merged into
outgoing LLM requests.

Lookup precedence for api_kwargs (highest wins):
  caller-supplied metadata["api_kwargs"] > YAML provider-specific > YAML default

The YAML also records ``api_name`` (provider→model-id mapping) and ``aliases``
(alternative names resolved to the canonical ``display_name``).

Usage::

    from llm_shared.model_param_registry import get_model_kwargs, resolve_model_name

    kwargs = get_model_kwargs("claude-sonnet", provider="anthropic")
    # {"temperature": 1, "max_tokens": 8192}

    canonical = resolve_model_name("gpt4o")
    # "gpt-4o"

Moved from llm_providers/ as part of Phase 2 consolidation (MVA-178 / GH#7637).
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import (
    OPENAI_O1,
    OPENAI_O1_MINI,
    OPENAI_O1_PREVIEW,
    OPENAI_O3,
    OPENAI_O3_MINI,
    OPENAI_O4_MINI,
    ModelConfig,
)

# Canonical architecture-family enum (#10892 — single source of truth).
from .types import ArchitectureFamily

# AutoBot - AI-Powered Automation Platform
# Copyright (c) 2025 mrveiss
# Author: mrveiss


logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_YAML_PATH = Path(__file__).parent.parent / "config" / "llm_models.yaml"

# Fallback defaults applied when a model is not listed in the YAML.
_FALLBACK_KWARGS: Dict[str, Any] = {
    "temperature": config.llm_temperature,
    "max_tokens": ModelConfig.DEFAULT_MAX_TOKENS,
}

# ---------------------------------------------------------------------------
# Architecture family
# ---------------------------------------------------------------------------
#
# ``ArchitectureFamily`` is imported from ``llm_shared.types`` (#10892 — the
# single canonical definition).  It is re-exported below so existing
# ``from llm_shared.model_param_registry import ArchitectureFamily`` importers
# keep working.  NPU dispatch and tiered routing select the inference backend
# from the model's ``architecture_family`` string value; new families can be
# added to the enum + the YAML entry with no other code change.

# model_type strings found in HuggingFace config.json → ArchitectureFamily
_MODEL_TYPE_MAP: Dict[str, str] = {
    # Transformer variants
    "llama": ArchitectureFamily.TRANSFORMER,
    "mistral": ArchitectureFamily.TRANSFORMER,
    "mixtral": ArchitectureFamily.MOE,
    "falcon": ArchitectureFamily.TRANSFORMER,
    "gpt2": ArchitectureFamily.TRANSFORMER,
    "gpt_neo": ArchitectureFamily.TRANSFORMER,
    "gpt_neox": ArchitectureFamily.TRANSFORMER,
    "bloom": ArchitectureFamily.TRANSFORMER,
    "opt": ArchitectureFamily.TRANSFORMER,
    "t5": ArchitectureFamily.TRANSFORMER,
    "bert": ArchitectureFamily.TRANSFORMER,
    "roberta": ArchitectureFamily.TRANSFORMER,
    "phi": ArchitectureFamily.TRANSFORMER,
    "gemma": ArchitectureFamily.TRANSFORMER,
    "qwen2": ArchitectureFamily.TRANSFORMER,
    "deepseek": ArchitectureFamily.TRANSFORMER,
    # SSM / state-space variants
    "mamba": ArchitectureFamily.SSM,
    "mamba2": ArchitectureFamily.SSM,
    "jamba": ArchitectureFamily.HYBRID,
    "rwkv": ArchitectureFamily.SSM,
    # Linear attention
    "retnet": ArchitectureFamily.LINEAR_ATTENTION,
    "gla": ArchitectureFamily.LINEAR_ATTENTION,
    "hgrn": ArchitectureFamily.LINEAR_ATTENTION,
}


def family_for_model_type(model_type: str) -> Optional[ArchitectureFamily]:
    """Family of a HuggingFace ``model_type``, or ``None`` when it is unrecognised.

    Public read accessor over ``_MODEL_TYPE_MAP`` (#13049 C1) so callers need not
    import the private table. Exact match on the lower-cased spelling.
    """
    family = _MODEL_TYPE_MAP.get(model_type)
    return ArchitectureFamily(family) if family else None


# Pattern-match heuristics keyed on substrings of the model_id.
# Used as last resort when neither YAML nor config.json provides the family.
_PATTERN_MAP: list[tuple[str, str]] = [
    ("mamba", ArchitectureFamily.SSM),
    ("rwkv", ArchitectureFamily.SSM),
    ("jamba", ArchitectureFamily.HYBRID),
    ("retnet", ArchitectureFamily.LINEAR_ATTENTION),
    ("mixtral", ArchitectureFamily.MOE),
    ("moe", ArchitectureFamily.MOE),
]

# OpenAI reasoning models (#22263): the one capability table. They reject the
# ``temperature`` parameter and ``max_tokens`` (they need ``max_completion_tokens``)
# with HTTP 400. Canonical display_names; read it only via ``is_reasoning_model``.
# Prefixed names (e.g. ``openai/o3`` via OpenRouter) are intentionally unmatched:
# those providers do not use the OpenAI parameter hook.
_REASONING_MODELS: frozenset[str] = frozenset(
    {OPENAI_O1, OPENAI_O1_MINI, OPENAI_O1_PREVIEW, OPENAI_O3, OPENAI_O3_MINI, OPENAI_O4_MINI}
)
_SNAPSHOT_SUFFIX = re.compile(r"-\d{4}-\d{2}-\d{2}$")

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _yaml_path() -> Path:
    """Return the path to llm_models.yaml (overridable in tests via env var)."""
    override = config.llm_models_yaml
    return Path(override) if override else _YAML_PATH


@lru_cache(maxsize=1)
def _load_registry() -> Dict[str, Any]:
    """
    Load and parse the ``models:`` section from llm_models.yaml.

    Returns a dict keyed by ``display_name`` with the raw entry dict as value.
    An alias → display_name index is stored under the ``"_aliases"`` key.

    The result is memoized; call ``_load_registry.cache_clear()`` in tests.
    """
    import yaml  # PyYAML — always available in autobot-backend

    path = _yaml_path()
    try:
        with open(path, encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)
    except FileNotFoundError:
        logger.warning("llm_models.yaml not found at %s — using fallback kwargs", path)
        return {"_aliases": {}}
    except Exception as exc:
        logger.error("Failed to load llm_models.yaml: %s", exc)
        return {"_aliases": {}}

    entries = raw.get("models") or []
    registry: Dict[str, Any] = {"_aliases": {}}
    for entry in entries:
        name = entry.get("display_name")
        if not name:
            logger.warning("Skipping llm_models.yaml entry without display_name: %s", entry)
            continue
        registry[name] = entry
        for alias in entry.get("aliases") or []:
            registry["_aliases"][alias] = name

    logger.debug("Loaded %d model entries from %s", len(registry) - 1, path)
    return registry


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def resolve_model_name(model: str) -> str:
    """
    Resolve an alias or provider-specific name to the canonical display_name.

    If *model* is already a canonical name or is unknown, it is returned
    unchanged.
    """
    reg = _load_registry()
    aliases: Dict[str, str] = reg.get("_aliases", {})
    return aliases.get(model, model)


def is_reasoning_model(model: str) -> bool:
    """True for OpenAI o-series reasoning models (alias and dated snapshot aware).

    The single capability predicate (#22263): a reasoning model takes
    ``max_completion_tokens`` instead of ``max_tokens`` and rejects ``temperature``.
    """
    canonical = resolve_model_name(model or "")
    return canonical in _REASONING_MODELS or _SNAPSHOT_SUFFIX.sub("", canonical) in _REASONING_MODELS


def get_model_kwargs(
    model: str,
    provider: str | None = None,
) -> Dict[str, Any]:
    """
    Return the merged api_kwargs for *model* from the YAML registry.

    Merge order (each layer overrides the previous):
    1. ``_FALLBACK_KWARGS`` — hardcoded baseline
    2. YAML ``api_kwargs.default`` for the model
    3. YAML ``api_kwargs.<provider>`` for the model (when *provider* given)

    Caller-supplied overrides are NOT applied here; the caller is responsible
    for merging its own values on top of the dict returned by this function.

    Args:
        model:    Canonical display_name or an alias.
        provider: Optional provider name (e.g. ``"anthropic"``, ``"openai"``).

    Returns:
        A shallow-copied dict of merged kwargs; never raises.
    """
    canonical = resolve_model_name(model)
    reg = _load_registry()
    entry = reg.get(canonical)

    if entry is None:
        logger.debug("Model %r not in registry — using fallback kwargs", model)
        return dict(_FALLBACK_KWARGS)

    api_kwargs: Dict[str, Any] = entry.get("api_kwargs") or {}
    merged: Dict[str, Any] = dict(_FALLBACK_KWARGS)
    merged.update(api_kwargs.get("default") or {})
    if provider:
        merged.update(api_kwargs.get(provider) or {})
    # Reasoning models reject the temperature parameter — strip it after merge.
    if is_reasoning_model(canonical):
        merged.pop("temperature", None)
    return merged


def get_provider_model_id(
    model: str,
    provider: str,
) -> str:
    """
    Return the provider-specific model identifier for *model*.

    Falls back to *model* unchanged when not listed in the YAML.

    Args:
        model:    Canonical display_name or alias.
        provider: Provider name (e.g. ``"anthropic"``).

    Returns:
        The string the provider API expects (a pinned ID such as ``autobot_shared.ssot_claude_models.CLAUDE_SONNET``).
    """
    canonical = resolve_model_name(model)
    reg = _load_registry()
    entry = reg.get(canonical)
    if entry is None:
        return model
    api_name: Dict[str, str] = entry.get("api_name") or {}
    return api_name.get(provider, canonical)


def apply_model_defaults(
    model: str,
    provider: str | None,
    caller_kwargs: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """
    Build the final api_kwargs for a request by merging YAML defaults with
    caller-supplied overrides.

    Merge order (highest priority last):
    1. YAML fallback (baseline)
    2. YAML default kwargs for the model
    3. YAML provider-specific kwargs for the model
    4. Caller-supplied *caller_kwargs* (always wins)

    Args:
        model:         Model name or alias.
        provider:      Provider name or None.
        caller_kwargs: Optional dict already set by the caller.

    Returns:
        Merged kwargs dict.
    """
    base = get_model_kwargs(model, provider)
    if caller_kwargs:
        base.update(caller_kwargs)
    return base


def get_prompt_prefix(model: str) -> str | None:
    """
    Return the ``prompt_prefix`` configured for *model* in the YAML registry,
    or ``None`` when the field is absent or empty.
    """
    canonical = resolve_model_name(model)
    reg = _load_registry()
    entry = reg.get(canonical)
    if entry is None:
        return None
    prefix = entry.get("prompt_prefix")
    return str(prefix) if prefix else None


def apply_prompt_prefix(
    model: str,
    messages: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Prepend the per-model ``prompt_prefix`` to the first user message.

    The list is mutated in-place; a reference to the same list is also
    returned for convenience.  When no prefix is configured, or when there is
    no user message in the list, the list is returned unchanged.
    """
    prefix = get_prompt_prefix(model)
    if not prefix:
        return messages
    for msg in messages:
        if msg.get("role") == "user":
            content = msg["content"]
            text_part = {"type": "text", "text": prefix}
            msg["content"] = [text_part, *content] if isinstance(content, list) else prefix + "\n" + content
            logger.debug(
                "Prepended prompt_prefix for model %r (%d chars)",
                model,
                len(prefix),
            )
            break
    return messages


def get_architecture_family(
    model: str,
    model_card_config: Optional[Dict[str, Any]] = None,
) -> str:
    """Return the ``architecture_family`` for *model*.

    Resolution order (first match wins):

    1. ``architecture_family`` field in ``llm_models.yaml`` for the model.
    2. ``model_type`` key in *model_card_config* (HuggingFace ``config.json``),
       mapped through ``_MODEL_TYPE_MAP``.
    3. Pattern-match on the canonical model name via ``_PATTERN_MAP``.
       A ``WARNING`` is emitted so operators know to add an explicit entry.
    4. Default: ``"transformer"``.

    Args:
        model:             Model name or alias.
        model_card_config: Optional parsed ``config.json`` dict from the model
                           card (e.g. fetched from HuggingFace Hub or a local
                           Ollama model directory).

    Returns:
        One of the ``ArchitectureFamily`` string values.
    """
    canonical = resolve_model_name(model)
    reg = _load_registry()
    entry = reg.get(canonical)

    # 1. Explicit YAML field
    if entry is not None:
        family = entry.get("architecture_family")
        if family:
            return str(family)

    # 2. model_type from HuggingFace config.json
    if model_card_config:
        model_type = str(model_card_config.get("model_type", "")).lower()
        if model_type:
            mapped = _MODEL_TYPE_MAP.get(model_type)
            if mapped:
                return mapped
            logger.warning(
                "Unknown model_type %r for model %r — falling back to pattern match. "
                "Add an entry to _MODEL_TYPE_MAP or set architecture_family in llm_models.yaml.",
                model_type,
                model,
            )

    # 3. Pattern-match fallback
    name_lower = canonical.lower()
    for pattern, family in _PATTERN_MAP:
        if pattern in name_lower:
            logger.warning(
                "architecture_family for model %r inferred from pattern %r → %r. "
                "Set architecture_family explicitly in llm_models.yaml to suppress this warning.",
                model,
                pattern,
                family,
            )
            return family

    # 4. Default
    return ArchitectureFamily.TRANSFORMER


def list_long_context_candidates(
    min_context_window: int = 32768,
    families: "frozenset[str] | None" = None,
) -> List[str]:
    """Return display_names of models eligible for long_context routing.

    A model is eligible when its ``architecture_family`` is in *families*
    (default: ``{"ssm", "hybrid"}``) AND its ``context_window_tokens`` exceeds
    *min_context_window*.  Results are sorted by ``context_window_tokens``
    descending so the caller can simply take the first entry.

    Args:
        min_context_window: Minimum native context window in tokens (default 32K).
        families:           Architecture family strings to include.  Defaults to
                            ``{"ssm", "hybrid"}``.

    Returns:
        List of canonical display_names; empty when none qualify.
    """
    if families is None:
        families = frozenset({ArchitectureFamily.SSM, ArchitectureFamily.HYBRID})

    reg = _load_registry()
    candidates: List[tuple[int, str]] = []
    for name, entry in reg.items():
        if name == "_aliases" or not isinstance(entry, dict):
            continue
        family = str(entry.get("architecture_family", "")).strip().lower()
        if family not in families:
            continue
        ctx_window = int(entry.get("context_window_tokens", 0))
        if ctx_window > min_context_window:
            candidates.append((ctx_window, name))

    # Largest context window first.
    candidates.sort(key=lambda t: t[0], reverse=True)
    return [name for _, name in candidates]


__all__ = [
    "ArchitectureFamily",
    "resolve_model_name",
    "get_model_kwargs",
    "get_provider_model_id",
    "apply_model_defaults",
    "get_prompt_prefix",
    "apply_prompt_prefix",
    "get_architecture_family",
    "list_long_context_candidates",
]
