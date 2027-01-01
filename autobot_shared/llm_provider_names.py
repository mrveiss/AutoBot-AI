# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Model provider names, and the refusal that may be shown to the person who chose one (#23844).

It imports nothing of the project, so the settings, which are read while the rest is half loaded, can use it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Callable

#: Old names a setting may still hold, and the registered name each one now means.
_RENAMED = {"nous_portal": "nous"}

#: What a message or a log line may repeat of a name the caller sent; anything else is not echoed.
_ECHOABLE = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def current_provider_name(name: str | None) -> str | None:
    """*name* as the provider is registered today; any other name, and None, unchanged."""
    return _RENAMED.get(name, name) if name else name


def former_provider_name(name: str | None) -> str | None:
    """The old name of *name*, or None when it was never renamed."""
    return next((old for old, new in _RENAMED.items() if new == name), None)


def shown_name(name: str) -> str:
    """*name* when it is safe to repeat, else words for it."""
    return name if _ECHOABLE.fullmatch(name) else "the named provider"


#: Provider name to the setting that registers it, for the refusal text: names of settings, never their values.
_REGISTERED_BY = {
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

#: The names this base holds itself. Those of ``status_enums.LLMProvider`` are listed, not imported.
_OUR_NAMES = frozenset(
    ("ollama", "lmstudio", "npu_pool", "mock", "ai_stack", "process", "layer_inference", "google")
    + (*_RENAMED, *_REGISTERED_BY, *_NOT_PROVIDERS)
)

#: Every provider and package name this process may repeat from an exception, ours and never only a caller's,
#: each to the copy held here. Looked up and never iterated: another thread may be adding one.
_KNOWN_NAMES = {name: name for name in _OUR_NAMES}


def note_known_name(name: str) -> None:
    """Record *name*, a provider or package this process registered."""
    _KNOWN_NAMES.setdefault(name, name)


def _own_name(name: str) -> str:
    """This module's copy of *name*, or words for it when nothing here knows it."""
    known = _KNOWN_NAMES.get(name)
    return "the named provider" if known is None else shown_name(known)


class RefusalCause(Enum):
    HELD_DISABLED = "held_disabled"
    HELD_UNLOADED = "held_unloaded"
    UNBUILDABLE = "unbuildable"
    NOT_REGISTERED = "not_registered"


@dataclass(frozen=True)
class RefusalFacts:
    """Why no provider was given, as a cause and names; :func:`refusal_sentence` words it."""

    cause: RefusalCause
    provider: str
    package: str = ""
    usable: tuple[str, ...] = ()


def _problem(facts: RefusalFacts, name_of: Callable[[str], str]) -> str:
    name = name_of(facts.provider)
    if facts.cause in (RefusalCause.HELD_DISABLED, RefusalCause.HELD_UNLOADED):
        state = "enabled" if facts.cause is RefusalCause.HELD_DISABLED else "loaded"
        return f"{name} is provided by package '{name_of(facts.package)}', which is not {state}"
    if facts.cause is RefusalCause.UNBUILDABLE:
        return f"{name} cannot be built from the provider credentials this run brought (provider_credentials)"
    if setting := _REGISTERED_BY.get(facts.provider):
        return (
            f"{name} is not registered ({setting} registers it; providers are registered at start, "
            "so restart after setting it)"
        )
    if facts.provider == "ollama":
        return "ollama is not registered: it needs no key and is registered at start, so that failed (see the log)"
    label = name if name == "the named provider" else f"'{name}'"
    if reason := _NOT_PROVIDERS.get(facts.provider):
        return f"{label} {reason}"
    usable = ", ".join(name_of(n) for n in facts.usable) or "none"
    return (
        f"{label} is not a registered provider; change the setting that chose it "
        f"(for the default, AUTOBOT_LLM_PROVIDER) to one of: {usable}"
    )


def refusal_sentence(facts: RefusalFacts, name_of: Callable[[str], str] = shown_name) -> str:
    """The sentence for *facts*, each name passed through *name_of*."""
    problem = _problem(facts, name_of)
    return f"No language model provider is available: {problem}, and no other provider is used in its place"


class ProviderRefusal(str):
    """Why no provider was given: our own fixed text and a filtered name, so the person may read it."""

    facts: RefusalFacts

    def __new__(cls, facts: RefusalFacts) -> "ProviderRefusal":
        refusal = super().__new__(cls, refusal_sentence(facts))
        refusal.facts = facts
        return refusal

    def __reduce__(self) -> tuple[type, tuple[RefusalFacts]]:  # a copy is built from the facts, not the sentence
        return type(self), (self.facts,)


class ProviderRefused(RuntimeError):
    """A call that cannot raise text raises this, carrying the facts of a :class:`ProviderRefusal`."""

    def __init__(self, refusal: ProviderRefusal) -> None:
        super().__init__(refusal)
        self.facts = refusal.facts


def shown_refusal(text: object) -> str | None:
    """*text* when it is a refusal, None for anything else. For an exception use :func:`raised_refusal`."""
    return str(text) if isinstance(text, ProviderRefusal) else None


def raised_refusal(error: BaseException) -> str | None:
    """The refusal *error* stands for, None for any other exception.

    Worded anew from its cause, with names this module holds: no text of the exception is repeated.
    """
    return refusal_sentence(error.facts, _own_name) if isinstance(error, ProviderRefused) else None
